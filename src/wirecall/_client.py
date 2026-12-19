# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""Services, clients, and the course of one call."""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Callable, Iterator, Mapping
from types import MappingProxyType
from typing import (
    Any,
    ClassVar,
    Generic,
    Optional,
    ParamSpec,
    TypeVar,
    Union,
    cast,
    overload,
)
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from ._auth import Auth, BasicAuth
from ._clock import Deadline
from ._converter import Converter, ConverterProtocol
from ._endpoint import (
    Declaration,
    Plan,
    Unresolved,
    analyse,
    check_path,
    endpoints_of,
    fill,
    finish_wrapper,
    is_idempotent,
    is_open,
    join_path,
    make_plan,
    make_wrapper,
    resolve_hints,
)
from ._errors import HTTPError, WirecallError, default_error
from ._headers import Headers
from ._markers import RequestBuilder, check_segments
from ._messages import (
    DEFAULT_LINE_LIMIT,
    Limits,
    Request,
    Response,
    Timeout,
    origin_of,
)
from ._readers import (
    DEFAULT_CHUNK,
    NO_ANNOTATION,
    Parser,
    WithResponse,
    WithResponseReader,
    build_reader,
    read_with,
    result_kind,
)
from ._retry import Retry
from ._send import ResendTo, Sender, SendSettings, check_origin
from ._sentinels import UNSET, Unset
from ._transport import Transport
from ._version import __version__
from .backends import HttpxTransport

T = TypeVar("T")
P = ParamSpec("P")
ServiceT = TypeVar("ServiceT", bound="Service")
ClientT = TypeVar("ClientT", bound="Client")

HeaderValues = Mapping[str, Optional[str]]

_SERVICE_NAMES = frozenset(
    {"client", "error_for_response", "headers", "timeout", "deadline", "retry"}
)
_CLIENT_NAMES = _SERVICE_NAMES | {
    "auth",
    "base_url",
    "close",
    "converter",
    "error_body_chars",
    "errors",
    "max_line_length",
    "max_response_size",
    "request",
    "resend_body_to",
    "send",
    "transport",
    "with_options",
}


class service(Generic[ServiceT]):
    """Attaches a service to a client or to another service.

    The service is created when it is first used, once per instance.

    Args:
        cls: The service class. Its type variables must be filled in.

    Raises:
        TypeError: The class is not a service, or is still generic.
    """

    def __init__(self, cls: type[ServiceT]) -> None:
        if not (isinstance(cls, type) and issubclass(cls, Service)):
            raise TypeError("service() needs a subclass of Service")
        if issubclass(cls, Client):
            raise TypeError("a Client cannot be attached as a service")
        if getattr(cls, "__parameters__", ()):
            raise TypeError(
                f"{cls.__name__} has open type variables; derive a class that fills "
                f"them in, such as class Pets({cls.__name__}[Pet])"
            )
        self.cls = cls
        self._name = ""

    def __set_name__(self, owner: type, name: str) -> None:
        self._name = name

    @overload
    def __get__(self, instance: None, owner: type) -> service[ServiceT]: ...
    @overload
    def __get__(self, instance: Service, owner: type) -> ServiceT: ...
    def __get__(self, instance: Optional[Service], owner: type) -> Any:
        if instance is None:
            return self
        attached = self.cls.__new__(self.cls)
        attached._prefix = join_path(instance._prefix, self.cls._path)
        attached.client = instance.client
        attached.__init__()  # type: ignore[misc]
        # The instance attribute hides this descriptor from now on.
        instance.__dict__[self._name] = attached
        return attached


