# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Adding credentials to requests."""

from __future__ import annotations

import base64
import inspect
import itertools
import threading
from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Generator,
    Iterator,
)
from contextlib import contextmanager, suppress
from contextvars import ContextVar, copy_context
from dataclasses import dataclass
from typing import Any, Literal, Optional, Protocol, TypeVar, Union
from urllib.parse import parse_qsl, urlsplit

from ._clock import Clock, get_clock
from ._errors import DeadlineExceeded, WirecallError
from ._messages import BaseResponse, Request, Response
from ._oauth2 import Token, seconds_of

T = TypeVar("T")


class Auth(Protocol):
    """Adds credentials to a request, and may react to the response.

    It works like the body of a generator endpoint: it yields the request, gets
    the response, and can yield again.

    The client reads the body of an error response, up to a limit, and releases
    its connection before the flow gets it, because a flow that renews a token may
    wait meanwhile. It does not when the caller streams the error, with
    ``stream=True`` and ``raise_for_status=False``.
    """

    def flow(self, request: Request) -> Generator[Request, Response, None]:
        """Yield the request with credentials.

        It runs again for each retry and redirect, with a fresh copy. The last
        response that it receives is the result.

        Args:
            request: A copy that may be changed.
        """
        ...


class AsyncAuth(Protocol):
    """Adds credentials to the requests of an asynchronous client.

    It is like `Auth`, but the flow cannot wait for anything. As there, the client
    reads the body of an error response before the flow gets it. The body of any
    other response has not been read, and neither has that of an error which the
    caller streams, with ``stream=True`` and ``raise_for_status=False``. The
    classes of the library work in both kinds of client.

    A class that has to wait can add a method ``async_flow(request)``, an async
    generator that yields requests. It gets an `AsyncResponse` for each, and can read
    its body with ``await response.read()``. Asynchronous clients use it instead of
    ``flow()``, except in a subclass that overrides only ``flow()``.
    """

    def flow(self, request: Request) -> Generator[Request, BaseResponse, None]:
        """Yield the request with credentials.

        Args:
            request: A copy that may be changed.
        """
        ...


class AuthSteps:
    """Runs the flow of an auth object, whether it can wait or not.

    Args:
        auth: The auth object.
        request: The request, which the flow may change.
        waits: Whether to prefer ``async_flow()``.
    """

    def __init__(
        self, auth: Union[Auth, AsyncAuth], request: Request, waits: bool
    ) -> None:
        make = _async_flow(auth) if waits else None
        self._waits = make is not None
        self._flow: Any = auth.flow(request) if make is None else make(request)

    async def advance(self, response: Optional[BaseResponse]) -> Optional[Request]:
        """Hand over a response, and return the next request or ``None``."""
        try:
            request: Optional[Request] = (
                await self._flow.asend(response)
                if self._waits
                else self._flow.send(response)
            )
        except (StopIteration, StopAsyncIteration):
            return None
        return request

    async def close(self) -> None:
        """Finish the flow."""
        if self._waits:
            await self._flow.aclose()
        else:
            self._flow.close()


def _async_flow(auth: Any) -> Any:
    """Return the method ``async_flow`` of an auth object, if it should be used.

    A subclass that overrides only ``flow()`` means that one.

    Raises:
        TypeError: Its ``flow()`` would have to wait for a token.
    """
    for cls in type(auth).__mro__:
        if "async_flow" in vars(cls):
            break
        if "flow" in vars(cls):
            source = getattr(auth, "_source", None)
            if source is not None and not isinstance(source, str):
                raise TypeError(
                    f"{type(auth).__name__} overrides flow(), which cannot wait for "
                    f"a token in an AsyncClient; override async_flow() too"
                )
            return None
    return getattr(auth, "async_flow", None)


BearerFunction = Union[Callable[[], str], Callable[[], Awaitable[str]]]
TokenFunction = Union[
    Callable[[], Union[str, Token]], Callable[[], Awaitable[Union[str, Token]]]
]

_NEEDS_ASYNC = (
    "the function that returns the token is async, so it needs an AsyncClient"
)


def _is_async(function: Any) -> bool:
    """Tell whether calling something certainly gives a coroutine."""
    return inspect.iscoroutinefunction(function) or inspect.iscoroutinefunction(
        getattr(function, "__call__", None)  # noqa: B004
    )


