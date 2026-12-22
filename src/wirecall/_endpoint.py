# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Declaring endpoints: decorators, and what they record."""

from __future__ import annotations

import functools
import inspect
import re
import typing
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass, field, replace
from typing import (
    TYPE_CHECKING,
    Any,
    Concatenate,
    Optional,
    ParamSpec,
    Protocol,
    TypedDict,
    TypeVar,
    Union,
    Unpack,
    overload,
)

from ._auth import Auth
from ._cache import Cache, check_cache
from ._headers import Headers
from ._markers import (
    BodyParam,
    FileParam,
    FormParam,
    ParamInfo,
    ParamMarker,
    PathParam,
    QueryParam,
)
from ._messages import AsyncResponse, Response, Timeout
from ._pages import STYLES, AsyncPaginated, Paginated, Pagination
from ._rate import RateLimits, as_limits
from ._readers import (
    NO_ANNOTATION,
    PagesReader,
    Reader,
    WithResponse,
    build_reader,
    check_form,
    data_type,
    result_kind,
)
from ._retry import Retry, is_idempotent
from ._send import ResendTo, check_origin
from ._stubs import body_mode
from ._types import (
    NoneType,
    allows_none,
    has_typevars,
    is_list,
    is_simple,
    is_union,
    members,
    metadata,
    strip,
    substitute,
    type_name,
    typevar_values,
    unalias,
)

if TYPE_CHECKING:
    from ._base import BaseService
    from ._converter import ConverterProtocol

P = ParamSpec("P")
R = TypeVar("R")
S = TypeVar("S", bound="BaseService")

_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


ErrorModels = Mapping[Union[int, str], Any]
"""The types of error bodies by status, ``"4XX"`` or ``"default"``."""


class EndpointOptions(TypedDict, total=False):
    """Options of the endpoint decorators.

    Each one overrides the value of the client for that endpoint only.

    Attributes:
        headers: Fixed headers. ``None`` removes one set by the service or the
            client.
        query: Fixed query parameters.
        json: Fixed keys of the JSON object in the body, such as
            ``{"stream": True}``. They win over the parameters. Without a body
            parameter, they are the body.
        timeout: Seconds for each wait, or a ``(connect, read)`` pair.
        deadline: Seconds allowed for the whole call.
        retry: A `Retry` policy, or ``None`` to turn retries off for good.
        request_rate_limit: One `RateLimit` or several, which count besides
            those of the service and the client. ``None`` means that no limit
            applies, for endpoints that the server does not count.
        cache: How to keep the answers of a ``GET``, as a `Cache`, or ``None`` to
            never keep them. `Paginated` results and generators do not take over
            the setting of the client, and only the first can have their own.
        auth: An `Auth` object, or ``None`` to never send credentials.
        raise_for_status: ``False`` returns error responses; only for endpoints
            that return `Response`.
        stream: ``True`` leaves the body unread; only for endpoints that return
            `Response`.
        chunk_size: The largest piece of a stream of ``bytes`` or ``str``.
        follow_redirects: ``False`` returns the redirect itself.
        resend_body_to: Other origins to which a redirect may send the body
            again, or a function that judges a URL.
        none_on: A status, or several, that mean ``None``, such as 404.
        stub: ``True`` ignores the body of the method.
        idempotent: Whether the request can be repeated without harm.
        idempotency_key: ``True``, or the name of a header, to send a unique
            key that lets the server recognise a repeated request.
        error_models: The types of error bodies, for `HTTPError.body`. The keys are
            statuses, ``"4XX"`` and similar, or ``"default"``.
        multipart: ``True`` sends forms as ``multipart/form-data`` even if no file
            is given.
        base_url: Another server for this endpoint, which gets the credentials
            too. With ``auth=None`` it gets neither them nor the headers of the
            client and the service, which may have a key. It counts only while the
            client uses the ``base_url`` of its class, so that a client for a test
            server never reaches the real one.
        pagination: How the pages of a list are linked: `CursorPages`, `LinkPages`,
            `OffsetPages` or `NumberPages`. The result type is then `Paginated` or
            `AsyncPaginated`.
        examples: Example responses by status, for tests: JSON data as the
            server sends it, or a `wirecall.MockResponse`. Sending ignores them;
            a `wirecall.testing.MockTransport` with ``examples=True`` answers
            with them.
    """

    headers: Mapping[str, Optional[str]]
    query: Mapping[str, Any]
    json: Mapping[str, Any]
    timeout: Timeout
    deadline: Optional[float]
    retry: Optional[Retry]
    request_rate_limit: RateLimits
    cache: Optional[Cache]
    auth: Optional[Auth]
    raise_for_status: bool
    stream: bool
    chunk_size: int
    follow_redirects: bool
    resend_body_to: ResendTo
    none_on: Union[int, typing.Collection[int]]
    stub: bool
    idempotent: bool
    idempotency_key: Union[bool, str]
    error_models: ErrorModels
    multipart: bool
    base_url: str
    pagination: Pagination
    examples: Mapping[int, Any]


