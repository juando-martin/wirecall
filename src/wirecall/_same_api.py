# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Comparing the synchronous and the asynchronous form of an API."""

from __future__ import annotations

import collections.abc as cabc
import functools
import inspect
import io
import sys
import types
import typing
from collections.abc import Iterator
from typing import Any, Optional

from ._base import BaseClient, BaseService, _services_of
from ._bound import make_binding
from ._endpoint import (
    Spec,
    Unresolved,
    _find_marker,
    analyse,
    endpoints_of,
    join_path,
)
from ._markers import is_raw_type
from ._messages import AsyncResponse, Response
from ._pages import AsyncPaginated, Paginated
from ._readers import NO_ANNOTATION, WithResponse, data_type, result_kind
from ._streams import AsyncLines, AsyncStream, Lines, Stream
from ._types import allows_none, is_union, members, strip, type_name, without_none

_SERVICE_SETTINGS = (
    "headers",
    "timeout",
    "deadline",
    "retry",
    "request_rate_limit",
    "cache",
    "error_models",
)
_CLIENT_SETTINGS = (
    *_SERVICE_SETTINGS,
    "base_url",
    "cache_size",
    "errors",
    "resend_body_to",
    "max_response_size",
    "max_line_length",
    "error_body_chars",
)
_ASYNC_ORIGINS: dict[Any, Any] = {
    cabc.Iterable: cabc.AsyncIterable,
    cabc.Iterator: cabc.AsyncIterator,
    cabc.Generator: cabc.AsyncGenerator,
}


def assert_same_api(sync_class: type, async_class: type) -> None:
    """Check that a client has the same endpoints in its two forms.

    It compares the services, and the path, options, parameters and result of each
    endpoint. It also compares the settings of the classes, such as ``headers`` and
    ``retry``. It allows the differences that the asynchronous form needs, such as
    `AsyncStream` for `Stream`. In place of a generator endpoint, the asynchronous
    class can have a plain method with the same parameters.

    Other methods are not compared, and neither is how converters treat models.

    Args:
        sync_class: A subclass of `Client` or `Service`.
        async_class: The subclass of `AsyncClient` or `AsyncService` for the same
            API.

    Raises:
        AssertionError: They differ. The message lists every difference.
        TypeError: The classes are not a pair of clients or of services.
    """
    for cls, is_async in ((sync_class, False), (async_class, True)):
        if not (isinstance(cls, type) and issubclass(cls, BaseService)):
            raise TypeError(f"{cls!r} is not the class of a client or a service")
        if cls._is_async != is_async:
            raise TypeError(
                "assert_same_api() needs the synchronous class first, and then the "
                "asynchronous one"
            )
    if issubclass(sync_class, BaseClient) != issubclass(async_class, BaseClient):
        raise TypeError("a client cannot be compared with a service")
    found = list(_Comparison(sync_class, async_class).run())
    if found:
        names = f"{sync_class.__name__} and {async_class.__name__}"
        raise AssertionError("\n  ".join([f"{names} differ:", *found]))