def check_sync_auth(auth: Any) -> None:
    """Reject credentials that only an asynchronous client can get.

    Raises:
        TypeError: The token comes from an ``async`` function.
    """
    if isinstance(auth, MultiAuth):
        for part in getattr(auth, "_parts", ()):
            check_sync_auth(part)
    if isinstance(auth, (BearerAuth, RefreshingAuth)):
        # A subclass may not have called our __init__().
        if _is_async(getattr(auth, "_source", None)):
            raise TypeError(_NEEDS_ASYNC)


def _check_token(token: Any) -> str:
    """Return a token, or explain why it is not one."""
    if inspect.isawaitable(token):
        if inspect.iscoroutine(token):
            token.close()
        raise TypeError(_NEEDS_ASYNC)
    if isinstance(token, Token):
        raise TypeError(
            "BearerAuth sends the token as it is, so it needs a string; give a "
            "function that returns a Token to RefreshingAuth"
        )
    if not isinstance(token, str):
        raise TypeError(f"the token must be a string, not {type(token).__name__}")
    return token


def _check_fetched(value: Any) -> Union[str, Token]:
    """Return what a function for `RefreshingAuth` gave, or explain the error."""
    if isinstance(value, Token):
        token = value.access_token
        if not isinstance(token, str) or not token:
            raise TypeError(
                "the access_token of a Token must be a string that is not empty"
            )
        return value
    return _check_token(value)


@dataclass(frozen=True)
class _Kept:
    """The token of `RefreshingAuth`, and when to renew it."""

    token: str
    # 1 for the first fetch, then one more for each.
    number: int
    # A time of `clock`, or None if the expiry is unknown.
    renew_at: Optional[float]
    clock: Clock

    def current(self) -> Optional[str]:
        """Return the token, or None if it should be renewed."""
        clock = get_clock()
        # A token measured by another clock has no known expiry here.
        if self.renew_at is not None and clock is self.clock:
            if clock.monotonic() >= self.renew_at:
                return None
        return self.token


def _renew_at(start: float, life: Optional[float]) -> Optional[float]:
    """Return when to renew: after 90 % of the life, at most 60 s before its end."""
    if life is None:
        return None
    return start + max(0.9 * life, life - 60.0)


async def _within(request: Request, work: Callable[[], Awaitable[T]]) -> T:
    """Wait for a token, but not longer than the deadline of the call."""
    deadline = request._deadline
    if deadline is None:
        return await work()
    import anyio

    with anyio.move_on_after(deadline.remaining()):
        return await work()
    raise DeadlineExceeded(
        f"{request.describe()}: the deadline of {deadline.seconds:g} s passed while "
        f"fetching a token"
    )


class BearerAuth:
    """Sends ``Authorization: Bearer ...``.

    Args:
        token: The token, or a function that returns it for each request. In an
            `AsyncClient` the function can be async. A function that is not must
            return at once, because it runs on the event loop.
    """

    def __init__(self, token: Union[str, BearerFunction]) -> None:
        self._source = token

    def flow(self, request: Request) -> Generator[Request, BaseResponse, None]:
        """Yield the request with the token."""
        token: Any = self._source
        if not isinstance(token, str):
            token = _check_token(token())
        request.headers["Authorization"] = f"Bearer {token}"
        yield request

    async def async_flow(
        self, request: Request
    ) -> AsyncGenerator[Request, BaseResponse]:
        """Yield the request with the token, after waiting for it."""
        token: Any = self._source
        if not isinstance(token, str):
            token = token()
            if inspect.isawaitable(token):
                waiting = token

                async def work() -> Any:
                    return await waiting

                token = await _within(request, work)
            token = _check_token(token)
        request.headers["Authorization"] = f"Bearer {token}"
        yield request


class ApiKeyAuth:
    """Sends an API key in a header or in the query string.

    Args:
        name: The name of the header or of the query parameter.
        value: The key.
        location: ``"header"`` or ``"query"``.
    """

    def __init__(
        self, name: str, value: str, location: Literal["header", "query"] = "header"
    ) -> None:
        if location not in ("header", "query"):
            raise ValueError("location must be 'header' or 'query'")
        self._name = name
        self._value = value
        self._location = location

    def flow(self, request: Request) -> Generator[Request, BaseResponse, None]:
        """Yield the request with the key."""
        if self._location == "header":
            request.headers[self._name] = self._value
            request._secret_headers |= {self._name.lower()}
        else:
            request.set_query(self._name, self._value)
            request._secret_query |= {self._name}
        yield request