class EndpointDecorator(Protocol):
    """Turns a method into an endpoint.

    Callers see the signature of the method. The result of a generator is what
    it returns at the end.
    """

    @overload
    def __call__(
        self, f: Callable[Concatenate[S, P], Generator[Any, Any, R]], /
    ) -> Callable[Concatenate[S, P], R]: ...
    @overload
    def __call__(
        self, f: Callable[Concatenate[S, P], R], /
    ) -> Callable[Concatenate[S, P], R]: ...
    def __call__(self, f: Any, /) -> Any:
        """Wrap the method."""


@dataclass(frozen=True)
class Endpoint:
    """Describes an endpoint.

    Attributes:
        name: The class and the method, such as ``Pets.get``.
        service: The class that has the method.
        method: The HTTP method.
        path: The path with its placeholders, from the base URL.
        options: The options of the decorator.
        signature: The signature as the author wrote it.
    """

    name: str
    service: type
    method: str
    path: str
    options: EndpointOptions
    signature: inspect.Signature = field(compare=False)

    @property
    def key(self) -> str:
        """The method and the path with placeholders, such as ``GET /pet/{pet_id}``.

        Example responses are found by it.
        """
        return f"{self.method} {self.path or '/'}"


@dataclass(eq=False)
class Declaration:
    """What a decorator records about a method. One per decorated method."""

    function: Callable[..., Any]
    method: str
    path: str
    options: EndpointOptions
    idempotent: bool
    name: str = ""
    definer: Any = None


@dataclass
class Spec:
    """An endpoint in the light of one class, before the converter is known."""

    declaration: Declaration
    owner: type
    name: str
    path: str
    parameters: list[tuple[ParamInfo, ParamMarker]]
    result: Any
    generator: bool
    reader: Reader
    none_on: frozenset[int]
    hints: dict[str, Any]
    bound: list[str]


class Unresolved(Exception):
    """A name in an annotation does not exist yet."""


def join_path(left: str, right: str) -> str:
    """Join two parts of a URL with exactly one slash; "" adds nothing."""
    if not right:
        return left
    return f"{left.rstrip('/')}/{right.lstrip('/')}"


def check_path(path: Any) -> str:
    """Return a path template, or raise if it is not valid."""
    if not isinstance(path, str):
        raise TypeError(f"the path must be a string, not {type(path).__name__}")
    if "?" in path or "#" in path:
        raise TypeError(f"the path {path!r} contains '?' or '#'; use query=")
    names = _PLACEHOLDER.findall(path)
    if any(c in _PLACEHOLDER.sub("", path) for c in "{}") or not all(
        name.isidentifier() for name in names
    ):
        raise TypeError(f"the path {path!r} has a malformed placeholder")
    if len(set(names)) != len(names):
        raise TypeError(f"the path {path!r} repeats a placeholder")
    return path


def placeholders(path: str) -> list[str]:
    """Return the names of the placeholders of a path."""
    return _PLACEHOLDER.findall(path)


def fill(path: str, values: Mapping[str, str]) -> str:
    """Put encoded values in the placeholders of a path."""
    return _PLACEHOLDER.sub(lambda match: values[match[1]], path)


def endpoints_of(cls: type) -> dict[str, Declaration]:
    """Return the endpoints that a class has, inherited ones included."""
    found: dict[str, Any] = {}
    for base in reversed(cls.__mro__):
        for name, value in vars(base).items():
            found[name] = value
    return {
        name: value._wirecall
        for name, value in found.items()
        if isinstance(getattr(value, "_wirecall", None), Declaration)
    }


def check_error_models(models: ErrorModels, converter: ConverterProtocol) -> None:
    """Check the keys and the types of ``error_models``.

    Raises:
        TypeError: A key is not a status, or a type cannot be read.
    """
    from ._readers import check_reader, custom_reader

    check = getattr(converter, "check", None)
    for key, tp in models.items():
        status = type(key) is int and 300 <= key < 600
        if not status and key not in ("3XX", "4XX", "5XX", "default"):
            raise TypeError(
                f"error_models has the key {key!r}; use a status from 300 to 599, "
                f"'4XX', '5XX' or 'default'"
            )
        custom = custom_reader(tp)
        if custom is not None:
            check_reader(custom, converter)
        elif check is not None:
            check(tp)


