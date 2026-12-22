# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Values that a service keeps for the placeholders of its own path."""

from __future__ import annotations

import inspect
import sys
import types
import typing
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple, Optional

from ._endpoint import Unresolved, _find_marker, placeholders
from ._markers import ParamInfo, PathParam, RequestBuilder
from ._types import substitute, typevar_values

if TYPE_CHECKING:
    from ._base import BaseService
    from ._converter import ConverterProtocol


class Bindable(NamedTuple):
    """The type and the marker of a value that a service class binds."""

    info: ParamInfo
    marker: PathParam


@dataclass(frozen=True)
class Place:
    """Where an attached service is, and the values bound on the way to it.

    Attributes:
        trail: How to reach the service, for messages.
        bindable: The placeholders that it or a service around it binds.
        calls: For each of them, the call that binds it.
        values: The values of the placeholders of its own path, as given.
        texts: The encoded values of all placeholders bound so far.
    """

    trail: str = "api"
    bindable: frozenset[str] = frozenset()
    calls: Mapping[str, str] = field(default_factory=dict)
    values: Mapping[str, Any] = field(default_factory=dict)
    texts: Mapping[str, str] = field(default_factory=dict)

    def below(self, name: str, binds: tuple[str, ...]) -> Place:
        """Return the place of a service attached to this one."""
        trail = f"{self.trail}.{name}"
        if binds:
            trail += f"({', '.join(binds)})"
        return Place(
            trail,
            self.bindable.union(binds),
            {**self.calls, **dict.fromkeys(binds, trail)},
            {},
            self.texts,
        )


def _annotations(cls: type) -> Mapping[str, Any]:
    """Return the annotations of a class itself, with unknown names left open."""
    if sys.version_info >= (3, 14):
        import annotationlib

        return annotationlib.get_annotations(
            cls, format=annotationlib.Format.FORWARDREF
        )
    found: Mapping[str, Any] = vars(cls).get("__annotations__", {})
    return found


def _definer(cls: type, name: str) -> Any:
    """Return the class that annotates a name, leaving out those of the library."""
    for base in cls.__mro__:
        if base.__module__.partition(".")[0] == __name__.partition(".")[0]:
            continue
        if name in _annotations(base):
            return base
    return None


def find_bound(cls: type[BaseService]) -> tuple[str, ...]:
    """Return the placeholders of its own path that a service class annotates.

    Raises:
        TypeError: The name of one cannot be used.
    """
    found = []
    for name in placeholders(cls._path):
        # Annotating `client` is how a service names the type of its client.
        if name == "client" or _definer(cls, name) is None:
            continue
        where = f"{cls.__name__}.{name}"
        if name.startswith("_"):
            raise TypeError(f"{where}: the name of a bound value cannot start with '_'")
        if name in cls._reserved:
            raise TypeError(
                f"{where}: the name {name!r} is used by the library; choose another "
                f"one for the placeholder"
            )
        if any(name in vars(base) for base in cls.__mro__):
            raise TypeError(
                f"{where}: this annotation binds the placeholder {{{name}}} of the "
                f"path, so the class cannot give {name!r} a value, a method or a "
                f"service"
            )
        found.append(name)
    return tuple(found)


def make_binding(
    cls: type[BaseService], converter: Optional[ConverterProtocol]
) -> dict[str, Bindable]:
    """Work out the types of the values that a service class binds.

    Without a converter, it does not check that they can go into a path.

    Raises:
        TypeError: A type cannot go into a path.
        Unresolved: An annotation names something that does not exist yet.
    """
    binding: dict[str, Bindable] = {}
    for name in cls._wirecall_binds:
        try:
            tp, markers = _find_marker(_hint(cls, name))
            if len(markers) > 1:
                raise TypeError(f"{name!r} has several markers")
            marker = markers[0] if markers else PathParam()
            if not isinstance(marker, PathParam):
                raise TypeError(
                    f"{name!r} is a placeholder of the path, so it cannot have the "
                    f"marker {type(marker).__name__}"
                )
            if marker.name not in (None, name):
                raise TypeError(
                    f"PathParam({marker.name!r}) cannot rename the bound value "
                    f"{name!r}; use the name of the placeholder"
                )
            info = ParamInfo(name, tp, inspect.Parameter.empty, name)
            if converter is not None:
                marker.check(info, converter)
        except TypeError as error:
            raise TypeError(f"{cls.__name__}: {error}") from error
        except NameError as error:
            raise Unresolved(str(error)) from error
        binding[name] = Bindable(info, marker)
    return binding


def _hint(cls: type[BaseService], name: str) -> Any:
    """Return the type that a class gives to a bound value.

    Only this annotation is evaluated: others, such as that of ``client``, may name
    something that exists only for type checkers.
    """
    base = _definer(cls, name)
    holder: Any = types.SimpleNamespace(
        __annotations__={name: _annotations(base)[name]},
        __type_params__=getattr(base, "__type_params__", ()),
    )
    # Code that was run with `exec` may have no module.
    module = getattr(sys.modules.get(base.__module__), "__dict__", {})
    # As `typing` does for a class, look in the module first: an endpoint may have
    # the name of the type.
    hints = typing.get_type_hints(
        holder, globalns=dict(vars(base)), localns=module, include_extras=True
    )
    return substitute(hints[name], typevar_values(cls, base))


def bind(
    service: BaseService,
    binding: dict[str, Bindable],
    converter: ConverterProtocol,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, str]]:
    """Return the values given to a service, and their encoded texts.

    Raises:
        TypeError: The values do not fit the placeholders.
        ValueError: A value cannot be part of a path.
    """
    name = type(service).__name__
    kind = inspect.Parameter.POSITIONAL_OR_KEYWORD
    signature = inspect.Signature([inspect.Parameter(n, kind) for n in binding])
    try:
        values = dict(signature.bind(*args, **kwargs).arguments)
    except TypeError as error:
        wanted = ", ".join(binding)
        raise TypeError(f"{name}({wanted}): {error}") from None
    builder = RequestBuilder(converter)
    for key, (info, marker) in binding.items():
        builder.param = info
        try:
            marker.apply(builder, values[key])
        except TypeError as error:
            raise TypeError(f"{name}(): {error}") from error
        except ValueError as error:
            raise ValueError(f"{name}(): {error}") from error
    return values, builder.path_values


def check_bound(place: Place, name: str, needed: list[str]) -> None:
    """Raise if an endpoint needs values that nobody has bound.

    Args:
        place: The place of the service of the endpoint.
        name: The name of the endpoint.
        needed: The bound placeholders of its path.
    """
    missing = [key for key in needed if key not in place.texts]
    if missing:
        raise TypeError(
            f"{name}() needs a value for {' and '.join(missing)}; "
            f"call {place.calls[missing[-1]]} first"
        )