class _Added:
    """Remembers what one part of a `MultiAuth` adds to a request.

    Args:
        request: The request before that part sees it.
    """

    def __init__(self, request: Request) -> None:
        self._headers = {n.lower(): value for n, value in request.headers.pairs()}
        self._query = _query_of(request)
        self._secrets = request._secret_headers, request._secret_query
        self.headers: dict[str, str] = {}
        self.query: dict[str, str] = {}

    def learn(self, request: Request) -> Request:
        """Compare the request with the one from before, and return it."""
        for name, value in request.headers.pairs():
            if self._headers.get(name.lower()) != value:
                self.headers[name.lower()] = value
        for name, value in _query_of(request).items():
            if self._query.get(name) != value:
                self.query[name] = value
        return request

    def merge(self, new: _Added, request: Request, parts: list[_Added]) -> Request:
        """Put the credentials of the other parts into a request sent again.

        A part may yield another object than the one with all the credentials.

        Args:
            new: What this part has just changed.
            request: The request that it yielded.
            parts: What each part has added so far.
        """
        # A value that this part saw at the start is an old one of another part.
        for name, value in new.headers.items():
            if self._headers.get(name) != value:
                self.headers[name] = value
        for name, value in new.query.items():
            if self._query.get(name) != value:
                self.query[name] = value
        for other in parts:
            if other is self:
                continue
            for name, value in other.headers.items():
                if name not in self.headers:
                    request.headers[name] = value
            for name, value in other.query.items():
                if name not in self.query:
                    request.set_query(name, value)
        request._secret_headers |= new._secrets[0]
        request._secret_query |= new._secrets[1]
        return request


def _query_of(request: Request) -> dict[str, str]:
    """Return the query parameters, with the last value of each name."""
    return dict(parse_qsl(urlsplit(request.url).query, keep_blank_values=True))


class MultiAuth:
    """Sends several credentials at once, for APIs that ask for more than one.

    Use it as ``MultiAuth(ApiKeyAuth("Client-Id", "..."), BearerAuth("..."))``. If
    one of them wants to send the request again, such as `RefreshingAuth` after a 401,
    the others stay in it.

    Args:
        *auths: The credentials, added in this order.
    """

    def __init__(self, *auths: Union[Auth, AsyncAuth]) -> None:
        if not auths:
            raise TypeError("MultiAuth needs at least one Auth object")
        self._parts = auths

    def flow(self, request: Request) -> Generator[Request, Any, None]:
        """Yield the request with all the credentials."""
        flows: list[tuple[_Added, Any]] = []
        everything = []
        try:
            for auth in self._parts:
                added = _Added(request)
                everything.append(added)
                flow = auth.flow(request)
                flows.append((added, flow))
                request = added.learn(next(flow, request))
            while flows:
                response = yield request
                going = []
                for added, flow in flows:
                    with suppress(StopIteration):
                        before = _Added(request)
                        again = before.learn(flow.send(response))
                        request = added.merge(before, again, everything)
                        going.append((added, flow))
                flows = going
        finally:
            for _, flow in flows:
                flow.close()

    async def async_flow(
        self, request: Request
    ) -> AsyncGenerator[Request, BaseResponse]:
        """Yield the request with all the credentials, and wait for them."""
        flows: list[tuple[_Added, AuthSteps]] = []
        everything = []
        try:
            for auth in self._parts:
                added = _Added(request)
                everything.append(added)
                steps = AuthSteps(auth, request, waits=True)
                flows.append((added, steps))
                request = added.learn(await steps.advance(None) or request)
            while flows:
                response = yield request
                going = []
                for added, steps in flows:
                    before = _Added(request)
                    again = await steps.advance(response)
                    if again is not None:
                        request = added.merge(before, before.learn(again), everything)
                        going.append((added, steps))
                flows = going
        finally:
            for _, steps in flows:
                await steps.close()


class BasicAuth:
    """Sends a user name and a password with HTTP Basic.

    Args:
        user: The user name, which cannot contain a colon.
        password: The password.
    """

    def __init__(self, user: str, password: str) -> None:
        if ":" in user:
            raise ValueError("the user name cannot contain a colon")
        credentials = f"{user}:{password}".encode()
        self._header = f"Basic {base64.b64encode(credentials).decode('ascii')}"

    def flow(self, request: Request) -> Generator[Request, BaseResponse, None]:
        """Yield the request with the credentials."""
        request.headers["Authorization"] = self._header
        yield request