def error_model(models: ErrorModels, status: int) -> Any:
    """Return the type for a status, by the most specific key, or ``None``."""
    for key in (status, f"{status // 100}XX", "default"):
        if key in models:
            return models[key]
    return None


# -- decorators ---------------------------------------------------------------


def _declare(
    method: str, path: Any, options: EndpointOptions, idempotent: bool
) -> EndpointDecorator:
    """Check the arguments of a decorator, and return the decorator."""
    if callable(path):
        raise TypeError(
            "endpoint decorators need parentheses, such as @GET() or @GET('/path')"
        )
    if not isinstance(method, str) or not _TOKEN.fullmatch(method):
        raise TypeError(f"{method!r} is not a valid HTTP method")
    unknown = set(options) - set(EndpointOptions.__annotations__)
    if unknown:
        raise TypeError(f"unknown endpoint options: {', '.join(sorted(unknown))}")
    check_path(path)

    def decorate(function: Any) -> Any:
        if not inspect.isfunction(function):
            raise TypeError("an endpoint decorator must be applied to a method")
        declaration = Declaration(
            function,
            method,
            path,
            options,
            idempotent=options.get("idempotent", idempotent),
            name=function.__name__,
        )
        return make_wrapper(declaration)

    return typing.cast(EndpointDecorator, decorate)


def make_wrapper(declaration: Declaration) -> Any:
    """Return the function that callers use in place of the author's method."""
    function = declaration.function

    def check(self: Any) -> None:
        from ._base import BaseService

        if not isinstance(self, BaseService):
            raise TypeError(
                f"{function.__qualname__} is an endpoint, so its class must derive "
                f"from Service, AsyncService or a client"
            )

    endpoint: Any
    if inspect.iscoroutinefunction(function):

        @functools.wraps(function)
        async def async_endpoint(self: Any, /, *args: Any, **kwargs: Any) -> Any:
            check(self)
            return await self._wait(declaration, args, kwargs)

        endpoint = async_endpoint
    else:

        @functools.wraps(function)
        def sync_endpoint(self: Any, /, *args: Any, **kwargs: Any) -> Any:
            check(self)
            return self._call(declaration, args, kwargs)

        endpoint = sync_endpoint

    endpoint._wirecall = declaration
    return endpoint


def GET(path: str = "", **options: Unpack[EndpointOptions]) -> EndpointDecorator:
    """Declare an endpoint that uses GET.

    Args:
        path: The path, added to the one of the service. It may contain
            placeholders such as ``{pet_id}``.
        **options: See `EndpointOptions`.

    Raises:
        TypeError: The path or an option is not valid.
    """
    return _declare("GET", path, options, True)


def HEAD(path: str = "", **options: Unpack[EndpointOptions]) -> EndpointDecorator:
    """Declare an endpoint that uses HEAD. See `GET` for the arguments."""
    return _declare("HEAD", path, options, True)


def OPTIONS(path: str = "", **options: Unpack[EndpointOptions]) -> EndpointDecorator:
    """Declare an endpoint that uses OPTIONS. See `GET` for the arguments."""
    return _declare("OPTIONS", path, options, True)


def PUT(path: str = "", **options: Unpack[EndpointOptions]) -> EndpointDecorator:
    """Declare an endpoint that uses PUT. See `GET` for the arguments."""
    return _declare("PUT", path, options, True)


def DELETE(path: str = "", **options: Unpack[EndpointOptions]) -> EndpointDecorator:
    """Declare an endpoint that uses DELETE. See `GET` for the arguments."""
    return _declare("DELETE", path, options, True)


def POST(path: str = "", **options: Unpack[EndpointOptions]) -> EndpointDecorator:
    """Declare an endpoint that uses POST. See `GET` for the arguments.

    It is not retried by default, because that could repeat its effect.
    """
    return _declare("POST", path, options, False)


def PATCH(path: str = "", **options: Unpack[EndpointOptions]) -> EndpointDecorator:
    """Declare an endpoint that uses PATCH. See `GET` for the arguments.

    Only the fields that were set are sent. It is not retried by default,
    because that could repeat its effect.
    """
    return _declare("PATCH", path, options, False)