class _Comparison:
    """Compares two classes, and the services below them."""

    def __init__(self, sync_class: Any, async_class: Any) -> None:
        self._classes = sync_class, async_class
        self._wire_names: list[Any] = [str, str]
        # A service alone may have placeholders of the service around it.
        self._whole = issubclass(sync_class, BaseClient)
        if self._whole:
            converters = sync_class.converter, async_class.converter
            self._wire_names = [converter.wire_name for converter in converters]

    def run(self) -> Iterator[str]:
        """Yield a line for each difference."""
        left, right = self._classes
        if self._whole:
            if type(left.converter) is not type(right.converter):
                yield _differ("converter", left.converter, right.converter)
            names = [wire_name("some_name") for wire_name in self._wire_names]
            if names[0] != names[1]:
                yield _differ("converter: the name of some_name", *names)
        yield from self._services("", left, right, left._path, right._path)

    def _services(
        self,
        where: str,
        left: Any,
        right: Any,
        left_path: str,
        right_path: str,
        bound: tuple[frozenset[str], frozenset[str]] = (frozenset(), frozenset()),
        above: tuple[Any, ...] = (),
    ) -> Iterator[str]:
        """Compare two classes with everything that is attached to them."""
        if left in above:
            return
        is_client = issubclass(left, BaseClient)
        for name in _CLIENT_SETTINGS if is_client else _SERVICE_SETTINGS:
            ours, theirs = getattr(left, name), getattr(right, name)
            if not _same(ours, theirs):
                yield _differ(where + name, ours, theirs)
        if is_client:
            # Each form may have objects of its own, so only their classes count.
            kinds = [
                [type(item).__name__ for item in cls.middleware]
                for cls in (left, right)
            ]
            if kinds[0] != kinds[1]:
                yield _differ(where + "middleware", *kinds)
        yield from self._bindings(where, left, right)
        bound = (
            bound[0].union(left._wirecall_binds),
            bound[1].union(right._wirecall_binds),
        )
        yield from self._endpoints(where, left, right, left_path, right_path, bound)
        ours, theirs = _services_of(left), _services_of(right)
        yield from _missing(where, "service", ours, theirs, left, right)
        for name in ours:
            if name in theirs:
                one, other = ours[name], theirs[name]
                yield from self._services(
                    f"{where}{name}.",
                    one,
                    other,
                    join_path(left_path, one._path),
                    join_path(right_path, other._path),
                    bound,
                    (*above, left),
                )

    def _bindings(self, where: str, left: Any, right: Any) -> Iterator[str]:
        """Compare the values that two services keep for their paths."""
        if left._wirecall_binds != right._wirecall_binds:
            names = ", ".join(left._wirecall_binds), ", ".join(right._wirecall_binds)
            yield _differ(f"{where}bound values", *names)
            return
        found = []
        for cls in (left, right):
            try:
                found.append(make_binding(cls, None))
            except Unresolved as error:
                raise TypeError(f"{cls.__name__}: {error}") from error
        for name in left._wirecall_binds:
            (one, marker), (other, other_marker) = found[0][name], found[1][name]
            if not _same(one.type, other.type):
                yield _differ(f"{where}{name}", one.type, other.type)
            if marker != other_marker:
                yield _differ(f"{where}{name}: marker", marker, other_marker)

    def _endpoints(
        self,
        where: str,
        left: Any,
        right: Any,
        left_path: str,
        right_path: str,
        bound: tuple[frozenset[str], frozenset[str]],
    ) -> Iterator[str]:
        """Compare the endpoints of two classes."""
        ours, theirs = endpoints_of(left), endpoints_of(right)
        specs = {
            name: self._analyse(0, declaration, left, left_path, bound[0])
            for name, declaration in ours.items()
        }
        replaced = {
            name
            for name, spec in specs.items()
            if spec.generator
            and name not in theirs
            and inspect.isfunction(getattr(right, name, None))
        }
        rest = {name: spec for name, spec in specs.items() if name not in replaced}
        yield from _missing(where, "endpoint", rest, theirs, left, right)
        for name, spec in specs.items():
            if name in replaced:
                found = _compare_method(spec, getattr(right, name))
            elif name in theirs:
                other = self._analyse(1, theirs[name], right, right_path, bound[1])
                found = _compare_endpoint(spec, other)
            else:
                continue
            for line in found:
                yield f"{where}{name}: {line}"

    def _analyse(
        self,
        form: int,
        declaration: Any,
        owner: Any,
        path: str,
        bound: frozenset[str],
    ) -> Spec:
        """Work out an endpoint as its client would."""
        wire_name = self._wire_names[form]
        try:
            return analyse(
                declaration, owner, path, wire_name, whole=self._whole, bound=bound
            )
        except Unresolved as error:
            raise TypeError(f"{owner.__name__}.{declaration.name}: {error}") from error


def _missing(
    where: str, what: str, ours: Any, theirs: Any, left: Any, right: Any
) -> Iterator[str]:
    """Name what only one of two classes has."""
    for name in ours:
        if name not in theirs:
            hint = ""
            if name in right._reserved:
                hint = ", where the library uses this name"
            yield f"{where}{name}: this {what} is missing in {right.__name__}{hint}"
    for name in theirs:
        if name not in ours:
            yield f"{where}{name}: this {what} is missing in {left.__name__}"