class _Fetch:
    """One run of the function that gets a token."""

    def __init__(self, auth: RefreshingAuth) -> None:
        self.auth = auth
        self.active = True


_fetches: ContextVar[tuple[_Fetch, ...]] = ContextVar("wirecall_fetches", default=())


class _SharedFetch:
    """A fetch in a task of its own, and the calls that wait for it."""

    def __init__(self) -> None:
        import anyio

        self.done = anyio.Event()
        self.kept: Optional[_Kept] = None
        self.error: Optional[Exception] = None

    async def wait(self) -> _Kept:
        """Return the token, or raise what went wrong."""
        await self.done.wait()
        if self.error is not None:
            raise self.error
        assert self.kept is not None
        return self.kept


# An event loop keeps only weak references to its tasks.
_tasks: set[Any] = set()


def _start_task(function: Callable[[Any], Awaitable[None]], argument: Any) -> None:
    """Run something in a task that lasts as long as it needs.

    anyio has only tasks that belong to a block, so each library needs its own way.
    """
    import asyncio

    try:
        on_asyncio = asyncio.current_task() is not None
    except RuntimeError:
        on_asyncio = False
    if on_asyncio:

        async def work() -> None:
            await function(argument)

        task = asyncio.create_task(work())
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    else:
        import trio

        trio.lowlevel.spawn_system_task(function, argument, context=copy_context())


#: How many token functions may run at once in the threads of one event loop.
TOKEN_THREADS = 64

_token_limiters: Any = None
_token_limiters_lock = threading.Lock()


def _token_threads() -> Any:
    """Return the limiter of the threads for token functions, one per event loop.

    It is apart from the threads that anyio shares, so that a token function that
    waits for the loop cannot take all of those. Each `RefreshingAuth` runs at most
    one fetch in a loop; the cap is for servers with one auth per signed-in user.
    """
    global _token_limiters
    from anyio import CapacityLimiter
    from anyio.lowlevel import RunVar

    with _token_limiters_lock:
        # Event loops in other threads may get here at the same time.
        if _token_limiters is None:
            _token_limiters = RunVar("wirecall_token_threads")
    try:
        return _token_limiters.get()
    except LookupError:
        limiter = CapacityLimiter(TOKEN_THREADS)
        _token_limiters.set(limiter)
        return limiter