def HTTP(
    method: str, path: str = "", **options: Unpack[EndpointOptions]
) -> EndpointDecorator:
    """Declare an endpoint that uses any HTTP method.

    Args:
        method: The method, sent as written. An unknown one is not retried
            unless ``idempotent=True`` is given.
        path: The path; see `GET`.
        **options: See `EndpointOptions`.
    """
    return _declare(method, path, options, is_idempotent(method))


class Verb(Protocol):
    """A decorator factory for one HTTP method, made by `verb`."""

    def __call__(
        self, path: str = "", **options: Unpack[EndpointOptions]
    ) -> EndpointDecorator:
        """Declare an endpoint. See `GET` for the arguments."""
        ...


def verb(method: str, *, idempotent: bool = False) -> Verb:
    """Make a decorator for an HTTP method that has none.

    Args:
        method: The method, sent as written.
        idempotent: Whether its endpoints can be repeated without harm.

    Returns:
        A decorator factory that is used like `GET`.
    """
    if not isinstance(method, str) or not _TOKEN.fullmatch(method):
        raise TypeError(f"{method!r} is not a valid HTTP method")

    def declare(
        path: str = "", **options: Unpack[EndpointOptions]
    ) -> EndpointDecorator:
        return _declare(method, path, options, idempotent)

    declare.__name__ = method
    declare.__doc__ = f"Declare an endpoint that uses {method}."
    return declare


# -- analysis -----------------------------------------------------------------


def _find_marker(tp: Any) -> tuple[Any, list[ParamMarker]]:
    """Return a type without its markers, and the markers.

    A marker is also found inside an ``Optional``.
    """
    tp = unalias(tp)
    extra = metadata(tp)
    if extra:
        inner = typing.get_args(tp)[0]
        found = [item for item in extra if isinstance(item, ParamMarker)]
        rest = tuple(item for item in extra if not isinstance(item, ParamMarker))
        inner, more = _find_marker(inner)
        if rest:
            inner = typing.Annotated[(inner, *rest)]
        return inner, found + more
    if is_union(tp) and allows_none(tp):
        markers: list[ParamMarker] = []
        parts = []
        for member in typing.get_args(tp):
            bare, more = _find_marker(member) if metadata(member) else (member, [])
            parts.append(bare)
            markers += more
        if markers:
            return Union[tuple(parts)], markers
    return tp, []


def resolve_hints(declaration: Declaration, owner: Any) -> dict[str, Any]:
    """Return the annotations of an endpoint, with type variables filled in.

    Raises:
        Unresolved: One of them names something that does not exist yet.
    """
    try:
        hints = typing.get_type_hints(declaration.function, include_extras=True)
    except NameError as error:
        raise Unresolved(str(error)) from error
    values = typevar_values(owner, declaration.definer or owner)
    return {name: substitute(hint, values) for name, hint in hints.items()}


def analyse(
    declaration: Declaration,
    owner: type,
    prefix: str,
    wire_name: Callable[[str], str],
    *,
    whole: bool = True,
    bound: frozenset[str] = frozenset(),
) -> Spec:
    """Decide where each parameter goes and how the result is read.

    Args:
        declaration: The decorated method.
        owner: The class through which it is called.
        prefix: The path in front of the endpoint's own.
        wire_name: Turns a Python name into the one of the API.
        whole: Whether the prefix is complete, so that every placeholder is known.
        bound: The placeholders whose values the services bind.

    Raises:
        TypeError: The declaration is not valid.
        Unresolved: An annotation names something that does not exist yet.
    """
    name = f"{owner.__name__}.{declaration.name}"
    try:
        return _analyse(declaration, owner, name, prefix, wire_name, whole, bound)
    except TypeError as error:
        raise TypeError(f"{name}: {error}") from error


