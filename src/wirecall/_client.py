# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Synchronous services and clients, and the course of one call."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Optional, TypeVar, Union, overload

from ._auth import Auth, check_sync_auth
from ._base import BaseClient, BaseService, HeaderValues
from ._cache import Cache
from ._core import BlockingOperations, run
from ._endpoint import Declaration, Plan
from ._errors import HTTPError, WirecallError
from ._messages import Request, Response, Timeout
from ._middleware import Middleware
from ._pages import Paginated
from ._rate import RateLimits
from ._readers import NO_ANNOTATION, PagesReader, Parser, read_with, result_kind
from ._retry import Retry, is_idempotent
from ._send import ResendTo, Sender, SendSettings
from ._sentinels import UNSET, Unset
from ._transport import Transport
from .backends import HttpxTransport

T = TypeVar("T")
ClientT = TypeVar("ClientT", bound="Client")


class Service(BaseService):
    """Groups endpoints under a path.

    Derive a class from it with ``class Pets(Service, path="/pet")``, and attach
    it to a client with `service`. The path may contain placeholders, which
    every endpoint then needs as parameters.

    The attributes below may be set in a subclass. They apply to its endpoints.

    Attributes:
        client: The client to which the service belongs. Declare its exact type
            in the subclass, as in ``client: "PetStore"``.
        headers: Headers to send. ``None`` removes one set by the client.
        timeout: Seconds for each wait, or a ``(connect, read)`` pair.
        deadline: Seconds allowed for each whole call.
        retry: The retry policy.
        request_rate_limit: One `RateLimit` or several for its endpoints. They
            count besides those of the client.
        cache: How to keep answers, as a `Cache`, or ``None`` to keep none.
    """

    def error_for_response(self, response: Response) -> HTTPError:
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
        """Run an endpoint of this service."""
        client: Client = self.client
        return client._run(self, client._plan(declaration, self), args, kwargs)


