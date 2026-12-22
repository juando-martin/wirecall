# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""What synchronous and asynchronous clients share: everything but sending."""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import replace
from types import MappingProxyType
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    Generic,
    Optional,
    ParamSpec,
    Self,
    TypeVar,
    Union,
    cast,
    overload,
)
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from ._auth import Auth, BasicAuth
from ._bound import Bindable, Place, bind, check_bound, find_bound, make_binding
from ._cache import DEFAULT_SIZE, Cache, Store, check_cache, choose
from ._clock import Deadline
from ._content import AsyncContent
from ._converter import Converter, ConverterProtocol
from ._endpoint import (
    Declaration,
    ErrorModels,
    Plan,
    Unresolved,
    analyse,
    check_error_models,
    check_path,
    endpoints_of,
    error_model,
    fill,
    finish_wrapper,
    is_open,
    join_path,
    make_plan,
    make_wrapper,
    resolve_hints,
)
from ._errors import HTTPError, default_error, read_problem
from ._headers import Headers
from ._markers import RequestBuilder, check_segments
from ._messages import (
    DEFAULT_LINE_LIMIT,
    BaseResponse,
    Limits,
    Request,
    Timeout,
    origin_of,
)
from ._middleware import Middleware, check_middleware
from ._pages import Source
from ._rate import RateCount, RateCounts, RateLimits, as_limits
from ._readers import (
    DEFAULT_CHUNK,
    PagesReader,
    Parser,
    Reader,
    WithResponse,
    WithResponseReader,
    build_reader,
    check_form,
    read_with,
    result_kind,
)
from ._retry import Retry, is_idempotent
from ._send import ResendTo, SendSettings, check_origin
from ._sentinels import UNSET, Unset
from ._version import __version__

P = ParamSpec("P")
ServiceT = TypeVar("ServiceT", bound="BaseService")
BaseClientT = TypeVar("BaseClientT", bound="BaseClient")

HeaderValues = Mapping[str, Optional[str]]