def _analyse(
    declaration: Declaration,
    owner: type,
    name: str,
    prefix: str,
    wire_name: Callable[[str], str],
    whole: bool,
    bound: frozenset[str],
) -> Spec:
    """Work out the parameters and the result of an endpoint."""
    function, options = declaration.function, declaration.options
    generator = body_mode(function, options.get("stub", False)) == "generator"
    is_async = getattr(owner, "_is_async", False)
    _check_keyword(function, is_async, generator)
    hints = resolve_hints(declaration, owner)
    path = join_path(prefix, declaration.path)
    open_names = placeholders(check_path(path))

    raw = list(inspect.signature(function).parameters.values())[1:]
    parameters: list[tuple[ParamInfo, ParamMarker]] = []
    unmarked_bodies = []
    has_request = False
    for position, parameter in enumerate(raw):
        kind = parameter.kind
        if kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD):
            raise TypeError(
                f"*args and **kwargs are not allowed ({parameter.name!r}); "
                f"use client.request() for open-ended queries"
            )
        if generator and parameter.name == "request":
            if kind is not parameter.KEYWORD_ONLY and position != len(raw) - 1:
                raise TypeError("`request` must be keyword-only or the last parameter")
            has_request = True
            continue
        hint = hints.get(parameter.name, Any)
        annotated = parameter.name in hints
        tp, markers = _find_marker(hint)
        if len(markers) > 1:
            raise TypeError(f"the parameter {parameter.name!r} has several markers")
        info = ParamInfo(
            parameter.name, tp, parameter.default, wire_name(parameter.name)
        )
        if markers:
            marker = markers[0]
            if isinstance(marker, PathParam):
                wanted = marker.name or parameter.name
                if whole and wanted not in open_names:
                    raise TypeError(
                        f"the path {path!r} has no placeholder {{{wanted}}}"
                    )
            elif parameter.name in open_names:
                raise TypeError(
                    f"{parameter.name!r} is a placeholder of the path, so it cannot "
                    f"have the marker {type(marker).__name__}"
                )
        elif parameter.name in open_names:
            marker = PathParam()
        elif not annotated or is_simple(tp):
            marker = QueryParam()
        else:
            _check_unmarked(info)
            marker = BodyParam()
            unmarked_bodies.append(parameter.name)
        parameters.append((info, marker))

    if generator and not has_request:
        raise TypeError(
            "a generator endpoint needs the parameter `*, request: Request = INJECTED`"
        )
    if not generator and any(info.type is _request_type() for info, _ in parameters):
        raise TypeError("a stub cannot have a Request parameter; use a generator")
    _check_placeholders(open_names, parameters, path, bound)
    parameters = _check_bodies(declaration.method, parameters, unmarked_bodies, whole)

    result = hints.get("return", NO_ANNOTATION)
    if "return" in hints and result is None:
        result = NoneType
    if generator:
        result = _generator_result(result)
    reader: Reader
    if "pagination" in options or result_kind(result) in (Paginated, AsyncPaginated):
        _check_pages(result, options, function, is_async)
        reader = PagesReader(result)
    else:
        reader = build_reader(result) if not generator else _generator_reader(result)
        opens = is_async and not inspect.iscoroutinefunction(function)
        check_form(result, reader, is_async, opens=opens)
        if is_async:
            _check_opening(opens, result, options)
    none_on = _check_options(declaration, result, generator, reader.stream)
    return Spec(
        declaration,
        owner,
        name,
        path,
        parameters,
        result,
        generator,
        reader,
        none_on,
        hints,
        [name for name in open_names if name in bound],
    )


def _check_keyword(function: Any, is_async: bool, generator: bool) -> None:
    """Check that ``async def`` is used in asynchronous classes, and only there."""
    if inspect.iscoroutinefunction(function) and not is_async:
        raise TypeError("an `async def` endpoint needs AsyncService or AsyncClient")
    if generator and is_async:
        raise TypeError(
            "generator endpoints need Service or Client; here, call endpoints from a "
            "plain `async def` method"
        )


def _check_pages(
    result: Any, options: EndpointOptions, function: Any, is_async: bool
) -> None:
    """Check an endpoint that has ``pagination`` or returns its result type."""
    wanted, other = Paginated, AsyncPaginated
    if is_async:
        wanted, other = other, wanted  # type: ignore[assignment]
    if inspect.isgeneratorfunction(function):
        raise TypeError("pagination cannot be used on a generator")
    if "pagination" not in options:
        raise TypeError(
            f"{result_kind(result).__name__} needs the option pagination, such as "
            f"pagination=LinkPages()"
        )
    if not isinstance(options["pagination"], STYLES):
        raise TypeError(
            "pagination must be CursorPages, LinkPages, OffsetPages or NumberPages, "
            "with its arguments"
        )
    if result_kind(result) is other:
        kind = "an asynchronous" if is_async else "a synchronous"
        raise TypeError(f"{kind} client needs {wanted.__name__}, not {other.__name__}")
    if result_kind(result) is not wanted or allows_none(result):
        raise TypeError(
            f"pagination needs the result type {wanted.__name__}[...], with the type "
            f"of one item"
        )
    if inspect.iscoroutinefunction(function):
        raise TypeError(
            "an endpoint that returns AsyncPaginated needs a plain `def`, because "
            "`async for` sends the requests"
        )


