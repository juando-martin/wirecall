# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Sending one request: authentication, redirects and retries."""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import Any, Generic, Optional, Union
from urllib.parse import unquote_plus, urlsplit, urlunsplit

from ._auth import AsyncAuth, Auth, AuthSteps, MultiAuth, RefreshingAuth
from ._cache import (
    SAFE_METHODS,
    Asking,
    Cache,
    Entry,
    Key,
    Moment,
    Store,
    can_cache,
    entry_of,
    key_of,
    refreshed,
    shown_url,
)
from ._clock import get_clock
from ._core import Operations, ResponseT
from ._errors import (
    BodyNotReplayable,
    ConnectError,
    DeadlineExceeded,
    PoolTimeout,
    RateLimitExceeded,
    RedirectError,
    RequestTimeout,
    TransportError,
)
from ._headers import Headers
from ._messages import (
    BaseResponse,
    Limits,
    Request,
    origin_of,
    split_timeout,
)
from ._middleware import (
    Exchange,
    HookFailed,
    Middleware,
    enter,
    has_exchange,
    leave,
)
from ._rate import RateCount, Turn
from ._retry import Retry, is_idempotent

logger = logging.getLogger("wirecall")

MAX_REDIRECTS = 10
REDIRECTS = frozenset({301, 302, 303, 307, 308})

ResendTo = Union[Collection[str], Callable[[str], bool]]
"""Origins that may receive a body again, or a function that judges a URL."""

# By name, because an API may call its key Content-Api-Key.
_SAFE_HEADERS = frozenset(
    "accept accept-charset accept-datetime accept-encoding accept-language range "
    "if-range user-agent content-digest content-disposition content-encoding "
    "content-language content-length content-location content-md5 content-range "
    "content-type".split()
)


@dataclass(frozen=True)
class SendSettings:
    """What applies to one call besides the request itself.

    ``idempotent`` was declared for requests with ``method``. A request that has the
    header ``key`` can be repeated whatever its method. ``cookies`` tells whether
    the transport adds cookies.
    """

    home: tuple[str, str, Optional[int]]
    auth: Union[Auth, AsyncAuth, None] = None
    retry: Optional[Retry] = None
    idempotent: bool = False
    method: Optional[str] = None
    key: Optional[str] = None
    follow_redirects: bool = True
    resend_body_to: Optional[ResendTo] = None
    limits: Limits = field(default_factory=Limits)
    cut_errors: bool = True
    rates: tuple[RateCount, ...] = ()
    middleware: tuple[Middleware, ...] = ()
    cache: Optional[Cache] = None
    store: Optional[Store] = None
    cookies: bool = False


class _Attempt:
    """What happened in one attempt.

    Attributes:
        sent: Whether a request of the attempt may have arrived.
        number: The number of the attempt, from 1.
        redirects: How many redirects the attempt has followed so far.
    """

    def __init__(self, number: int = 1) -> None:
        self.sent = False
        self.number = number
        self.redirects = 0


def is_safe_header(name: str) -> bool:
    """Tell whether a header may go to an origin that is not the API's."""
    return name.lower() in _SAFE_HEADERS


def check_origin(origin: str) -> str:
    """Return an entry of ``resend_body_to``, or raise if it is not an origin."""
    parts = urlsplit(origin)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.path:
        raise ValueError(
            f"resend_body_to needs origins such as 'https://uploads.example.com', "
            f"not {origin!r}"
        )
    return origin


