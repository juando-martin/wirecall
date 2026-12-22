# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Asynchronous services and clients, and the course of one call."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Optional, TypeVar, Union, overload

from ._auth import AsyncAuth
from ._base import BaseClient, BaseService, HeaderValues
from ._cache import Cache
from ._clock import Deadline
from ._core import AsyncOperations
from ._endpoint import Declaration, Plan
from ._errors import HTTPError
from ._lines import Decoder
from ._messages import AsyncResponse, BaseResponse, Request, Timeout
from ._middleware import Middleware
from ._pages import AsyncPaginated
from ._rate import RateLimits
from ._readers import (
    DEFAULT_CHUNK,
    NO_ANNOTATION,
    AsyncStreamReader,
    PagesReader,
    Parser,
    Reader,
    read_with,
)
from ._retry import Retry, is_idempotent
from ._send import ResendTo, Sender, SendSettings
from ._sentinels import UNSET, Unset
from ._streams import PendingResponse
from ._transport import AsyncTransport
from .backends import AsyncHttpxTransport

T = TypeVar("T")
AsyncClientT = TypeVar("AsyncClientT", bound="AsyncClient")


class AsyncService(BaseService):
    """Groups endpoints under a path, for an asynchronous client.

    It works like `Service`, but its endpoints are written with ``async def``, and
    it can only be attached to an `AsyncClient` or to another `AsyncService`.

    Attributes:
        client: The client to which the service belongs. Declare its exact type
            in the subclass, as in ``client: "AsyncPetStore"``.
        headers: Headers to send. ``None`` removes one set by the client.
        timeout: Seconds for each wait, or a ``(connect, read)`` pair.
        deadline: Seconds allowed for each whole call.
        retry: The retry policy.
        request_rate_limit: One `RateLimit` or several for its endpoints. They
            count besides those of the client.
        cache: How to keep answers, as a `Cache`, or ``None`` to keep none.
    """

    _is_async = True

    def error_for_response(self, response: BaseResponse) -> HTTPError:
        """Return the exception for an error response.

        Override it for errors that are identified by their body. By default it
        asks the client.

        Args:
            response: The response, whose body has been read.
        """
        error: HTTPError = self.client.error_for_response(response)
        return error

    def _call(
        self, declaration: Declaration, args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> Any:
        """Prepare an endpoint that ``async with`` or ``async for`` sends."""
        client: AsyncClient = self.client
        plan = client._plan(declaration, self)
        request, _ = client._build(self, plan, args, kwargs)
        if isinstance(plan.spec.reader, PagesReader):
            return AsyncPaginated(client._source(plan, request))
        return client._opening(
            request, plan.spec.reader, plan.spec.result, plan.endpoint.options
        )

    async def _wait(
        self, declaration: Declaration, args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> Any:
        """Run an endpoint of this service."""
        client: AsyncClient = self.client
        return await client._run(self, client._plan(declaration, self), args, kwargs)


class AsyncClient(BaseClient, AsyncService):
    """Owns the connection to an API, for code that uses ``asyncio``.

    It works like `Client`: derive a class from it, attach services with `service`,
    or declare endpoints in it directly. It is an asynchronous context manager that
    closes the connections. Tasks can share it, but it belongs to one event loop.

    The settings can be given as arguments or, except ``auth`` and ``transport``,
    set as attributes of the class.

    Args:
        base_url: The URL in front of every path. User info in it is used as
            `BasicAuth`.
        timeout: Seconds for each wait, or a ``(connect, read)`` pair. ``None``
            waits forever. The default is ``(5, 30)``.
        deadline: Seconds allowed for each whole call. No limit by default.
        headers: Headers to send with every request.
        auth: The credentials. They are sent only to the origin of ``base_url``.
        retry: The retry policy. Off by default.
        request_rate_limit: One `RateLimit` or several for every request. They
            replace those of the class. ``None`` takes them away, but not
            those of services and endpoints.
        cache: How to keep answers and use them again, as a `Cache`. Off by default.
        cache_size: The most bytes to keep, 16 MiB by default. An answer over a
            quarter of it is not kept.
        transport: The transport to use instead of a new `AsyncHttpxTransport`. You
            close it.
        resend_body_to: Other origins to which a redirect may send a body again.
        max_response_size: The largest body to read into memory, in bytes after
            decompression.
        max_line_length: The longest line of a stream, in bytes.
        error_body_chars: How much of the body to show in the text of an
            `HTTPError`. Bodies can hold secrets, so the default is 0.
        middleware: Code that wraps every call; see `Middleware`. It replaces
            the tuple of the class.

    Attributes:
        converter: Converts models. Set it in the class.
        errors: Maps statuses to your own subclasses of `HTTPError`. Set it in
            the class.
        transport: The transport in use.
        auth: The credentials in use.
    """

    auth: Optional[AsyncAuth]
    transport: AsyncTransport

    _reserved = BaseClient._reserved | {"stream"}

    def __init__(
        self,
        base_url: Optional[str] = None,
        *,
        timeout: Union[Timeout, Unset] = UNSET,
        deadline: Union[float, None, Unset] = UNSET,
        headers: Optional[HeaderValues] = None,
        auth: Optional[AsyncAuth] = None,
        retry: Union[Retry, None, Unset] = UNSET,
        request_rate_limit: Union[RateLimits, Unset] = UNSET,
        cache: Union[Cache, None, Unset] = UNSET,
        cache_size: Union[int, Unset] = UNSET,
        transport: Optional[AsyncTransport] = None,
        resend_body_to: Union[ResendTo, None, Unset] = UNSET,
        max_response_size: Union[int, None, Unset] = UNSET,
        max_line_length: Union[int, None, Unset] = UNSET,
        error_body_chars: Union[int, Unset] = UNSET,
        middleware: Union[Sequence[Middleware], Unset] = UNSET,
    ) -> None:
        given = {
            "timeout": timeout,
            "deadline": deadline,
            "retry": retry,
            "request_rate_limit": request_rate_limit,
            "cache": cache,
            "cache_size": cache_size,
            "resend_body_to": resend_body_to,
            "max_response_size": max_response_size,
            "max_line_length": max_line_length,
            "error_body_chars": error_body_chars,
            "middleware": middleware,
        }
        self._configure(base_url, auth, headers, given)
        if transport is not None and not hasattr(transport, "__aenter__"):
            raise TypeError(
                f"an asynchronous client needs an AsyncTransport, such as "
                f"AsyncHttpxTransport, not {type(transport).__name__}"
            )
        self._owns_transport = transport is None
        self.transport = transport if transport is not None else AsyncHttpxTransport()

    # -- life cycle -----------------------------------------------------------

    async def close(self) -> None:
        """Close the connections, if the client opened the transport itself."""
        if self._owns_transport:
            await self.transport.close()

    async def __aenter__(self: AsyncClientT) -> AsyncClientT:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    def with_options(
        self: AsyncClientT,
        *,
        timeout: Union[Timeout, Unset] = UNSET,
        deadline: Union[float, None, Unset] = UNSET,
        headers: Optional[HeaderValues] = None,
        retry: Union[Retry, None, Unset] = UNSET,
        cache: Union[Cache, None, Unset] = UNSET,
        auth: Union[AsyncAuth, None, Unset] = UNSET,
        middleware: Union[Sequence[Middleware], Unset] = UNSET,
    ) -> AsyncClientT:
        """Return a copy of the client with other settings.

        They win over the ones of the endpoints, except that ``retry=None``,
        ``auth=None`` and ``cache=None`` on an endpoint always hold. The copy shares the
        transport, and closing it does not close the transport.

        Args:
            timeout: Seconds for each wait, or a ``(connect, read)`` pair.
            deadline: Seconds allowed for each whole call.
            headers: Headers to add to every request.
            retry: The retry policy, or ``None`` for none.
            cache: How to keep answers; ``Cache(ttl=0)`` asks the server again. The
                copy shares what the client keeps.
            auth: The credentials, or ``None`` for none.
            middleware: The middleware of the copy, which replaces the tuple of
                the client; ``(*client.middleware, extra)`` adds one.
        """
        given = {
            "timeout": timeout,
            "deadline": deadline,
            "retry": retry,
            "cache": cache,
            "auth": auth,
            "middleware": middleware,
        }
        return self._copy(headers, given)

    # -- sending --------------------------------------------------------------

    async def send(self, request: Request, *, stream: bool) -> AsyncResponse:
        """Send a request, with authentication, redirects and retries.

        Every request of the client passes through here. Override it to add
        tracing or metrics, and await ``super().send()``.

        Args:
            request: The request. ``request.endpoint`` says where it comes from.
                The timeout and the deadline of the client apply to one that you
                make yourself without a timeout.
            stream: Whether to leave the body of the response unread. You then
                have to close the response, for example with ``async with``.

        Returns:
            The response, whatever its status.
        """
        settings: Optional[SendSettings] = request._settings
        if settings is None:
            settings = self._settings(
                {}, None, is_idempotent(request.method), request.method
            )
            request = self._completed(request)
        sender = Sender(
            AsyncOperations(self.transport),
            settings,
            stream,
            bind=lambda response: self._bind(response, request),
        )
        response = await sender.send(request)
        self._bind(response, request)
        return response

    def error_for_response(self, response: BaseResponse) -> HTTPError:
        """Return the exception for an error response.

        By default it looks the status up in ``errors``, and then in the
        exceptions of the library.

        Args:
            response: The response, whose body has been read.
        """
        return self._error(response)

    @overload
    async def request(
        self,
        method: str,
        path: str,
        *,
        returns: type[T],
        query: Optional[Mapping[str, Any]] = None,
        headers: Optional[Mapping[str, str]] = None,
        json: Any = UNSET,
        content: Any = None,
        timeout: Union[Timeout, Unset] = UNSET,
        deadline: Union[float, None, Unset] = UNSET,
    ) -> T: ...
    @overload
    async def request(
        self,
        method: str,
        path: str,
        *,
        returns: Any = ...,
        query: Optional[Mapping[str, Any]] = None,
        headers: Optional[Mapping[str, str]] = None,
        json: Any = UNSET,
        content: Any = None,
        timeout: Union[Timeout, Unset] = UNSET,
        deadline: Union[float, None, Unset] = UNSET,
    ) -> Any: ...
    async def request(
        self,
        method: str,
        path: str,
        *,
        returns: Any = NO_ANNOTATION,
        query: Optional[Mapping[str, Any]] = None,
        headers: Optional[Mapping[str, str]] = None,
        json: Any = UNSET,
        content: Any = None,
        timeout: Union[Timeout, Unset] = UNSET,
        deadline: Union[float, None, Unset] = UNSET,
    ) -> Any:
        """Call an endpoint that has not been declared, and wait for it.

        Args:
            method: The HTTP method.
            path: The path after ``base_url``, or an absolute URL. Credentials
                are sent only to the origin of ``base_url``.
            returns: The result type. Without it, the media type decides.
            query: Query parameters. Names are sent as given.
            headers: Headers to add.
            json: A body to send as JSON.
            content: A raw body: bytes, a file, a path or an iterable of bytes.
            timeout: Seconds for each wait, or a ``(connect, read)`` pair.
            deadline: Seconds allowed for the whole call.

        Returns:
            The result, read as ``returns``.
        """
        request, reader = self._undeclared(
            method, path, returns, query, headers, json, content, timeout, deadline
        )
        response = await self.send(request, stream=reader.stream)
        try:
            await self._check(response, redirects=True)
            await self._skip_body(response, reader.stream)
            context = Parser(self.converter, self).context(response, returns)
            return read_with(reader, response, context)
        finally:
            await response.close()

    @overload
    def stream(
        self,
        method: str,
        path: str,
        *,
        query: Optional[Mapping[str, Any]] = None,
        headers: Optional[Mapping[str, str]] = None,
        json: Any = UNSET,
        content: Any = None,
        timeout: Union[Timeout, Unset] = UNSET,
        deadline: Union[float, None, Unset] = UNSET,
    ) -> AsyncResponse: ...
    @overload
    def stream(
        self,
        method: str,
        path: str,
        *,
        returns: type[T],
        query: Optional[Mapping[str, Any]] = None,
        headers: Optional[Mapping[str, str]] = None,
        json: Any = UNSET,
        content: Any = None,
        timeout: Union[Timeout, Unset] = UNSET,
        deadline: Union[float, None, Unset] = UNSET,
    ) -> T: ...
    def stream(
        self,
        method: str,
        path: str,
        *,
        returns: Any = AsyncResponse,
        query: Optional[Mapping[str, Any]] = None,
        headers: Optional[Mapping[str, str]] = None,
        json: Any = UNSET,
        content: Any = None,
        timeout: Union[Timeout, Unset] = UNSET,
        deadline: Union[float, None, Unset] = UNSET,
    ) -> Any:
        """Open a stream from an endpoint that has not been declared.

        Use it in ``async with``, which sends the request and checks the status.

        Args:
            method: The HTTP method.
            path: The path after ``base_url``, or an absolute URL. Credentials
                are sent only to the origin of ``base_url``.
            returns: An `AsyncStream` with its item type, `AsyncLines`, or
                `AsyncResponse` to read the body yourself.
            query: Query parameters. Names are sent as given.
            headers: Headers to add.
            json: A body to send as JSON.
            content: A raw body: bytes, a file, a path or an iterable of bytes.
            timeout: Seconds for each wait, or a ``(connect, read)`` pair.
            deadline: Seconds allowed until the response starts.

        Returns:
            An object of the type ``returns``.
        """
        request, reader = self._undeclared(
            method,
            path,
            returns,
            query,
            headers,
            json,
            content,
            timeout,
            deadline,
            opens=True,
        )
        return self._opening(request, reader, returns, {})

    # -- calling --------------------------------------------------------------

    def _opening(
        self, request: Request, reader: Reader, returns: Any, options: Mapping[str, Any]
    ) -> Any:
        """Return the object that sends a request on entering ``async with``."""

        async def opener() -> AsyncResponse:
            if request._deadline is not None:
                # The time between the call and the block does not count.
                request._deadline = Deadline(request._deadline.seconds)
            response = await self.send(request, stream=True)
            try:
                if options.get("raise_for_status", True):
                    redirects = options.get("follow_redirects", True)
                    await self._check(response, redirects=redirects)
            except BaseException:
                await response.close()
                raise
            response._hand_over()
            return response

        if not isinstance(reader, AsyncStreamReader):
            return PendingResponse(opener)
        streams = reader

        def decoder(response: AsyncResponse) -> Decoder[Any]:
            chunk = options.get("chunk_size", DEFAULT_CHUNK)
            context = Parser(self.converter, self, chunk).context(response, returns)
            return streams.decoder(response, context)

        return reader.cls(opener, decoder)

    async def _run(
        self,
        owner: BaseService,
        plan: Plan,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> Any:
        """Call an endpoint."""
        request, _ = self._build(owner, plan, args, kwargs)
        options, stream = plan.endpoint.options, plan.spec.reader.stream
        response = await self.send(request, stream=stream)
        try:
            if response.status_code in plan.spec.none_on:
                await response._discard()
                return self._nothing(plan, response)
            if options.get("raise_for_status", True):
                redirects = options.get("follow_redirects", True)
                await self._check(response, redirects=redirects)
            await self._skip_body(response, stream)
            return self._read(plan, response)
        finally:
            # Only close: after a cancellation nothing more may be read.
            await response.close()

    async def _fetch_page(self, request: Request) -> AsyncResponse:
        """Send the request for one page, and check the status."""
        response = await self.send(request, stream=False)
        try:
            await self._check(response, redirects=True)
            return response
        finally:
            await response.close()

    async def _check(self, response: AsyncResponse, *, redirects: bool) -> None:
        """Raise for an error status, after reading the body of the error."""
        if response.status_code >= (300 if redirects else 400):
            await response._fetch_error()
        response._check_status(redirects=redirects)

    async def _skip_body(self, response: AsyncResponse, stream: bool) -> None:
        """Release a response whose body is not part of the result."""
        if stream:
            await response._discard()