class Client(BaseClient, Service):
    """Owns the connection to an API and the settings of its endpoints.

    Derive a class from it, attach services with `service`, or declare endpoints
    in it directly. It is a context manager that closes the connections. It can
    be shared between threads.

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
        transport: The transport to use instead of a new `HttpxTransport`. You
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

    auth: Optional[Auth]
    transport: Transport

    def __init__(
        self,
        base_url: Optional[str] = None,
        *,
        timeout: Union[Timeout, Unset] = UNSET,
        deadline: Union[float, None, Unset] = UNSET,
        headers: Optional[HeaderValues] = None,
        auth: Optional[Auth] = None,
        retry: Union[Retry, None, Unset] = UNSET,
        request_rate_limit: Union[RateLimits, Unset] = UNSET,
        cache: Union[Cache, None, Unset] = UNSET,
        cache_size: Union[int, Unset] = UNSET,
        transport: Optional[Transport] = None,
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
        check_sync_auth(auth)
        if hasattr(transport, "__aenter__") and not hasattr(transport, "__enter__"):
            raise TypeError(
                f"{type(transport).__name__} is for asynchronous clients; use "
                f"AsyncClient, or a transport such as HttpxTransport"
            )
        self._owns_transport = transport is None
        self.transport = transport if transport is not None else HttpxTransport()

    # -- life cycle -----------------------------------------------------------

    def close(self) -> None:
        """Close the connections, if the client opened the transport itself."""
        if self._owns_transport:
            self.transport.close()

    def __enter__(self: ClientT) -> ClientT:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def with_options(
        self: ClientT,
        *,
        timeout: Union[Timeout, Unset] = UNSET,
        deadline: Union[float, None, Unset] = UNSET,
        headers: Optional[HeaderValues] = None,
        retry: Union[Retry, None, Unset] = UNSET,
        cache: Union[Cache, None, Unset] = UNSET,
        auth: Union[Auth, None, Unset] = UNSET,
        middleware: Union[Sequence[Middleware], Unset] = UNSET,
    ) -> ClientT:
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
        check_sync_auth(auth)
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

    def send(self, request: Request, *, stream: bool) -> Response:
        """Send a request, with authentication, redirects and retries.

        Every request of the client passes through here. Override it to add
        tracing or metrics, and call ``super().send()``.

        Args:
            request: The request. ``request.endpoint`` says where it comes from.
                The timeout and the deadline of the client apply to one that you
                make yourself without a timeout.
            stream: Whether to leave the body of the response unread.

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
            BlockingOperations(self.transport),
            settings,
            stream,
            bind=lambda response: self._bind(response, request),
        )
        response = run(sender.send(request))
        self._bind(response, request)
        return response

    def error_for_response(self, response: Response) -> HTTPError:
        """Return the exception for an error response.

        By default it looks the status up in ``errors``, and then in the
        exceptions of the library.

        Args:
            response: The response, whose body has been read.
        """
        return self._error(response)

    @overload
    def request(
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
    def request(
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
    def request(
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
        """Call an endpoint that has not been declared.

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
        response = self.send(request, stream=reader.stream)
        try:
            response._check_status(redirects=True)
            context = Parser(self.converter, self).context(response, returns)
            return read_with(reader, response, context)
        finally:
            if not response._kept:
                response.close()

    # -- calling --------------------------------------------------------------

    def _run(
        self,
        owner: Service,
        plan: Plan,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> Any:
        """Call an endpoint."""
        request, bound = self._build(owner, plan, args, kwargs)
        if isinstance(plan.spec.reader, PagesReader):
            return Paginated(self._source(plan, request))
        stream = plan.spec.reader.stream or bool(plan.endpoint.options.get("stream"))
        if plan.spec.generator:
            return self._drive(plan, request, bound, stream)
        response = self.send(request, stream=stream)
        try:
            return self._interpret(plan, response)
        finally:
            if not response._kept:
                response.close()

    def _fetch_page(self, request: Request) -> Response:
        """Send the request for one page, and check the status."""
        response = self.send(request, stream=False)
        try:
            response._check_status(redirects=True)
            return response
        finally:
            response.close()

    def _interpret(self, plan: Plan, response: Response) -> Any:
        """Turn the response of a stub into its result."""
        options = plan.endpoint.options
        if response.status_code in plan.spec.none_on:
            response._drain()
            return self._nothing(plan, response)
        if options.get("raise_for_status", True):
            response._check_status(redirects=options.get("follow_redirects", True))
        if options.get("stream"):
            response._hand_over()
        return self._read(plan, response)

    def _drive(
        self,
        plan: Plan,
        first: Request,
        bound: inspect.BoundArguments,
        stream: bool,
    ) -> Any:
        """Run a generator endpoint: send what it yields, return what it returns."""
        function: Callable[..., Any] = plan.spec.declaration.function
        # Once it runs, the generator may change the request, so keep these.
        settings, owner, deadline = first._settings, first._owner, first._deadline
        generator = function(*bound.args, **bound.kwargs, request=first)
        response: Optional[Response] = None
        later = False
        try:
            request = next(generator)
            while True:
                if response is not None:
                    response.close()
                    response = None
                if not isinstance(request, Request):
                    raise TypeError(
                        f"{plan.spec.name} must yield a Request, "
                        f"not {type(request).__name__}"
                    )
                if request._settings is None:
                    request._settings, request._owner = settings, owner
                    request._deadline, request.endpoint = deadline, plan.endpoint
                    request._converter = self.converter
                    if request.timeout is None:
                        request.timeout = first.timeout
                # Only the first request can be answered with an example.
                request._follow_up = request._follow_up or later
                later = True
                try:
                    response = self.send(request, stream=stream)
                except WirecallError as error:
                    request = generator.throw(error)
                    continue
                request = generator.send(response)
        except StopIteration as stop:
            result = stop.value
        except BaseException:
            if response is not None:
                response.close()
            raise
        finally:
            generator.close()
        expected = result_kind(plan.spec.result)
        if isinstance(result, Response):
            if expected not in (Response, NO_ANNOTATION, Any, object):
                result.close()
                raise TypeError(
                    f"{plan.spec.name} returned the Response itself; use "
                    f"`return response.parse(...)`"
                )
            if stream:
                result._hand_over()
        if response is not None and not response._kept:
            response.close()
        return result