def _check_opening(opens: bool, result: Any, options: EndpointOptions) -> None:
    """Check the options that depend on whether ``async with`` sends the request."""
    stream = bool(options.get("stream"))
    if stream and not opens:
        raise TypeError(
            "stream=True needs a plain `def` that returns AsyncResponse, because "
            "`async with` sends the request"
        )
    if opens and not stream and result_kind(result) is AsyncResponse:
        raise TypeError(
            "an endpoint that returns AsyncResponse needs `async def`, or stream=True"
        )
    none_on = options.get("none_on", ())
    if opens and (isinstance(none_on, int) or len(none_on)):
        raise TypeError(
            "none_on cannot be used with `async with`; catch NotFound around the block"
        )


def _request_type() -> Any:
    """Return `Request`, imported late to avoid a cycle."""
    from ._messages import Request

    return Request


def _check_unmarked(info: ParamInfo) -> None:
    """Reject raw bodies without a marker, because they are ambiguous."""
    from ._markers import FilePart, is_raw_type

    if is_raw_type(info.type) or strip(info.type) is FilePart:
        raise TypeError(
            f"the parameter {info.name!r} of type {type_name(info.type)} needs a "
            f"marker: Body[...] or File[...]"
        )


def _check_placeholders(
    names: list[str],
    parameters: list[tuple[ParamInfo, ParamMarker]],
    path: str,
    bound: frozenset[str],
) -> None:
    """Check that the path and the path parameters agree."""
    filled = [
        marker.name or info.name
        for info, marker in parameters
        if isinstance(marker, PathParam)
    ]
    _check_once(filled, "fill the placeholder")
    for info, marker in parameters:
        if isinstance(marker, PathParam) and (marker.name or info.name) in bound:
            raise TypeError(
                f"the parameter {info.name!r} fills the placeholder "
                f"{{{marker.name or info.name}}}, which a service binds already; "
                f"remove the parameter, or the annotation in the service"
            )
    missing = [name for name in names if name not in filled and name not in bound]
    if missing:
        raise TypeError(
            f"the path {path!r} needs a parameter for "
            f"{', '.join('{' + name + '}' for name in missing)}"
        )


def _check_query_names(
    parameters: list[tuple[ParamInfo, ParamMarker]], converter: ConverterProtocol
) -> None:
    """Raise if two parameters, or fields of query models, send one name."""
    from ._markers import QueryParam

    names: list[str] = []
    for info, marker in parameters:
        if isinstance(marker, QueryParam):
            names.extend(marker.query_names(info, converter))
    _check_once(names, "send the query parameter")


def _check_once(names: list[str], what: str) -> None:
    """Raise if two parameters have the same name in the request."""
    for name in names:
        if names.count(name) > 1:
            raise TypeError(f"several parameters {what} {name!r}")


def _check_bodies(
    method: str,
    parameters: list[tuple[ParamInfo, ParamMarker]],
    unmarked: list[str],
    whole: bool,
) -> list[tuple[ParamInfo, ParamMarker]]:
    """Check that the parameters make at most one body.

    Only a ``whole`` client knows the keys, because its converter names them.
    """
    from ._markers import FileParam, FormParam

    bodies = [marker for _, marker in parameters if isinstance(marker, BodyParam)]
    forms = [m for _, m in parameters if isinstance(m, (FormParam, FileParam))]
    if unmarked and method in ("GET", "HEAD"):
        raise TypeError(
            f"{unmarked[0]!r} would be the body of a {method} request, which servers "
            f"often ignore; use Body[...] if that is what you want"
        )
    if bodies and forms:
        raise TypeError("a JSON or raw body cannot be combined with a form or a file")
    if unmarked and len(bodies) > 1:
        raise TypeError(
            f"{unmarked[0]!r} has no marker, but there is another body parameter; "
            f"mark each one with Body[...] to send them as keys of one object"
        )
    if len(bodies) > 1:
        if any(body._wirecall_whole for body in bodies):
            raise TypeError("an XML body cannot be combined with another body")
        if any(body.content_type for body in bodies):
            raise TypeError("a raw body cannot be combined with another body")
        keys = [
            marker.name or info.wire_name
            for info, marker in parameters
            if isinstance(marker, BodyParam)
        ]
        if whole:
            _check_once(keys, "have the key")
        return [
            (i, replace(m, embed=True)) if isinstance(m, BodyParam) else (i, m)
            for i, m in parameters
        ]
    return parameters