class Service:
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
    """

    client: Any
    headers: HeaderValues = {}
    timeout: Union[Timeout, Unset] = UNSET
    deadline: Union[float, None, Unset] = UNSET
    retry: Union[Retry, None, Unset] = UNSET

    _path: ClassVar[str] = ""
    _prefix: str = ""

    def __init_subclass__(cls, *, path: Optional[str] = None, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if path is not None:
            cls._path = check_path(path)
        _check_names(cls)
        _adopt_endpoints(cls)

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


def _check_names(cls: type[Service]) -> None:
    """Reject endpoints and services that would hide library names."""
    reserved = _SERVICE_NAMES
    if any(base.__name__ == "Client" and base is not cls for base in cls.__mro__):
        reserved = _CLIENT_NAMES
    for name, value in vars(cls).items():
        declared = isinstance(getattr(value, "_wirecall", None), Declaration)
        if name in reserved and (declared or isinstance(value, service)):
            raise TypeError(
                f"{cls.__name__}.{name}: the name {name!r} is used by the library; "
                f"choose another one"
            )


def _adopt_endpoints(cls: type[Service]) -> None:
    """Name the endpoints of a new class, check them and fill in their types."""
    own = vars(cls)
    for name, declaration in endpoints_of(cls).items():
        if name in own:
            if declaration.definer is None:
                declaration.definer, declaration.name = cls, name
        elif getattr(declaration.definer, "__parameters__", ()):
            # Give the class its own copy, with the real types.
            copy = make_wrapper(declaration)
            copy.__name__ = name
            copy.__qualname__ = f"{cls.__qualname__}.{name}"
            setattr(cls, name, copy)
        else:
            continue
        wrapper = vars(cls)[name]
        wrapper._wirecall_owner = cls
        try:
            finish_wrapper(wrapper, resolve_hints(declaration, cls))
            if not is_open(declaration, cls):
                # Only a client knows the placeholders of the enclosing services.
                analyse(declaration, cls, cls._path, str, whole=False)
        except Unresolved:
            # Tried again when a client class is created, and on the first call.
            continue


def _finish(owner: type, declaration: Declaration, plan: Plan) -> None:
    """Complete a signature whose types did not exist when it was declared."""
    wrapper = getattr(owner, declaration.name, None)
    if getattr(wrapper, "_wirecall", None) is not declaration:
        return
    if "__signature__" not in vars(wrapper):
        finish_wrapper(wrapper, plan.spec.hints)


def _services_of(cls: type) -> dict[str, type[Service]]:
    """Return the services attached to a class, inherited ones included."""
    found: dict[str, Any] = {}
    for base in reversed(cls.__mro__):
        found.update(vars(base))
    return {n: v.cls for n, v in found.items() if isinstance(v, service)}


def _tree(
    cls: type[Service], prefix: str, above: tuple[type, ...] = ()
) -> Iterator[tuple[type[Service], str]]:
    """Yield a class and all the services below it, with their full paths."""
    if cls in above:
        return
    yield cls, prefix
    for child in _services_of(cls).values():
        yield from _tree(child, join_path(prefix, child._path), (*above, cls))


class Client(Service):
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
        transport: The transport to use instead of a new `HttpxTransport`. You
            close it.
        resend_body_to: Other origins to which a redirect may send a body again.
        max_response_size: The largest body to read into memory, in bytes after
            decompression.
        max_line_length: The longest line of a stream, in bytes.
        error_body_chars: How much of the body to show in the text of an
            `HTTPError`. Bodies can hold secrets, so the default is 0.

    Attributes:
        converter: Converts models. Set it in the class.
        errors: Maps statuses to your own subclasses of `HTTPError`. Set it in
            the class.
        transport: The transport in use.
        auth: The credentials in use.
    """

    base_url: str = ""
    converter: ConverterProtocol = Converter()
    errors: Mapping[int, type[HTTPError]] = {}
    timeout: Union[Timeout, Unset] = (5.0, 30.0)
    deadline: Union[float, None, Unset] = None
    retry: Union[Retry, None, Unset] = None
    resend_body_to: Optional[ResendTo] = None
    max_response_size: Optional[int] = None
    max_line_length: Optional[int] = DEFAULT_LINE_LIMIT
    error_body_chars: int = 0
    auth: Optional[Auth]
    transport: Transport

    _plans: ClassVar[dict[Any, Plan]] = {}

    def __init_subclass__(cls, *, path: Optional[str] = None, **kwargs: Any) -> None:
        if path is not None:
            raise TypeError("a Client has no path; put it in base_url")
        super().__init_subclass__(**kwargs)
        cls._plans = {}
        if getattr(cls, "__parameters__", ()):
            return
        for owner, prefix in _tree(cls, ""):
            for declaration in endpoints_of(owner).values():
                try:
                    plan = make_plan(declaration, owner, prefix, cls.converter)
                except Unresolved:
                    continue
                cls._plans[declaration, owner, prefix] = plan
                _finish(owner, declaration, plan)

    def __init__(
        self,
        base_url: Optional[str] = None,
        *,
        timeout: Union[Timeout, Unset] = UNSET,
        deadline: Union[float, None, Unset] = UNSET,
        headers: Optional[HeaderValues] = None,
        auth: Optional[Auth] = None,
        retry: Union[Retry, None, Unset] = UNSET,
        transport: Optional[Transport] = None,
        resend_body_to: Union[ResendTo, None, Unset] = UNSET,
        max_response_size: Union[int, None, Unset] = UNSET,
        max_line_length: Union[int, None, Unset] = UNSET,
        error_body_chars: Union[int, Unset] = UNSET,
    ) -> None:
        url = base_url if base_url is not None else type(self).base_url
        self.base_url, login = _clean_base_url(url)
        self.client = self
        self.auth = auth or login
        given = {
            "timeout": timeout,
            "deadline": deadline,
            "retry": retry,
            "resend_body_to": resend_body_to,
            "max_response_size": max_response_size,
            "max_line_length": max_line_length,
            "error_body_chars": error_body_chars,
        }
        for name, value in given.items():
            if value is not UNSET:
                setattr(self, name, value)
        if headers is not None:
            self.headers = headers
        if self.resend_body_to is not None and not callable(self.resend_body_to):
            if isinstance(self.resend_body_to, str):
                raise TypeError("resend_body_to must be a set of origins, not a string")
            for origin in self.resend_body_to:
                check_origin(origin)
        self._overrides: dict[str, Any] = {}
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

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.base_url}>"

    def with_options(
        self: ClientT,
        *,
        timeout: Union[Timeout, Unset] = UNSET,
        deadline: Union[float, None, Unset] = UNSET,
        headers: Optional[HeaderValues] = None,
        retry: Union[Retry, None, Unset] = UNSET,
        auth: Union[Auth, None, Unset] = UNSET,
    ) -> ClientT:
        """Return a copy of the client with other settings.

        They win over the ones of the endpoints, except that ``retry=None`` and
        ``auth=None`` on an endpoint always hold. The copy shares the transport,
        and closing it does not close the transport.

        Args:
            timeout: Seconds for each wait, or a ``(connect, read)`` pair.
            deadline: Seconds allowed for each whole call.
            headers: Headers to add to every request.
            retry: The retry policy, or ``None`` for none.
            auth: The credentials, or ``None`` for none.
        """
        copy = object.__new__(type(self))
        attached = _services_of(type(self))
        copy.__dict__.update(
            {name: v for name, v in self.__dict__.items() if name not in attached}
        )
        copy.client = copy
        copy._owns_transport = False
        given = {"timeout": timeout, "deadline": deadline, "retry": retry, "auth": auth}
        copy._overrides = {
            **self._overrides,
            **{name: value for name, value in given.items() if value is not UNSET},
        }
        if headers is not None:
            copy._overrides["headers"] = {
                **self._overrides.get("headers", {}),
                **headers,
            }
        return copy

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
            settings = self._settings({}, None, is_idempotent(request.method))
            request = self._completed(request)
        response = Sender(self.transport, settings, stream).send(request)
        self._bind(response, request)
        return response

    def _completed(self, request: Request) -> Request:
        """Return a copy of a plain request, with the settings it leaves open."""
        request = request.copy()
        if request.timeout is None:
            request.timeout = self._setting("timeout", {}, None)
        seconds = self._setting("deadline", {}, None)
        if request._deadline is None and seconds is not None:
            request._deadline = Deadline(seconds)
        if request._converter is None:
            request._converter = self.converter
        return request

    def _bind(self, response: Response, request: Request) -> None:
        """Let a response read itself with the settings of the client."""
        owner: Service = request._owner or self
        chunk = DEFAULT_CHUNK
        if request.endpoint is not None:
            chunk = request.endpoint.options.get("chunk_size", DEFAULT_CHUNK)
        response._parser = Parser(self.converter, self, chunk)
        response._error_factory = owner.error_for_response

    def error_for_response(self, response: Response) -> HTTPError:
        """Return the exception for an error response.

        By default it looks the status up in ``errors``, and then in the
        exceptions of the library.

        Args:
            response: The response, whose body has been read.
        """
        kind = self.errors.get(response.status_code)
        return kind(response) if kind is not None else default_error(response)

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
        if json is not UNSET and content is not None:
            raise TypeError("json and content cannot be combined")
        reader = build_reader(returns)
        absolute = path.lower().startswith(("http://", "https://"))
        url = path if absolute else join_path(self.base_url, path)
        local: dict[str, Any] = {}
        if timeout is not UNSET:
            local["timeout"] = timeout
        if deadline is not UNSET:
            local["deadline"] = deadline
        foreign = absolute and origin_of(url) != origin_of(self.base_url)
        builder = RequestBuilder(self.converter, partial=method == "PATCH")
        if json is not UNSET:
            builder.set_json(json)
        elif content is not None:
            builder.set_raw(content)
        request = self._assemble(
            method,
            url,
            builder,
            {},
            None,
            reader.accept,
            query or {},
            foreign,
            local,
        )
        for name, value in (headers or {}).items():
            request.headers[name] = value
        request._trusted_headers = frozenset(name.lower() for name in headers or {})
        request._settings = self._settings({}, None, is_idempotent(method))
        response = self.send(request, stream=reader.stream)
        try:
            response._check_status(redirects=True)
            context = Parser(self.converter, self).context(response, returns)
            return read_with(reader, response, context)
        finally:
            if not response._kept:
                response.close()

    # -- building -------------------------------------------------------------

    def _plan(self, declaration: Declaration, owner: Service) -> Plan:
        """Return the plan of an endpoint, making it if it was not possible yet."""
        key = (declaration, type(owner), owner._prefix)
        plans = type(self)._plans
        plan = plans.get(key)
        if plan is None:
            try:
                plan = make_plan(
                    declaration, type(owner), owner._prefix, self.converter
                )
            except Unresolved as error:
                raise TypeError(
                    f"{type(owner).__name__}.{declaration.name}: {error}"
                ) from error
            plans[key] = plan
            _finish(type(owner), declaration, plan)
        return plan

    def _setting(
        self, name: str, options: Mapping[str, Any], owner: Optional[Service]
    ) -> Any:
        """Look a setting up, from the most specific place to the least."""
        if name in ("retry", "auth") and name in options and options[name] is None:
            return None
        if name in self._overrides:
            return self._overrides[name]
        if name in options:
            return options[name]
        if owner is not None and owner is not self:
            value = getattr(owner, name, UNSET)
            if value is not UNSET:
                return value
        return getattr(self, name)

    def _settings(
        self, options: Mapping[str, Any], owner: Optional[Service], idempotent: bool
    ) -> SendSettings:
        """Gather what the sender needs for one call, by precedence."""
        resend = options.get("resend_body_to", self.resend_body_to)
        return SendSettings(
            home=origin_of(self.base_url),
            auth=self._setting("auth", options, None),
            retry=self._setting("retry", options, owner),
            idempotent=idempotent or bool(options.get("idempotency_key")),
            follow_redirects=options.get("follow_redirects", True),
            resend_body_to=resend,
            limits=Limits(
                self.max_response_size, self.max_line_length, self.error_body_chars
            ),
            cut_errors=options.get("raise_for_status", True),
        )

    def _merged_headers(
        self, options: Mapping[str, Any], owner: Optional[Service], accept: str
    ) -> Headers:
        """Merge the headers of every level; ``None`` removes one."""
        levels: list[HeaderValues] = [
            {"User-Agent": f"wirecall/{__version__}", "Accept": accept},
            type(self).headers,
            self.__dict__.get("headers", {}),
        ]
        if owner is not None and owner is not self:
            levels.append(owner.headers)
        levels.append(options.get("headers", {}))
        levels.append(self._overrides.get("headers", {}))
        merged: dict[str, tuple[str, Optional[str]]] = {}
        for level in levels:
            for name, value in level.items():
                merged[name.lower()] = (name, value)
        return Headers((name, v) for name, v in merged.values() if v is not None)

    def _assemble(
        self,
        method: str,
        url: str,
        builder: RequestBuilder,
        options: Mapping[str, Any],
        owner: Optional[Service],
        accept: str,
        query: Mapping[str, Any],
        foreign: bool = False,
        call: Mapping[str, Any] = MappingProxyType({}),
    ) -> Request:
        """Put the parts of a request together and start its deadline.

        The settings in ``call`` were given for this call, so they win.
        """
        limits = {
            name: call[name] if name in call else self._setting(name, options, owner)
            for name in ("timeout", "deadline")
        }
        seconds = limits["deadline"]
        deadline = Deadline(seconds) if seconds is not None else None
        pairs = list(builder.query)
        for name, value in query.items():
            text = self.converter.to_param(value)
            texts = text if isinstance(text, list) else [text]
            pairs += [(name, item) for item in texts if item is not None]
        if pairs:
            encoded = "&".join(
                f"{quote(name, safe='')}={quote(value, safe='')}"
                for name, value in pairs
            )
            parts = urlsplit(url)
            together = f"{parts.query}&{encoded}" if parts.query else encoded
            url = urlunsplit(parts._replace(query=together, fragment=""))
        if foreign:
            headers = Headers(
                {"User-Agent": f"wirecall/{__version__}", "Accept": accept}
            )
        else:
            headers = self._merged_headers(options, owner, accept)
        for name, value in builder.headers.pairs():
            headers[name] = value
        content, content_type = builder.body()
        if content_type is not None and not self._keeps_type(headers, builder, options):
            headers["Content-Type"] = content_type
        request = Request(method, url, headers=headers, content=content)
        request.timeout = limits["timeout"]
        request._deadline = deadline
        request._converter = self.converter
        request._secret_query = frozenset(builder._secret_query)
        request._secret_headers = frozenset(builder._secret_headers)
        return request

    @staticmethod
    def _keeps_type(
        headers: Headers, builder: RequestBuilder, options: Mapping[str, Any]
    ) -> bool:
        """Tell whether a media type from the headers wins over the body's own."""
        if "Content-Type" in builder.headers:
            return True
        if builder.own_type == "always":
            return False
        if builder.own_type == "over defaults":
            own = options.get("headers", {})
            return any(name.lower() == "content-type" for name in own)
        return "Content-Type" in headers

    def _build(
        self,
        owner: Service,
        plan: Plan,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> tuple[Request, inspect.BoundArguments]:
        """Make the request of an endpoint from the arguments of a call."""
        spec, endpoint = plan.spec, plan.endpoint
        options = cast(Mapping[str, Any], endpoint.options)
        try:
            bound = plan.signature.bind(owner, *args, **kwargs)
        except TypeError as error:
            raise TypeError(f"{spec.name}(): {error}") from None
        bound.apply_defaults()
        builder = RequestBuilder(self.converter, partial=endpoint.method == "PATCH")
        for info, marker in spec.parameters:
            builder.param = info
            try:
                marker.apply(builder, bound.arguments[info.name])
            except (TypeError, ValueError) as error:
                raise type(error)(f"{spec.name}(): {error}") from error
        path = fill(spec.path, builder.path_values)
        if builder.path_values:
            for segment in path.split("/"):
                check_segments(unquote(segment))
        url = join_path(self.base_url, path)
        fixed = options.get("query", {})
        request = self._assemble(
            endpoint.method, url, builder, options, owner, spec.reader.accept, fixed
        )
        key = options.get("idempotency_key")
        if key:
            name = key if isinstance(key, str) else "Idempotency-Key"
            if name not in request.headers:
                request.headers[name] = str(uuid.uuid4())
        request.endpoint = endpoint
        request._owner = owner
        request._settings = self._settings(options, owner, spec.declaration.idempotent)
        return request, bound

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
        stream = plan.spec.reader.stream or bool(plan.endpoint.options.get("stream"))
        if plan.spec.generator:
            return self._drive(plan, request, bound, stream)
        response = self.send(request, stream=stream)
        try:
            return self._interpret(plan, response)
        finally:
            if not response._kept:
                response.close()

    def _interpret(self, plan: Plan, response: Response) -> Any:
        """Turn the response of a stub into its result."""
        spec, options = plan.spec, plan.endpoint.options
        if response.status_code in spec.none_on:
            response._drain()
            if result_kind(spec.result) is WithResponse:
                return WithResponseReader.wrap(None, response)
            return None
        if options.get("raise_for_status", True):
            response._check_status(redirects=options.get("follow_redirects", True))
        if options.get("stream"):
            response._hand_over()
        chunk = options.get("chunk_size", DEFAULT_CHUNK)
        context = Parser(self.converter, self, chunk).context(response, spec.result)
        return read_with(spec.reader, response, context)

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


def _clean_base_url(url: str) -> tuple[str, Optional[Auth]]:
    """Check a base URL, and turn its user info into credentials."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("base_url must be an absolute http or https URL")
    if parts.query or parts.fragment:
        raise ValueError("base_url cannot have a query or a fragment")
    login = None
    if "@" in parts.netloc:
        login = BasicAuth(unquote(parts.username or ""), unquote(parts.password or ""))
        parts = parts._replace(netloc=parts.netloc.rpartition("@")[2])
    return urlunsplit(parts), login


def build_request(
    method: Callable[P, Any], /, *args: P.args, **kwargs: P.kwargs
) -> Request:
    """Return the request that a call would send, without sending it.

    Credentials are not added, and the body of a generator does not run.

    Args:
        method: The endpoint of an instance, such as ``api.pets.get``.
        *args: The arguments of the call.
        **kwargs: The keyword arguments of the call.

    Raises:
        TypeError: It is not an endpoint of an instance, or the arguments do
            not fit.
    """
    owner = getattr(method, "__self__", None)
    declaration = getattr(method, "_wirecall", None)
    if not isinstance(owner, Service) or not isinstance(declaration, Declaration):
        raise TypeError("build_request() needs an endpoint such as api.pets.get")
    client: Client = owner.client
    plan = client._plan(declaration, owner)
    return client._build(owner, plan, args, kwargs)[0]