class Sender(Generic[ResponseT]):
    """Sends requests, for any kind of client.

    Its methods wait only in the operations and in the body of the response.

    Args:
        operations: How to exchange messages and how to sleep.
        settings: What applies to this call.
        stream: Whether to leave the body of the response unread.
    """

    def __init__(
        self,
        operations: Operations[ResponseT],
        settings: SendSettings,
        stream: bool,
        bind: Optional[Callable[[ResponseT], None]] = None,
    ) -> None:
        self.operations = operations
        self.settings = settings
        self.stream = stream
        self.bind = bind
        self._sent = False
        self._last = _Attempt()
        self._changed: set[str] = set()

    # -- retries --------------------------------------------------------------

    async def send(self, request: Request) -> ResponseT:
        """Send a request through the middleware, again if the retry policy says so.

        The ``call()`` of each middleware wraps the retry loop. An exception of an
        ``exchange()`` crosses the loop wrapped, so that no retry rule matches it.

        Raises:
            TransportError: The last attempt got no complete response.
        """
        middleware = self.settings.middleware
        if middleware:
            # A generator may yield its request again, without what they changed.
            request = request.copy()
        started = enter(middleware, request, self.stream) if middleware else []
        response: Optional[ResponseT] = None
        error: Optional[BaseException] = None
        try:
            response = await self._cached(request)
        except HookFailed as failed:
            error = failed.error
        except BaseException as failure:
            error = failure
        if started:
            if response is not None and self.bind is not None:
                # Middleware may raise for the status, with the client's errors.
                self.bind(response)
            error = leave(started, response, error)
        if error is not None:
            if response is not None:
                await _release_quietly(response)
            raise error
        assert response is not None
        return response

    # -- the cache ------------------------------------------------------------

    async def _cached(self, request: Request) -> ResponseT:
        """Answer from the cache if that is allowed, and forget what changes."""
        settings = self.settings
        store, policy = settings.store, settings.cache
        if store is None:
            return await self._retrying(request)
        try:
            response = await self._answered(request, policy, store)
            if response.status_code in (404, 410):
                self._changed.add(request.url)
            if self.stream and self._changed:
                # The server may go on with the change until the end of the body.
                response._on_end = lambda: _forget_all(store, self._changed)
            return response
        finally:
            # Also after an error, because the request may have arrived.
            if self._changed and request.method not in SAFE_METHODS:
                # An auth may have sent it to another path than that of the key.
                self._changed.add(request.url)
            _forget_all(store, self._changed)

    async def _answered(
        self, request: Request, policy: Optional[Cache], store: Store
    ) -> ResponseT:
        """Answer from the cache if that is allowed, or ask the server."""
        settings = self.settings
        if policy is None or self.stream or not can_cache(request):
            return await self._retrying(request)
        home = origin_of(request.url) == settings.home
        auth = settings.auth if home else None
        key = key_of(policy, request, auth, settings.cookies)
        entry = store.get(key)
        if entry is not None and entry.fresh(policy):
            deadline = request._deadline
            if deadline is not None and deadline.expired():
                raise DeadlineExceeded(
                    f"{request.describe()}: the deadline of "
                    f"{deadline.seconds:g} s passed"
                )
            store.hit()
            return self._from_cache(entry, request, store, key)
        with store.ask(key) as asking:
            return await self._asked(request, policy, store, asking, entry)

    async def _asked(
        self,
        request: Request,
        policy: Cache,
        store: Store,
        asking: Asking,
        entry: Optional[Entry],
    ) -> ResponseT:
        """Ask the server, whether an old answer has changed if there is one."""
        if entry is not None and entry.conditions:
            conditional = request.copy()
            for name, value in entry.conditions.items():
                conditional.headers[name] = value
            start = Moment.now()
            response = await self._retrying(conditional)
            if response.status_code != 304:
                self._keep(request, response, policy, store, asking, start)
                return response
            sent = response.request
            await response._discard()
            same = entry.confirmed_by(response.headers)
            if same and not self._last.redirects:
                entry = refreshed(entry, response.headers, start)
                store.put(asking, entry if entry.worth_keeping(policy) else None)
                asking.outcome = "revalidated"
                return self._from_cache(entry, sent, store, asking.key)
            # It confirms another answer than the kept one.
        start = Moment.now()
        response = await self._retrying(request)
        self._keep(request, response, policy, store, asking, start)
        return response

    def _keep(
        self,
        request: Request,
        response: ResponseT,
        policy: Cache,
        store: Store,
        asking: Asking,
        start: Moment,
    ) -> None:
        """Keep an answer if it can be used again."""
        if response.status_code != 200:
            return
        url = shown_url(request, response.request)
        entry = entry_of(url, response.headers, response._load(), start)
        keep = not self._last.redirects and entry.worth_keeping(policy)
        store.put(asking, entry if keep else None)
        response._on_unusable = lambda: store.discard(asking.key, entry)

    def _from_cache(
        self, entry: Entry, request: Request, store: Store, key: Key
    ) -> ResponseT:
        """Return a response with a kept body."""
        logger.debug(
            "%s: %s: answered from the cache", _name(request), request.describe()
        )
        headers = Headers(entry.headers)
        headers["Age"] = str(int(entry.age))
        response = self.operations.answer(200, headers, entry.content, request)
        response._limits = self.settings.limits
        response.from_cache = True
        response._on_unusable = lambda: store.discard(key, entry)
        return response

    # -- attempts -------------------------------------------------------------

    async def _retrying(self, request: Request) -> ResponseT:
        """Send a request, again if the retry policy says so."""
        policy = self.settings.retry
        number = 0
        while True:
            number += 1
            attempt = self._last = _Attempt(number)
            response: Optional[ResponseT] = None
            failure: Optional[TransportError] = None
            try:
                response = await self._attempt(request, attempt)
            except TransportError as error:
                failure = error
            more = policy is not None and number < policy.attempts
            if policy is not None and more and request.replayable:
                again = (
                    self._may_repeat(policy, request, failure, attempt)
                    if failure is not None
                    else self._allowed(policy, request)
                    and response is not None
                    and response.status_code in policy.statuses
                )
                delay = policy.delay(number, response) if again else None
                deadline = request._deadline
                if deadline is not None and delay is not None:
                    delay = delay if delay < deadline.remaining() else None
                if delay is not None and not self._fits(request, delay):
                    delay = None
                if delay is not None:
                    reason: Any = failure or (response and response.status_code)
                    if response is not None:
                        await response._discard()
                    logger.info(
                        "%s: attempt %d failed (%s); retrying in %.2f s",
                        _name(request),
                        number,
                        type(reason).__name__ if failure else reason,
                        delay,
                    )
                    await self.operations.sleep(delay)
                    continue
            if failure is not None:
                raise failure
            assert response is not None
            return response

    def _allowed(self, policy: Retry, request: Request) -> bool:
        """Tell whether a request that may have arrived can be repeated.

        A generator, a middleware or a plain method may send a request with another
        method than the endpoint, or without its idempotency key. What was declared
        for the endpoint says nothing about that one, so its own method decides.
        """
        settings = self.settings
        if policy.unsafe or (settings.key and settings.key in request.headers):
            return True
        if settings.method in (None, request.method):
            return settings.idempotent
        return is_idempotent(request.method)

    def _may_repeat(
        self,
        policy: Retry,
        request: Request,
        error: Optional[TransportError],
        attempt: _Attempt,
    ) -> bool:
        """Tell whether to try again after a failure.

        A connection that could not be opened is safe to repeat, unless an
        earlier request of the same attempt was sent.
        """
        if isinstance(error, (PoolTimeout, DeadlineExceeded)):
            return False
        if isinstance(error, ConnectError) and not attempt.sent:
            return True
        return self._allowed(policy, request)

    # -- redirects ------------------------------------------------------------

    async def _attempt(self, original: Request, attempt: _Attempt) -> ResponseT:
        """Send once, following redirects, and read the body if it is wanted."""
        request = original.copy()
        if origin_of(request.url) != self.settings.home:
            self._strip(request)
        hops = 0
        while True:
            response = await self._authenticated(request, attempt)
            # A redirect may repeat what auth has added, so keep it hidden.
            sent = response.request
            request._secret_query |= sent._secret_query
            request._secret_headers |= sent._secret_headers
            try:
                location = response.headers.get("location")
                if (
                    self.settings.follow_redirects
                    and response.status_code in REDIRECTS
                    and location is not None
                ):
                    hops += 1
                    attempt.redirects = hops
                    if hops > MAX_REDIRECTS:
                        raise RedirectError(
                            f"{request.describe()}: more than {MAX_REDIRECTS} "
                            f"redirects",
                            response,
                        )
                    request = self._redirected(request, response, location)
                    await response._discard()
                    continue
                await self._read(response)
            except BaseException:
                await response._shut()
                raise
            return response

    async def _read_ahead(self, response: BaseResponse) -> None:
        """Read an error body, unless the caller asked to stream it."""
        if self.settings.cut_errors:
            await response._fetch_error()
        elif not self.stream:
            await response._fetch()

    async def _read(self, response: BaseResponse) -> None:
        """Read the body, unless the result is a stream."""
        response._limits = self.settings.limits
        if self.stream:
            return
        if self.settings.cut_errors and response.status_code >= 400:
            await response._fetch_error()
        else:
            await response._fetch()

    def _strip(self, request: Request) -> None:
        """Keep only the headers that may go to another origin."""
        trusted = request._trusted_headers
        for name in list(request.headers):
            if not is_safe_header(name) and name.lower() not in trusted:
                del request.headers[name]

    def _redirected(
        self, request: Request, response: BaseResponse, location: str
    ) -> Request:
        """Return the request that follows a redirect.

        Raises:
            RedirectError: The redirect is not allowed.
            BodyNotReplayable: The body would have to be sent again.
        """
        new = request.copy()
        new._follow_up = True
        try:
            target = urlsplit(response.resolve(location))
            host = target.netloc.rpartition("@")[2]
            new.url = urlunsplit(target._replace(netloc=host))
        except ValueError as error:
            raise RedirectError(
                f"{request.describe()}: the redirect has no valid HTTP URL", response
            ) from error
        old, here = origin_of(request.url), origin_of(new.url)
        name = f"{here[0]}://{here[1]}:{here[2]}"
        if old[0] == "https" and here[0] == "http":
            raise RedirectError(
                f"{request.describe()}: blocked a redirect from HTTPS to {name}",
                response,
            )
        status = response.status_code
        if (status == 303 and request.method != "HEAD") or (
            status in (301, 302) and request.method == "POST"
        ):
            new.method = "GET"
            new.content = None
            for header in list(new.headers):
                if header.lower().startswith("content-"):
                    del new.headers[header]
        if new.content is not None:
            if here != old and here != self.settings.home and not self._accepts(new):
                raise RedirectError(
                    f"{request.describe()}: blocked a redirect that would send the "
                    f"body to {name}; to allow it, add the origin to resend_body_to",
                    response,
                )
            if not new.replayable:
                raise BodyNotReplayable(
                    f"{request.describe()}: the redirect needs the body again, but "
                    f"it can be read only once"
                )
        if here != old and here != self.settings.home:
            new._trusted_headers = frozenset()
            self._strip(new)
        return new

    def _accepts(self, request: Request) -> bool:
        """Tell whether ``resend_body_to`` allows the URL of a request."""
        allowed = self.settings.resend_body_to
        if allowed is None:
            return False
        if callable(allowed):
            return bool(allowed(request.url))
        here = origin_of(request.url)
        return any(origin_of(entry) == here for entry in allowed)

    # -- rate limits ----------------------------------------------------------

    def _turn(self, request: Request) -> Turn:
        """Start the wait of one request; only the home origin has limits."""
        home = origin_of(request.url) == self.settings.home
        return Turn(self.settings.rates if home else ())

    def _fits(self, request: Request, delay: float) -> bool:
        """Tell whether a retry after a delay could wait for its limits."""
        turn = self._turn(request)
        more = max(0.0, turn.needs() - delay)
        deadline = request._deadline
        in_time = deadline is None or delay + more < deadline.remaining()
        return in_time and more <= turn.left

    async def _room(self, turn: Turn, request: Request) -> None:
        """Sleep until every limit seems to have room.

        Raises:
            DeadlineExceeded: The wait would pass the deadline.
            RateLimitExceeded: The wait would be longer than ``max_wait``.
        """
        clock = get_clock()
        while (seconds := turn.needs()) > 0:
            deadline = request._deadline
            if deadline is not None and seconds >= deadline.remaining():
                raise DeadlineExceeded(
                    f"{request.describe()}: waiting {seconds:.1f} s for a rate "
                    f"limit would pass the deadline of {deadline.seconds:g} s"
                )
            # Sleeps end a little late, which must not count against max_wait.
            if seconds > turn.left + (1e-3 if turn.waited else 0.0):
                earlier = "; an earlier request of this call was sent" * self._sent
                raise RateLimitExceeded(
                    f"{request.describe()}: not sent, because a rate limit would "
                    f"need {seconds:.1f} s more than its max_wait allows{earlier}"
                )
            turn.waited = True
            logger.debug("%s: waiting %.2f s for a rate limit", _name(request), seconds)
            start = clock.monotonic()
            await self.operations.sleep(seconds)
            turn.left -= clock.monotonic() - start

    def _took(self, turn: Turn, request: Request) -> bool:
        """Try to take a place, and tell whether it worked.

        Raises:
            DeadlineExceeded: The deadline has passed. Nothing was taken.
        """
        if not turn.take(request._deadline):
            return False
        if turn.expired:
            deadline = request._deadline
            seconds = deadline.seconds if deadline is not None else 0.0
            raise DeadlineExceeded(
                f"{request.describe()}: the deadline of {seconds:g} s passed"
            )
        return True

    async def _early_room(self, turn: Turn, request: Request) -> bool:
        """Wait for room, as `_room`, and tell whether there is any in time."""
        try:
            await self._room(turn, request)
        except (DeadlineExceeded, RateLimitExceeded):
            return False
        return True

    async def _take(self, turn: Turn, request: Request) -> None:
        """Wait until the request has a place under every limit."""
        while not self._took(turn, request):
            await self._room(turn, request)

    async def _exchange(
        self, turn: Turn, request: Request, attempt: _Attempt
    ) -> ResponseT:
        """Send a request that has its place, and pause the limits after a 429."""
        response = await self._one(request, attempt, turn)
        if response.status_code == 429 and "retry-after" in response.headers:
            seconds = response.retry_after(0.0)
            if seconds > 0 and turn.pause(seconds):
                logger.info(
                    "%s: 429; the requests under its rate limits pause for up to "
                    "%.0f s",
                    _name(request),
                    seconds,
                )
        return response

    # -- authentication -------------------------------------------------------

    async def _authenticated(self, request: Request, attempt: _Attempt) -> ResponseT:
        """Send a request with credentials, if its origin may have them.

        The request waits for its rate limits before the flow starts, because a
        signature or a token could otherwise grow old during the wait. It takes its
        place only once it is signed. If the place is gone by then, the flow starts
        again. A flow that sends again, as after a 401, gets an error response with
        its body read and its connection released, because it may wait too.
        """
        auth = self.settings.auth
        turn = self._turn(request)
        if auth is None or origin_of(request.url) != self.settings.home:
            await self._take(turn, request)
            return await self._exchange(turn, request.copy(), attempt)
        response: Optional[ResponseT] = None
        steps: Optional[AuthSteps] = None
        try:
            restarted = False
            while True:
                await self._room(turn, request)
                steps = AuthSteps(auth, request.copy(), self.operations.waits)
                signed = await steps.advance(None)
                if signed is None:
                    raise TypeError(
                        f"{type(auth).__name__}.flow() must yield the request"
                    )
                if origin_of(signed.url) != origin_of(request.url):
                    # Auth moved it elsewhere: other limits, or none.
                    turn = self._turn(signed)
                if self._took(turn, request):
                    break
                if restarted:
                    # Start again once only. A flow that itself sends under the
                    # same limit would otherwise take the place every time.
                    await self._take(turn, request)
                    break
                restarted = True
                await steps.close()
                steps = None
            renewed = False
            # The turn of a request that waited before its token was fetched, so
            # that both waits together stay within max_wait.
            early: Optional[Turn] = None
            early_origin = None
            while True:
                _mark_secrets(request, signed)
                response = await self._exchange(turn, signed.copy(), attempt)
                if response.status_code >= 400:
                    await self._read_ahead(response)
                if (
                    response.status_code == 401
                    and not renewed
                    and signed.replayable
                    and _renews(auth)
                ):
                    # Wait before the token is fetched, so that it is new when it
                    # is sent. A wait that fails leaves the 401 as the result. The
                    # token is renewed once, so a second 401 is final.
                    renewed = True
                    early, early_origin = self._turn(signed), origin_of(signed.url)
                    if not await self._early_room(early, request):
                        # The request could not be sent again in time.
                        return response
                again = await steps.advance(response)
                if again is None or not again.replayable:
                    # A body that cannot be sent again makes this the result.
                    return response
                signed = again
                await response._discard()
                response = None
                if early is not None and origin_of(signed.url) == early_origin:
                    turn = early
                else:
                    turn = self._turn(signed)
                early = None
                # The deadline of the call, which a new request may not carry.
                await self._take(turn, request)
        except BaseException:
            if response is not None:
                await response._shut()
            raise
        finally:
            if steps is not None:
                await steps.close()

    # -- one exchange ---------------------------------------------------------

    async def _one(
        self, request: Request, attempt: _Attempt, turn: Optional[Turn] = None
    ) -> ResponseT:
        """Send one request and get the headers of one response.

        Args:
            request: The request.
            attempt: What happens in this attempt.
            turn: The place under the rate limits, which is given back if the
                request is not sent.
        """
        deadline = request._deadline
        if deadline is not None:
            left = deadline.remaining()
            if left <= 0:
                if turn is not None:
                    turn.give_back()
                raise DeadlineExceeded(
                    f"{request.describe()}: the deadline of {deadline.seconds:g} s "
                    f"passed"
                )
            connect, read = split_timeout(request.timeout)
            request._stream_read_timeout = read
            request.timeout = (_least(connect, left), _least(read, left))
        clock = get_clock()
        start = clock.monotonic()
        outcome: Any = "failed"
        try:
            if request.method not in SAFE_METHODS:
                self._changed.add(request.url)
            try:
                response = await self.operations.send(request)
            except TransportError as error:
                self._tell(request, None, error, clock.monotonic() - start, attempt)
                raise
            attempt.sent = self._sent = True
            outcome = response.status_code
            if outcome in (404, 410):
                self._changed.add(request.url)
            try:
                self._tell(request, response, None, clock.monotonic() - start, attempt)
            except BaseException:
                # A failure of the release must not take the place of the hook's.
                await _release_quietly(response)
                raise
        except (ConnectError, PoolTimeout) as error:
            outcome = type(error).__name__
            if deadline is not None and deadline.expired():
                raise DeadlineExceeded(str(error)) from error
            raise
        except TransportError as error:
            attempt.sent = self._sent = True
            outcome = type(error).__name__
            timed_out = isinstance(error, RequestTimeout)
            if timed_out and deadline is not None and deadline.expired():
                raise DeadlineExceeded(str(error)) from error
            raise
        finally:
            logger.debug(
                "%s: %s -> %s in %.3f s",
                _name(request),
                request.describe(),
                outcome,
                clock.monotonic() - start,
            )
        response._limits = self.settings.limits
        return response

    def _tell(
        self,
        request: Request,
        response: Optional[ResponseT],
        error: Optional[Exception],
        seconds: float,
        attempt: _Attempt,
    ) -> None:
        """Give an exchange to each middleware that listens.

        Raises:
            HookFailed: A middleware raised; it carries the exception.
        """
        listeners = [m for m in self.settings.middleware if has_exchange(m)]
        if not listeners:
            return
        exchange = Exchange(
            request=request.copy(),
            status_code=None if response is None else response.status_code,
            headers=None if response is None else Headers(response.headers),
            error=error,
            seconds=seconds,
            attempt=attempt.number,
            redirects=attempt.redirects,
        )
        for listener in listeners:
            try:
                listener.exchange(exchange)
            except BaseException as failure:
                if not isinstance(failure, Exception):
                    raise
                raise HookFailed(failure) from None


