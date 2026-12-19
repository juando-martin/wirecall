# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Sending one request: authentication, redirects and retries."""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import Any, Generic, Optional, Union
from urllib.parse import unquote_plus, urlsplit, urlunsplit

from ._auth import AsyncAuth, Auth, AuthSteps
from ._clock import get_clock
from ._core import Operations, ResponseT
from ._errors import (
    BodyNotReplayable,
    ConnectError,
    DeadlineExceeded,
    PoolTimeout,
    RedirectError,
    RequestTimeout,
    TransportError,
)
from ._messages import (
    BaseResponse,
    Limits,
    Request,
    origin_of,
    split_timeout,
)
from ._retry import Retry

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
    """What applies to one call besides the request itself."""

    home: tuple[str, str, Optional[int]]
    auth: Union[Auth, AsyncAuth, None] = None
    retry: Optional[Retry] = None
    idempotent: bool = False
    follow_redirects: bool = True
    resend_body_to: Optional[ResendTo] = None
    limits: Limits = field(default_factory=Limits)
    cut_errors: bool = True


class _Attempt:
    """What happened in one attempt."""

    def __init__(self) -> None:
        self.sent = False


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
        self, operations: Operations[ResponseT], settings: SendSettings, stream: bool
    ) -> None:
        self.operations = operations
        self.settings = settings
        self.stream = stream

    # -- retries --------------------------------------------------------------

    async def send(self, request: Request) -> ResponseT:
        """Send a request, again if the retry policy says so.

        Raises:
            TransportError: The last attempt got no complete response.
        """
        policy = self.settings.retry
        number = 0
        while True:
            number += 1
            attempt = _Attempt()
            response: Optional[ResponseT] = None
            failure: Optional[TransportError] = None
            try:
                response = await self._attempt(request, attempt)
            except TransportError as error:
                failure = error
            more = policy is not None and number < policy.attempts
            if policy is not None and more and request.replayable:
                again = (
                    self._may_repeat(policy, failure, attempt)
                    if failure is not None
                    else self._allowed(policy)
                    and response is not None
                    and response.status_code in policy.statuses
                )
                delay = policy.delay(number, response) if again else None
                deadline = request._deadline
                if deadline is not None and delay is not None:
                    delay = delay if delay < deadline.remaining() else None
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

    def _allowed(self, policy: Retry) -> bool:
        """Tell whether a request that may have arrived can be repeated."""
        return self.settings.idempotent or policy.unsafe

    def _may_repeat(
        self, policy: Retry, error: Optional[TransportError], attempt: _Attempt
    ) -> bool:
        """Tell whether to try again after a failure.

        A connection that could not be opened is safe to repeat, unless an
        earlier request of the same attempt was sent.
        """
        if isinstance(error, (PoolTimeout, DeadlineExceeded)):
            return False
        if isinstance(error, ConnectError) and not attempt.sent:
            return True
        return self._allowed(policy)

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

    # -- authentication -------------------------------------------------------

    async def _authenticated(self, request: Request, attempt: _Attempt) -> ResponseT:
        """Send a request with credentials, if its origin may have them."""
        auth = self.settings.auth
        if auth is None or origin_of(request.url) != self.settings.home:
            return await self._one(request.copy(), attempt)
        steps = AuthSteps(auth, request.copy(), self.operations.waits)
        response: Optional[ResponseT] = None
        try:
            signed = await steps.advance(None)
            if signed is None:
                raise TypeError(f"{type(auth).__name__}.flow() must yield the request")
            while True:
                _mark_secrets(request, signed)
                response = await self._one(signed.copy(), attempt)
                if self.operations.waits and response.status_code >= 400:
                    await self._read_ahead(response)
                again = await steps.advance(response)
                if again is None or not again.replayable:
                    # A body that cannot be sent again makes this the result.
                    return response
                signed = again
                await response._discard()
                response = None
        except BaseException:
            if response is not None:
                await response._shut()
            raise
        finally:
            await steps.close()

    # -- one exchange ---------------------------------------------------------

    async def _one(self, request: Request, attempt: _Attempt) -> ResponseT:
        """Send one request and get the headers of one response."""
        deadline = request._deadline
        if deadline is not None:
            left = deadline.remaining()
            if left <= 0:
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
            response = await self.operations.send(request)
            attempt.sent = True
            outcome = response.status_code
        except (ConnectError, PoolTimeout) as error:
            outcome = type(error).__name__
            if deadline is not None and deadline.expired():
                raise DeadlineExceeded(str(error)) from error
            raise
        except TransportError as error:
            attempt.sent = True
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