class RefreshingAuth:
    """Sends a bearer token that is fetched when needed and kept.

    After a 401 the token is fetched again and the request is sent once more.
    Only one thread, or one task of an event loop, fetches at a time; the others
    wait and use its token.

    If the function returns a `Token` with ``expires_in``, the token is also
    renewed before it expires: when 90 % of its life is over, but at most 60 s
    before its end. `ClientCredentials` and `RefreshToken` are such functions.

    Args:
        get_token: Returns a new token, as a string or a `Token`. If it calls an
            endpoint of the same client, that endpoint needs ``auth=None``. In
            an `AsyncClient` it can be async; a function that is not runs in a
            worker thread. There, a deadline or a cancellation ends the wait of
            a call, but the fetch goes on and its token is kept. Give the
            function a timeout of its own.
    """

    def __init__(self, get_token: TokenFunction) -> None:
        self._source = get_token
        self._kept: Optional[_Kept] = None
        self._numbers = itertools.count(1)
        self._lock = threading.Lock()
        # Holds a variable with the running fetch of each loop, once it is needed.
        self._loops: dict[str, Any] = {}

    def flow(self, request: Request) -> Generator[Request, BaseResponse, None]:
        """Yield the request, and again with a new token after a 401."""
        kept = self._kept
        token = None if kept is None else kept.current()
        if kept is None or token is None:
            kept = self._refresh(kept, request)
        request.headers["Authorization"] = f"Bearer {kept.token}"
        response = yield request
        if response.status_code == 401:
            kept = self._refresh(kept, request)
            request.headers["Authorization"] = f"Bearer {kept.token}"
            yield request

    async def async_flow(
        self, request: Request
    ) -> AsyncGenerator[Request, BaseResponse]:
        """Yield the same as `flow`, but let other tasks run during a fetch."""
        kept = self._kept
        token = None if kept is None else kept.current()
        if kept is None or token is None:
            kept = await self._async_refresh(kept, request)
        request.headers["Authorization"] = f"Bearer {kept.token}"
        response = yield request
        if response.status_code == 401:
            kept = await self._async_refresh(kept, request)
            request.headers["Authorization"] = f"Bearer {kept.token}"
            yield request

    def _stale(self, old: Optional[_Kept]) -> bool:
        """Tell whether no other fetch has replaced the old token."""
        kept = self._kept
        return kept is None or (old is not None and kept.number == old.number)

    def _keep(self, value: Union[str, Token], start: float, clock: Clock) -> _Kept:
        """Keep a fetched token, with a number one higher than the last one."""
        token, life = value, None
        if isinstance(value, Token):
            token, life = value.access_token, seconds_of(value.expires_in)
        assert isinstance(token, str)
        # Two event loops may keep a token at the same time.
        number = next(self._numbers)
        self._kept = _Kept(token, number, _renew_at(start, life), clock)
        return self._kept

    def _refresh(self, old: Optional[_Kept], request: Request) -> _Kept:
        """Return a token that is not the old one."""
        self._check_recursion()
        deadline = request._deadline
        wait = -1 if deadline is None else deadline.remaining()
        if not self._lock.acquire(timeout=wait):
            raise DeadlineExceeded(
                f"{request.describe()}: the deadline passed while another thread "
                f"was fetching a token"
            )
        try:
            if self._stale(old):
                with self._fetching():
                    clock = get_clock()
                    # Life counts from before the request, so a slow answer
                    # does not make the token look younger.
                    start = clock.monotonic()
                    self._keep(_check_fetched(self._source()), start, clock)
            assert self._kept is not None
            return self._kept
        finally:
            self._lock.release()

    async def _async_refresh(self, old: Optional[_Kept], request: Request) -> _Kept:
        """Return a token that is not the old one, without blocking the loop.

        The fetch has a task of its own. A deadline or a cancellation ends the wait
        of one call, but not the fetch, because a login service may accept the
        request for a new token only once.
        """
        self._check_recursion()
        if self._stale(old):
            running = self._running()
            shared: Optional[_SharedFetch] = running.get(None)
            if shared is None:
                shared = _SharedFetch()
                running.set(shared)
                _start_task(self._fetch_for_all, shared)
            return await _within(request, shared.wait)
        assert self._kept is not None
        return self._kept

    async def _fetch_for_all(self, shared: _SharedFetch) -> None:
        """Fetch a token, keep it, and wake the calls that wait for it."""
        try:
            with self._fetching():
                clock = get_clock()
                start = clock.monotonic()
                value = await self._fetch()
                shared.kept = self._keep(value, start, clock)
        except Exception as error:
            # It belongs to the calls that wait. The next one tries again.
            shared.error = error
        except BaseException:
            shared.error = WirecallError("fetching a token was cancelled")
            raise
        finally:
            self._running().set(None)
            shared.done.set()

    async def _fetch(self) -> Union[str, Token]:
        """Call the function, in a worker thread if it may block."""
        token: Any
        if _is_async(self._source):
            token = self._source()
        else:
            import anyio.to_thread

            # Only the end of the event loop cancels this. Do not delay it. The
            # threads are not those of anyio for everything else: a function whose
            # save waits for work of the loop must not take the threads it needs.
            token = await anyio.to_thread.run_sync(
                self._source, abandon_on_cancel=True, limiter=_token_threads()
            )
        return _check_fetched(await token if inspect.isawaitable(token) else token)

    def _running(self) -> Any:
        """Return the variable with the running fetch of each event loop."""
        from anyio.lowlevel import RunVar

        variable = self._loops.get("fetch")
        if variable is None:
            variable = self._loops.setdefault("fetch", RunVar("wirecall_fetch"))
        return variable

    def _check_recursion(self) -> None:
        """Raise if the token is needed by the function that gets it.

        The context follows a call into its tasks and worker threads, while other
        tasks of the same thread have their own.
        """
        if any(fetch.auth is self and fetch.active for fetch in _fetches.get()):
            raise WirecallError(
                "fetching a token needs a token: declare the endpoint that "
                "get_token calls with auth=None"
            )

    @contextmanager
    def _fetching(self) -> Iterator[None]:
        """Mark the context while the function runs."""
        fetch = _Fetch(self)
        before = _fetches.set((*_fetches.get(), fetch))
        try:
            yield
        finally:
            # A task that outlives the fetch keeps a copy of the context.
            fetch.active = False
            _fetches.reset(before)