def _forget_all(store: Store, urls: Collection[str]) -> None:
    """Forget the answers of the paths of some URLs."""
    for url in urls:
        store.forget(url)


async def _release_quietly(response: BaseResponse) -> None:
    """Release a response whose call fails anyway; an error of its own is logged."""
    try:
        await response._shut()
    except Exception as error:
        logger.debug(
            "%s: releasing the connection failed (%s)",
            response.describe(),
            type(error).__name__,
        )


def _renews(auth: Any) -> bool:
    """Tell whether an auth fetches a new token after a 401."""
    if isinstance(auth, RefreshingAuth):
        return True
    return isinstance(auth, MultiAuth) and any(map(_renews, auth._parts))


def _least(timeout: Optional[float], left: float) -> float:
    """Shorten a timeout to the time left."""
    return left if timeout is None else min(timeout, left)


def _name(request: Request) -> str:
    """Name the endpoint of a request for the log."""
    return request.endpoint.name if request.endpoint else "undeclared"


def _query_names(url: str) -> set[tuple[str, str]]:
    """Return the names and raw values in the query of a URL."""
    pairs = (item.partition("=") for item in urlsplit(url).query.split("&") if item)
    return {(unquote_plus(name), value) for name, _, value in pairs}


def _mark_secrets(before: Request, after: Request) -> None:
    """Hide everything that auth has set."""
    old = {(name.lower(), value) for name, value in before.headers.pairs()}
    headers = {name.lower() for name, v in after.headers.pairs()} - {n for n, _ in old}
    headers |= {
        name.lower()
        for name, value in after.headers.pairs()
        if (name.lower(), value) not in old
    }
    query = _query_names(after.url) - _query_names(before.url)
    after._secret_headers = after._secret_headers | headers
    after._secret_query = after._secret_query | {name for name, _ in query}