def _generator_result(result: Any) -> Any:
    """Return the third argument of ``Generator``, the type of the result."""
    if result is NO_ANNOTATION:
        return result
    origin = typing.get_origin(strip(result)) or strip(result)
    args = typing.get_args(strip(result))
    if origin is not typing.get_origin(Generator[Any, Any, Any]):
        raise TypeError(
            "a generator endpoint must be annotated with "
            "Generator[Request, Response, <result>]"
        )
    if len(args) < 3:
        return NO_ANNOTATION
    return NoneType if args[2] is None else args[2]


def _generator_reader(result: Any) -> Reader:
    """Return the reader that says whether the responses are streamed."""
    from ._readers import ResponseReader

    if result_kind(result) in (NoneType, None, Headers):
        # The body of the generator may want to look at the content.
        return ResponseReader()
    try:
        return build_reader(result)
    except TypeError:
        # The result need not be something that is read from a response.
        return ResponseReader()


def _check_options(
    declaration: Declaration, result: Any, generator: bool, streams: bool
) -> frozenset[int]:
    """Check that the options fit together and return the statuses of none_on."""
    options = declaration.options
    kind = result_kind(result)
    if not options.get("raise_for_status", True):
        if generator or kind not in (Response, AsyncResponse):
            raise TypeError("raise_for_status=False needs the result type Response")
    if options.get("stream") and kind not in (Response, AsyncResponse):
        raise TypeError("stream=True needs the result type Response")
    if not options.get("follow_redirects", True) and not generator:
        if kind not in (Response, AsyncResponse, Headers, None, NoneType):
            raise TypeError(
                "follow_redirects=False needs a generator, or the result type "
                "Response, Headers or None"
            )
    rate_limit = options.get("request_rate_limit")
    if rate_limit is not None:
        as_limits(rate_limit)
    if check_cache(options.get("cache")) is not None:
        if declaration.method != "GET":
            raise TypeError("cache works only for GET")
        if generator or streams or options.get("stream"):
            raise TypeError("cache does not work for a generator or a stream")
    if "examples" in options:
        from ._examples import check_examples_option

        check_examples_option(options["examples"])
    chunk_size = options.get("chunk_size", 1)
    if not isinstance(chunk_size, int) or chunk_size < 1:
        raise TypeError("chunk_size must be a positive integer")
    resend = options.get("resend_body_to")
    if resend is not None and not callable(resend):
        if isinstance(resend, str):
            raise TypeError("resend_body_to must be a set of origins, not a string")
        for origin in resend:
            try:
                check_origin(origin)
            except ValueError as error:
                raise TypeError(str(error)) from None
    if declaration.method == "HEAD" and not generator and result is not NO_ANNOTATION:
        allowed = (Response, AsyncResponse, Headers, None, NoneType)
        inner = data_type(result)
        empty = kind is WithResponse and strip(inner) in (None, NoneType)
        if kind not in allowed and not empty:
            raise TypeError(
                "HEAD has no body; use the result type Headers, Response or None"
            )
    none_on = options.get("none_on", ())
    statuses = frozenset({none_on} if isinstance(none_on, int) else none_on)
    if statuses:
        if generator:
            raise TypeError("none_on cannot be used on a generator; test the status")
        for status in statuses:
            if status != 304 and not 400 <= status < 500:
                raise TypeError("none_on accepts 4xx statuses and 304")
        if result is not NO_ANNOTATION and not allows_none(data_type(result)):
            raise TypeError("none_on needs a result type that allows None")
    return statuses


def _check_json(
    declaration: Declaration,
    parameters: list[tuple[ParamInfo, ParamMarker]],
    converter: ConverterProtocol,
) -> None:
    """Check the option ``json``, and that the body can be a JSON object."""
    from ._markers import JsonBody, is_raw_type

    keys: Any = declaration.options.get("json")
    if not isinstance(keys, Mapping) or not all(isinstance(key, str) for key in keys):
        raise TypeError("json must be a dict with the fixed keys of the body")
    if declaration.method in ("GET", "HEAD"):
        raise TypeError(f"json cannot be used with {declaration.method}; use query")
    converter.dump_json({key: converter.unstructure(keys[key]) for key in keys})
    for info, marker in parameters:
        raw = (
            isinstance(marker, BodyParam)
            and not isinstance(marker, JsonBody)
            and not marker.embed
            and (is_raw_type(info.type) or marker._wirecall_whole)
        )
        if raw or isinstance(marker, (FormParam, FileParam)):
            raise TypeError(f"json cannot change the raw body or form of {info.name!r}")
        if (
            isinstance(marker, BodyParam)
            and not marker.embed
            and all(is_simple(tp) or is_list(tp) for tp in members(info.type))
        ):
            raise TypeError(
                f"json needs a body that is a JSON object; {info.name!r} may need "
                f"BodyParam(embed=True)"
            )