def _compare_endpoint(left: Spec, right: Spec) -> Iterator[str]:
    """Compare two endpoints, after applying the rules for the asynchronous form."""
    one, other = left.declaration, right.declaration
    for what, ours, theirs in [
        ("method", one.method, other.method),
        ("path", left.path, right.path),
        ("idempotent", one.idempotent, other.idempotent),
    ]:
        if ours != theirs:
            yield _differ(what, ours, theirs)
    expected, opens = _async_result(left)
    if not _same(expected, right.result):
        yield (
            f"result: {_show(left.result)} needs {_show(expected)}, "
            f"not {_show(right.result)}"
        )
    statuses = frozenset() if opens else left.none_on
    if statuses != right.none_on:
        yield _differ("none_on", sorted(statuses), sorted(right.none_on))
    ours_all: dict[str, Any] = {**one.options}
    theirs_all: dict[str, Any] = {**other.options}
    skipped = {"none_on", "idempotent", "stub"}
    for name in sorted((ours_all.keys() | theirs_all.keys()) - skipped):
        ours = ours_all.get(name, inspect.Parameter.empty)
        theirs = theirs_all.get(name, inspect.Parameter.empty)
        if not _same(ours, theirs):
            yield _differ(name, ours, theirs)
    yield from _compare_parameters(
        [(*item, _kind(left, item[0].name)) for item in left.parameters],
        [(*item, _kind(right, item[0].name)) for item in right.parameters],
    )


def _kind(spec: Spec, name: str) -> Any:
    """Return how a parameter can be passed."""
    return inspect.signature(spec.declaration.function).parameters[name].kind


def _compare_parameters(left: list[Any], right: list[Any]) -> Iterator[str]:
    """Compare parameters, given as tuples of information, marker and kind."""
    ours, theirs = [i.name for i, _, _ in left], [i.name for i, _, _ in right]
    if ours != theirs:
        yield _differ("parameters", ", ".join(ours), ", ".join(theirs))
        return
    for (one, marker, kind), (other, other_marker, other_kind) in zip(
        left, right, strict=True
    ):
        name = f"parameter {one.name!r}"
        if not _same_parameter(one.type, other.type):
            yield _differ(name, one.type, other.type)
        if not _same(one.default, other.default):
            yield _differ(f"{name}: default", one.default, other.default)
        if not _same(marker, other_marker):
            yield _differ(f"{name}: marker", marker, other_marker)
        if one.wire_name != other.wire_name:
            yield _differ(f"{name}: wire name", one.wire_name, other.wire_name)
        if kind is not other_kind:
            yield _differ(f"{name}: kind", kind.description, other_kind.description)


def _compare_method(spec: Spec, method: Any) -> Iterator[str]:
    """Compare a generator endpoint with the plain method that replaces it."""
    hints = _parameter_hints(method)
    own = list(inspect.signature(method).parameters.values())[1:]
    ours = [info.name for info, _ in spec.parameters]
    if ours != [parameter.name for parameter in own]:
        theirs = ", ".join(parameter.name for parameter in own)
        yield _differ("parameters", ", ".join(ours), theirs)
        return
    for (info, _), parameter in zip(spec.parameters, own, strict=True):
        name = f"parameter {info.name!r}"
        # A method has no use for a marker, but may have kept it.
        theirs, _ = _find_marker(hints.get(info.name, Any))
        if not _same_parameter(info.type, theirs):
            yield _differ(name, info.type, theirs)
        if not _same(info.default, parameter.default):
            yield _differ(f"{name}: default", info.default, parameter.default)
        kind = _kind(spec, info.name)
        if kind is not parameter.kind:
            yield _differ(f"{name}: kind", kind.description, parameter.kind.description)


def _parameter_hints(method: Any) -> dict[str, Any]:
    """Return the types of the parameters of a plain method.

    Its result is not compared, so that one may exist only for type checkers.

    Raises:
        TypeError: A parameter has a type that does not exist at run time.
    """
    function: Any = inspect.unwrap(method)
    if sys.version_info >= (3, 14):
        import annotationlib

        notes = annotationlib.get_annotations(
            function, format=annotationlib.Format.FORWARDREF
        )
    else:
        notes = dict(function.__annotations__)
    notes.pop("return", None)
    holder: Any = types.SimpleNamespace(
        __annotations__=notes,
        __globals__=function.__globals__,
        __type_params__=getattr(function, "__type_params__", ()),
    )
    try:
        return typing.get_type_hints(holder, include_extras=True)
    except NameError as error:
        raise TypeError(f"{function.__qualname__}: {error}") from error