_SETTINGS = (
    "error_models",
    "headers",
    "timeout",
    "deadline",
    "retry",
    "request_rate_limit",
    "cache",
)
_SERVICE_NAMES = frozenset({"client", "error_for_response", *_SETTINGS})
_CLIENT_NAMES = _SERVICE_NAMES | {
    "auth",
    "base_url",
    "cache_size",
    "close",
    "converter",
    "error_body_chars",
    "errors",
    "max_line_length",
    "max_response_size",
    "middleware",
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
        if not (isinstance(cls, type) and issubclass(cls, BaseService)):
            raise TypeError("service() needs a subclass of Service or AsyncService")
        if issubclass(cls, BaseClient):
            raise TypeError("a client cannot be attached as a service")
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
    def __get__(self, instance: BaseService, owner: type) -> ServiceT: ...
    def __get__(self, instance: Optional[BaseService], owner: type) -> Any:
        if instance is None:
            return self
        attached = self.cls.__new__(self.cls)
        attached._prefix = join_path(instance._prefix, self.cls._path)
        attached.client = instance.client
        attached._wirecall_place = instance._wirecall_place.below(
            self._name, self.cls._wirecall_binds
        )
        attached.__init__()  # type: ignore[misc]
        # The instance attribute hides this descriptor from now on. If another thread
        # was faster, its service counts.
        return instance.__dict__.setdefault(self._name, attached)


class BaseService:
    """What `Service` and `AsyncService` share."""

    client: Any
    headers: HeaderValues = {}
    timeout: Union[Timeout, Unset] = UNSET
    deadline: Union[float, None, Unset] = UNSET
    retry: Union[Retry, None, Unset] = UNSET
    request_rate_limit: RateLimits = None
    cache: Union[Cache, None, Unset] = UNSET
    error_models: ErrorModels = {}

    _path: ClassVar[str] = ""
    _prefix: str = ""
    _is_async: ClassVar[bool] = False
    _reserved: ClassVar[frozenset[str]] = _SERVICE_NAMES

    # Long names, because services have private attributes of their own.
    # The placeholders of its own path that the class binds, in their order.
    _wirecall_binds: ClassVar[tuple[str, ...]] = ()
    _wirecall_place: Place = Place()

    def __init_subclass__(cls, *, path: Optional[str] = None, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if path is not None:
            cls._path = check_path(path)
        own = vars(cls).get("middleware")
        if isinstance(own, (tuple, list, Middleware)) and not hasattr(cls, "base_url"):
            raise TypeError(
                f"{cls.__name__}: a service has no middleware of its own; give it to "
                f"the client, and use request.endpoint to tell endpoints apart"
            )
        _check_names(cls)
        cls._wirecall_binds = find_bound(cls)
        _adopt_endpoints(cls)

    def __call__(self, *args: Any, **kwargs: Any) -> Self:
        """Return a copy of the service with values for the placeholders of its path.

        It binds the placeholders that the class annotates, as in ``user_id: int``.
        Every endpoint of the copy, and of the services below it, uses the values.

        Args:
            *args: The values, in the order of the placeholders.
            **kwargs: The values by name.

        Raises:
            TypeError: The service binds nothing or is bound already, or the values
                do not fit its placeholders.
            ValueError: A value is empty or contains a ``..`` segment.
        """
        cls = type(self)
        if not cls._wirecall_binds:
            raise TypeError(
                f"{cls.__name__} cannot be called: only a service that annotates a "
                f"placeholder of its own path can bind a value"
            )
        place = self._wirecall_place
        if place.values:
            raise TypeError(
                f"{cls.__name__} already has a value for "
                f"{', '.join(cls._wirecall_binds)}"
            )
        client: BaseClient = self.client
        binding = client._wirecall_binding(cls)
        values, texts = bind(self, binding, client.converter, args, kwargs)
        bound = cls.__new__(cls)
        bound._prefix = self._prefix
        bound.client = client
        bound._wirecall_place = replace(
            place, values=values, texts={**place.texts, **texts}
        )
        bound.__dict__.update(values)
        # Settings given to the attached service apply to all values, but nothing
        # that can change, such as a dict or a cache, is shared between them.
        for name in _SETTINGS:
            if name in self.__dict__:
                value = self.__dict__[name]
                setattr(bound, name, dict(value) if isinstance(value, dict) else value)
        bound.__init__()  # type: ignore[misc]
        return bound

    if not TYPE_CHECKING:  # type checkers would accept any attribute

        def __setattr__(self, name: str, value: Any) -> None:
            self._wirecall_check(name)
            super().__setattr__(name, value)

        def __delattr__(self, name: str) -> None:
            self._wirecall_check(name)
            super().__delattr__(name)

    def _wirecall_check(self, name: str) -> None:
        """Raise if an attribute is part of the path."""
        cls = type(self)
        if name in cls._wirecall_binds:
            raise AttributeError(
                f"{cls.__name__}.{name} is part of the path and cannot be changed; "
                f"bind another value with a new call"
            )


def _check_names(cls: type[BaseService]) -> None:
    """Reject names that the library uses, and services of the other form."""
    for name, value in vars(cls).items():
        declared = isinstance(getattr(value, "_wirecall", None), Declaration)
        if name in cls._reserved and (declared or isinstance(value, service)):
            raise TypeError(
                f"{cls.__name__}.{name}: the name {name!r} is used by the library; "
                f"choose another one"
            )
        if isinstance(value, service) and value.cls._is_async != cls._is_async:
            form = "AsyncService" if cls._is_async else "Service"
            raise TypeError(
                f"{cls.__name__}.{name}: {value.cls.__name__} cannot be attached "
                f"here; it must derive from {form}"
            )
    if "request_rate_limit" in vars(cls):
        try:
            as_limits(vars(cls)["request_rate_limit"])
        except TypeError as error:
            raise TypeError(f"{cls.__name__}: {error}") from None


def _adopt_endpoints(cls: type[BaseService]) -> None:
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
                analyse(
                    declaration,
                    cls,
                    cls._path,
                    str,
                    whole=False,
                    bound=frozenset(cls._wirecall_binds),
                )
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


def _services_of(cls: type) -> dict[str, type[BaseService]]:
    """Return the services attached to a class, inherited ones included."""
    found: dict[str, Any] = {}
    for base in reversed(cls.__mro__):
        found.update(vars(base))
    return {n: v.cls for n, v in found.items() if isinstance(v, service)}


def _tree(
    cls: type[BaseService],
    prefix: str,
    bound: frozenset[str] = frozenset(),
    above: tuple[type, ...] = (),
) -> Iterator[tuple[type[BaseService], str, frozenset[str]]]:
    """Yield a class and all the services below it.

    With each come its full path, and the placeholders in it that services bind.
    """
    if cls in above:
        return
    bound = bound.union(cls._wirecall_binds)
    yield cls, prefix, bound
    for child in _services_of(cls).values():
        path = join_path(prefix, child._path)
        yield from _tree(child, path, bound, (*above, cls))


def _check_errors(cls: type) -> bool:
    """Check the keys of ``errors``; tell whether any is a problem type.

    Raises:
        TypeError: A key is neither a status nor a problem type, or a value is not
            an `HTTPError` class.
    """
    errors = getattr(cls, "errors", {})
    has_types = False
    for key, kind in errors.items():
        if isinstance(key, str) and not isinstance(key, bool):
            if not key or key == "about:blank":
                raise TypeError(
                    f"{cls.__name__}.errors has the key {key!r}; a problem type must "
                    f"be a URI other than 'about:blank', which means only the status"
                )
            has_types = True
        elif not (isinstance(key, int) and not isinstance(key, bool)) or not (
            300 <= key <= 599
        ):
            raise TypeError(
                f"{cls.__name__}.errors has the key {key!r}; use a status from 300 "
                f"to 599 or the type of a problem"
            )
        if not (isinstance(kind, type) and issubclass(kind, HTTPError)):
            raise TypeError(
                f"{cls.__name__}.errors[{key!r}] must be a subclass of HTTPError"
            )
    return has_types


class BaseClient(BaseService):
    """What `Client` and `AsyncClient` share."""

    base_url: str = ""
    converter: ConverterProtocol = Converter()
    errors: Mapping[Union[int, str], type[HTTPError]] = {}
    middleware: Sequence[Middleware] = ()
    timeout: Union[Timeout, Unset] = (5.0, 30.0)
    deadline: Union[float, None, Unset] = None
    retry: Union[Retry, None, Unset] = None
    cache: Union[Cache, None, Unset] = None
    cache_size: int = DEFAULT_SIZE
    resend_body_to: Optional[ResendTo] = None
    max_response_size: Optional[int] = None
    max_line_length: Optional[int] = DEFAULT_LINE_LIMIT
    error_body_chars: int = 0
    auth: Any
    transport: Any
    _owns_transport: bool

    _reserved = _CLIENT_NAMES
    _plans: ClassVar[dict[Any, Plan]] = {}
    _wirecall_bindings: ClassVar[dict[type, dict[str, Bindable]]] = {}
    _problem_keys: ClassVar[bool] = False
    _unchecked: ClassVar[list[type[BaseService]]] = []

    def __init_subclass__(cls, *, path: Optional[str] = None, **kwargs: Any) -> None:
        if path is not None:
            raise TypeError("a Client has no path; put it in base_url")
        super().__init_subclass__(**kwargs)
        cls._plans = {}
        cls._wirecall_bindings = {}
        cls._unchecked = []
        cls._problem_keys = _check_errors(cls)
        if "middleware" in vars(cls):
            cls.middleware = check_middleware(vars(cls)["middleware"])
        if getattr(cls, "__parameters__", ()):
            return
        for owner, prefix, names in _tree(cls, ""):
            try:
                check_error_models(owner.error_models, cls.converter)
            except TypeError as error:
                raise TypeError(f"{owner.__name__}: {error}") from error
            except NameError:
                # A model names a class that comes later, so the first call checks it.
                cls._unchecked.append(owner)
            with suppress(Unresolved):  # tried again when a value is bound
                cls._wirecall_bindings[owner] = make_binding(owner, cls.converter)
            for declaration in endpoints_of(owner).values():
                cls._check_server(owner, declaration)
                try:
                    plan = make_plan(declaration, owner, prefix, cls.converter, names)
                except Unresolved:
                    continue
                cls._plans[declaration, owner, prefix, names] = plan
                _finish(owner, declaration, plan)

    @classmethod
    def _declared_server(cls) -> str:
        """Return the first ``base_url`` that a class of this client declares.

        A subclass for a test server changes the attribute, but then the servers of
        single endpoints must not count.
        """
        urls = (vars(base).get("base_url") for base in reversed(cls.__mro__))
        return next((url for url in urls if url), "")

    @classmethod
    def _check_server(cls, owner: type[BaseService], declaration: Declaration) -> None:
        """Check the ``base_url`` of an endpoint."""
        url = declaration.options.get("base_url")
        if url is None:
            return
        name = f"{owner.__name__}.{declaration.name}"
        if not cls._declared_server():
            raise TypeError(
                f"{name}: base_url of an endpoint needs a base_url in the client class"
            )
        try:
            login = _clean_base_url(url)[1]
        except ValueError as error:
            raise TypeError(f"{name}: {error}") from None
        if login is not None:
            raise TypeError(f"{name}: base_url of an endpoint cannot have a password")

    def _server(self, options: Mapping[str, Any]) -> str:
        """Return the URL in front of the path of an endpoint."""
        other: Optional[str] = options.get("base_url")
        if other is None:
            return self.base_url
        declared = _clean_base_url(self._declared_server())[0]
        if self.base_url.rstrip("/") != declared.rstrip("/"):
            return self.base_url
        return _clean_base_url(other)[0]

    def _configure(
        self,
        base_url: Optional[str],
        auth: Any,
        headers: Optional[HeaderValues],
        given: dict[str, Any],
    ) -> None:
        """Check and store the settings given to the constructor."""
        url = base_url if base_url is not None else type(self).base_url
        self.base_url, login = _clean_base_url(url)
        self.client = self
        self.auth = auth or login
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
        self.middleware = check_middleware(self.middleware)
        as_limits(self.request_rate_limit)
        self._rate_counts = RateCounts()
        check_cache(self.cache)
        self._wirecall_store = Store(self.cache_size)

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.base_url}>"

    def _copy(
        self: BaseClientT, headers: Optional[HeaderValues], given: dict[str, Any]
    ) -> BaseClientT:
        """Return a copy that shares the transport, with other settings."""
        copy = object.__new__(type(self))
        attached = _services_of(type(self))
        copy.__dict__.update(
            {name: v for name, v in self.__dict__.items() if name not in attached}
        )
        copy.client = copy
        copy._owns_transport = False
        middleware = given.pop("middleware", UNSET)
        if middleware is not UNSET:
            copy.middleware = check_middleware(middleware)
        cache, before = given.get("cache", UNSET), self._overrides.get("cache")
        if cache is not UNSET:
            check_cache(cache)
        if isinstance(cache, Cache) and cache.key is None and before is not None:
            given["cache"] = Cache(cache.ttl, key=before.key)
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

    def _error(self, response: BaseResponse) -> HTTPError:
        """Return the exception for an error status."""
        kind = None
        if self._problem_keys:
            problem = read_problem(response)
            if problem is not None:
                kind = self.errors.get(problem.type)
        if kind is None:
            kind = self.errors.get(response.status_code)
        return kind(response) if kind is not None else default_error(response)

    # -- building -------------------------------------------------------------

    def _absolute(self, path: str) -> str:
        """Return the URL for a path after ``base_url``, or for an absolute URL."""
        if path.lower().startswith(("http://", "https://")):
            return path
        return join_path(self.base_url, path)

    def _undeclared(
        self,
        method: str,
        path: str,
        returns: Any,
        query: Optional[Mapping[str, Any]],
        headers: Optional[Mapping[str, str]],
        json: Any,
        content: Any,
        timeout: Union[Timeout, Unset],
        deadline: Union[float, None, Unset],
        *,
        opens: bool = False,
    ) -> tuple[Request, Reader]:
        """Make the request of an endpoint that has not been declared."""
        if json is not UNSET and content is not None:
            raise TypeError("json and content cannot be combined")
        reader = build_reader(returns)
        check_form(returns, reader, self._is_async, opens=opens)
        url = self._absolute(path)
        local: dict[str, Any] = {}
        if timeout is not UNSET:
            local["timeout"] = timeout
        if deadline is not UNSET:
            local["deadline"] = deadline
        foreign = origin_of(url) != origin_of(self.base_url)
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
        request._settings = self._settings({}, None, is_idempotent(method), method)
        return request, reader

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

    def _bind(self, response: BaseResponse, request: Request) -> None:
        """Let a response read itself with the settings of the client."""
        owner: Any = request._owner or self
        chunk = DEFAULT_CHUNK
        if request.endpoint is not None:
            chunk = request.endpoint.options.get("chunk_size", DEFAULT_CHUNK)
        response._parser = Parser(self.converter, self, chunk)
        response._error_factory = owner.error_for_response
        options: Mapping[str, Any] = {}
        if request.endpoint is not None:
            options = cast(Mapping[str, Any], request.endpoint.options)
        places = (options.get("error_models", {}), owner.error_models)

        def find(status: int) -> Any:
            found = (error_model(m, status) for m in (*places, self.error_models))
            return next((model for model in found if model is not None), None)

        response._error_model = find

    def _plan(self, declaration: Declaration, owner: BaseService) -> Plan:
        """Return the plan of an endpoint, making it if it was not possible yet."""
        unchecked = type(self)._unchecked
        for late in tuple(unchecked):
            try:
                check_error_models(late.error_models, self.converter)
            except (TypeError, NameError) as error:
                raise TypeError(f"{late.__name__}: {error}") from error
            with suppress(ValueError):  # another thread may have done the same
                unchecked.remove(late)
        key = (declaration, type(owner), owner._prefix, owner._wirecall_place.bindable)
        plans = type(self)._plans
        plan = plans.get(key)
        if plan is None:
            try:
                plan = make_plan(
                    declaration,
                    type(owner),
                    owner._prefix,
                    self.converter,
                    owner._wirecall_place.bindable,
                )
            except Unresolved as error:
                raise TypeError(
                    f"{type(owner).__name__}.{declaration.name}: {error}"
                ) from error
            plans[key] = plan
            _finish(type(owner), declaration, plan)
        return plan

    def _wirecall_binding(self, owner: type[BaseService]) -> dict[str, Bindable]:
        """Return what a service binds, working it out if that was not possible yet."""
        bindings = type(self)._wirecall_bindings
        if owner not in bindings:
            try:
                bindings[owner] = make_binding(owner, self.converter)
            except Unresolved as error:
                raise TypeError(f"{owner.__name__}: {error}") from error
        return bindings[owner]

    def _setting(
        self, name: str, options: Mapping[str, Any], owner: Optional[BaseService]
    ) -> Any:
        """Look a setting up, from the most specific place to the least."""
        off = ("retry", "auth", "cache")
        if name in off and name in options and options[name] is None:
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
        self,
        options: Mapping[str, Any],
        owner: Optional[BaseService],
        idempotent: bool,
        method: Optional[str] = None,
    ) -> SendSettings:
        """Gather what the sender needs for one call, by precedence."""
        cache = self._setting("cache", options, owner)
        resend = options.get("resend_body_to", self.resend_body_to)
        return SendSettings(
            home=origin_of(self._server(options)),
            auth=self._setting("auth", options, None),
            retry=self._setting("retry", options, owner),
            idempotent=idempotent,
            method=method,
            key=_key_header(options),
            follow_redirects=options.get("follow_redirects", True),
            resend_body_to=resend,
            limits=Limits(
                self.max_response_size, self.max_line_length, self.error_body_chars
            ),
            cut_errors=options.get("raise_for_status", True),
            rates=self._rates(options, owner),
            middleware=tuple(self.middleware),
            cache=choose(cache, options, owner, self),
            store=self._wirecall_store,
            cookies=bool(getattr(self.transport, "keeps_cookies", False)),
        )

    def _rates(
        self, options: Mapping[str, Any], owner: Optional[BaseService]
    ) -> tuple[RateCount, ...]:
        """Return the counts of every rate limit of a call.

        The limits of the client, the service and the endpoint add up. ``None`` on
        the endpoint means that none applies, while an endpoint without the option
        has those of the others.
        """
        own = options.get("request_rate_limit", UNSET)
        if own is None:
            return ()
        places = [self.request_rate_limit, None if own is UNSET else own]
        if owner is not None and owner is not self:
            places.append(owner.request_rate_limit)
        limits = (limit for place in places for limit in as_limits(place))
        return self._rate_counts.of(limits)

    def _merged_headers(
        self, options: Mapping[str, Any], owner: Optional[BaseService], accept: str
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
        owner: Optional[BaseService],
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
            for name, value in options.get("headers", {}).items():
                if value is None:
                    headers.pop(name, None)
                else:
                    headers[name] = value
        else:
            headers = self._merged_headers(options, owner, accept)
        for name, value in builder.headers.pairs():
            headers[name] = value
        content, content_type = builder.body()
        if isinstance(content, AsyncContent) and not self._is_async:
            raise TypeError("only an AsyncClient can send an async iterable")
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
        owner: BaseService,
        plan: Plan,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> tuple[Request, inspect.BoundArguments]:
        """Make the request of an endpoint from the arguments of a call."""
        spec, endpoint = plan.spec, plan.endpoint
        options = cast(Mapping[str, Any], endpoint.options)
        check_bound(owner._wirecall_place, spec.name, spec.bound)
        try:
            bound = plan.signature.bind(owner, *args, **kwargs)
        except TypeError as error:
            raise TypeError(f"{spec.name}(): {error}") from None
        bound.apply_defaults()
        builder = RequestBuilder(
            self.converter,
            partial=endpoint.method == "PATCH",
            multipart=options.get("multipart", False),
            fixed=options.get("json", {}),
        )
        for info, marker in spec.parameters:
            builder.param = info
            try:
                marker.apply(builder, bound.arguments[info.name])
            except (TypeError, ValueError) as error:
                raise type(error)(f"{spec.name}(): {error}") from error
        path_values = {name: owner._wirecall_place.texts[name] for name in spec.bound}
        path_values.update(builder.path_values)
        path = fill(spec.path, path_values)
        if path_values:
            for segment in path.split("/"):
                check_segments(unquote(segment))
        server = self._server(options)
        url = join_path(server, path)
        fixed = options.get("query", {})
        # Without credentials on another server, it must not get a key that is in
        # the headers of the client either.
        distrusted = (
            "auth" in options
            and options["auth"] is None
            and origin_of(server) != origin_of(self.base_url)
        )
        request = self._assemble(
            endpoint.method,
            url,
            builder,
            options,
            owner,
            spec.reader.accept,
            fixed,
            foreign=distrusted,
        )
        name = _key_header(options)
        if name is not None and name not in request.headers:
            request.headers[name] = str(uuid.uuid4())
            request._automatic_key = name
        request.endpoint = endpoint
        request._owner = owner
        request._settings = self._settings(
            options, owner, spec.declaration.idempotent, endpoint.method
        )
        asks_anew = spec.generator or isinstance(spec.reader, PagesReader)
        if asks_anew and "cache" not in options:
            # Pages of different ages do not fit together, and a generator may ask
            # until something has changed.
            request._settings = replace(request._settings, cache=None)
        return request, bound

    def _source(self, plan: Plan, request: Request) -> Source:
        """Return what a paginated result needs."""
        reader = cast(PagesReader, plan.spec.reader)
        style = cast(Mapping[str, Any], plan.endpoint.options)["pagination"]
        return Source(self, request, style, reader.item, request._automatic_key)

    # -- reading --------------------------------------------------------------

    def _nothing(self, plan: Plan, response: BaseResponse) -> Any:
        """Return the result for a status of ``none_on``."""
        if result_kind(plan.spec.result) is WithResponse:
            return WithResponseReader.wrap(None, response)
        return None

    def _read(self, plan: Plan, response: BaseResponse) -> Any:
        """Read the result of a stub from a response with a good status."""
        spec = plan.spec
        chunk = plan.endpoint.options.get("chunk_size", DEFAULT_CHUNK)
        context = Parser(self.converter, self, chunk).context(response, spec.result)
        return read_with(spec.reader, response, context)


def _key_header(options: Mapping[str, Any]) -> Optional[str]:
    """Return the header for the key of the option ``idempotency_key``, if set."""
    key = options.get("idempotency_key")
    if not key:
        return None
    return key if isinstance(key, str) else "Idempotency-Key"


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
    if not isinstance(owner, BaseService) or not isinstance(declaration, Declaration):
        raise TypeError("build_request() needs an endpoint such as api.pets.get")
    client: BaseClient = owner.client
    plan = client._plan(declaration, owner)
    return client._build(owner, plan, args, kwargs)[0]