def finish_wrapper(wrapper: Any, hints: dict[str, Any]) -> None:
    """Show callers the signature that they can use.

    The injected ``request`` is removed, and the result of a generator is the
    type that it returns. Sphinx reads ``__annotations__``, and everything else
    reads ``__signature__``.
    """
    function = wrapper._wirecall.function
    hints = dict(hints)
    generator = inspect.isgeneratorfunction(function)
    if generator:
        hints.pop("request", None)
        if "return" in hints:
            result = _generator_result(hints["return"])
            hints["return"] = Any if result is NO_ANNOTATION else result
    signature = inspect.signature(function)
    parameters = [
        parameter.replace(annotation=hints.get(parameter.name, parameter.empty))
        for parameter in signature.parameters.values()
        if not (generator and parameter.name == "request")
    ]
    result = hints.get("return", signature.empty)
    wrapper.__signature__ = signature.replace(
        parameters=parameters, return_annotation=result
    )
    wrapper.__annotations__ = hints


def is_open(declaration: Declaration, owner: type) -> bool:
    """Tell whether an endpoint still has type variables in a class."""
    if not getattr(owner, "__parameters__", ()):
        return False
    try:
        hints = resolve_hints(declaration, owner)
    except Unresolved:
        return True
    return any(
        has_typevars(member) for hint in hints.values() for member in members(hint)
    )


def endpoint_of(method: Any) -> Endpoint:
    """Return the description of an endpoint, for introspection and tests.

    Args:
        method: The endpoint, from a class (``Pets.get``) or from an instance
            (``api.pets.get``). The second one includes the enclosing paths.

    Raises:
        TypeError: It is not an endpoint.
    """
    declaration = getattr(method, "_wirecall", None)
    if not isinstance(declaration, Declaration):
        raise TypeError(f"{method!r} is not an endpoint")
    instance = getattr(method, "__self__", None)
    if instance is not None:
        owner, prefix = type(instance), instance._prefix
    else:
        function = getattr(method, "__func__", method)
        owner = getattr(function, "_wirecall_owner", declaration.definer)
        prefix = getattr(owner, "_path", "")
    return Endpoint(
        f"{owner.__name__}.{declaration.name}" if owner else declaration.name,
        owner,
        declaration.method,
        join_path(prefix, declaration.path),
        declaration.options,
        inspect.signature(declaration.function),
    )


@dataclass
class Plan:
    """Everything that a call needs, worked out once."""

    spec: Spec
    endpoint: Endpoint
    converter: ConverterProtocol
    signature: inspect.Signature


def make_plan(
    declaration: Declaration,
    owner: type,
    prefix: str,
    converter: ConverterProtocol,
    bound: frozenset[str] = frozenset(),
) -> Plan:
    """Check an endpoint with the converter of a client and prepare its calls.

    ``bound`` has the placeholders whose values the services bind.

    Raises:
        TypeError: The declaration is not valid.
        Unresolved: An annotation names something that does not exist yet.
    """
    from ._readers import check_reader

    spec = analyse(declaration, owner, prefix, converter.wire_name, bound=bound)
    try:
        for info, marker in spec.parameters:
            marker.check(info, converter)
        _check_query_names(spec.parameters, converter)
        if not spec.generator:
            check_reader(spec.reader, converter)
        check_error_models(declaration.options.get("error_models", {}), converter)
        if declaration.options.get("multipart") and not any(
            isinstance(marker, (FormParam, FileParam)) for _, marker in spec.parameters
        ):
            raise TypeError("multipart needs a Form or File parameter")
        if "json" in declaration.options:
            _check_json(declaration, spec.parameters, converter)
    except TypeError as error:
        raise TypeError(f"{spec.name}: {error}") from error
    except NameError as error:
        raise Unresolved(str(error)) from error
    function = declaration.function
    signature = inspect.signature(function)
    visible = [
        parameter.replace(annotation=parameter.empty)
        for parameter in signature.parameters.values()
        if not (spec.generator and parameter.name == "request")
    ]
    endpoint = Endpoint(
        spec.name,
        owner,
        declaration.method,
        spec.path,
        declaration.options,
        signature,
    )
    return Plan(spec, endpoint, converter, signature.replace(parameters=visible))