def _async_result(spec: Spec) -> tuple[Any, bool]:
    """Return the result type that the asynchronous form needs.

    The second value tells whether ``async with`` opens it.
    """
    result = spec.result
    inner = data_type(result)
    kind = result_kind(inner)
    if kind is Response:
        if spec.declaration.options.get("stream"):
            return AsyncResponse, True
        expected: Any = AsyncResponse
        if allows_none(inner):
            expected = Optional[expected]
        if result_kind(result) is WithResponse:
            expected = WithResponse[expected]
            if allows_none(result):
                expected = Optional[expected]
        return expected, False
    if kind is Paginated:
        pages: Any = AsyncPaginated
        args = typing.get_args(strip(inner))
        return (pages[args[0]] if args else pages), False
    if kind is Lines:
        return AsyncLines, True
    if kind is io.BufferedReader:
        return AsyncStream[bytes], True
    if kind is io.TextIOWrapper:
        return AsyncStream[str], True
    if kind is Stream:
        generic: Any = AsyncStream
        return generic[typing.get_args(strip(without_none(inner)))[0]], True
    return result, False


def _same_parameter(left: Any, right: Any) -> bool:
    """Compare two types, and accept an async iterable in place of an iterable."""
    if _same(left, right):
        return True
    if not (is_raw_type(left) and is_raw_type(right)):
        return False
    origins = []
    for tp in (left, right):
        found = set()
        for part in map(strip, members(strip(without_none(tp)))):
            origin = typing.get_origin(part) or part
            # A generator has more arguments, but only the first is the item.
            items = typing.get_args(part)[:1]
            found.add((_ASYNC_ORIGINS.get(origin, origin), items))
        origins.append(found)
    return origins[0] == origins[1] and allows_none(left) == allows_none(right)


def _same(left: Any, right: Any, above: tuple[tuple[int, int], ...] = ()) -> bool:
    """Compare two values or types, also if their class does not define equality."""
    if left is right:
        return True
    if isinstance(left, bool) != isinstance(right, bool):
        return False
    if _equal(left, right):
        return True
    key = id(left), id(right)
    if key in above:
        # Being compared already; another part decides.
        return True
    same = functools.partial(_same, above=(*above, key))
    if is_union(left) and is_union(right):
        ours, theirs = typing.get_args(left), list(typing.get_args(right))
        for item in ours:
            match = next((t for t in theirs if same(item, t)), theirs)
            if match is theirs:
                return False
            theirs.remove(match)
        return not theirs
    if typing.get_origin(left) is not None:
        return typing.get_origin(left) is typing.get_origin(right) and _all_same(
            same, typing.get_args(left), typing.get_args(right)
        )
    if type(left) is not type(right):
        return False
    if isinstance(left, (list, tuple)):
        return _all_same(same, left, right)
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            same(left[k], right[k]) for k in left
        )
    if isinstance(left, (type, types.FunctionType, typing.TypeVar)):
        return False
    if not hasattr(left, "__dict__"):
        return False
    return same(vars(left), vars(right))


def _equal(left: Any, right: Any) -> bool:
    """Compare with ``==``, whatever a strange class makes of it."""
    try:
        return bool(left == right)
    except Exception:
        return False


def _all_same(same: Any, left: Any, right: Any) -> bool:
    """Compare two sequences item by item."""
    return len(left) == len(right) and all(map(same, left, right))


def _show(value: Any) -> str:
    """Write a type or a value for a message."""
    if value is NO_ANNOTATION or value is inspect.Parameter.empty:
        return "nothing"
    if isinstance(value, type) or typing.get_origin(value) is not None:
        return type_name(value)
    return repr(value)


def _differ(what: str, left: Any, right: Any) -> str:
    """Describe one difference, with the synchronous form first."""
    return f"{what}: {_show(left)} in the sync form, {_show(right)} in the async one"
