# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""The fields of the classes that the built-in converter understands."""

from __future__ import annotations

import dataclasses
import enum
import inspect
import sys
import typing
from dataclasses import dataclass
from typing import Annotated, Any, ClassVar, Optional

from ._types import (
    allows_unset,
    members,
    metadata,
    original_bases,
    strip,
    substitute,
    typevar_values,
    unalias,
)

MISSING = dataclasses.MISSING


@dataclass(frozen=True)
class JsonName:
    """Names the JSON key of one model field.

    Use it as ``Annotated[str, JsonName("pictures")]``.

    Attributes:
        name: The key in the JSON object.
    """

    name: str


@dataclass(frozen=True)
class Discriminator:
    """Names the JSON key that tells the models of a union apart.

    Use it as ``Annotated[Union[Cat, Dog], Discriminator("petType")]``. Each
    model declares that key as a different ``Literal``.

    Attributes:
        key: The key in the JSON object.
    """

    key: str


@dataclass(frozen=True)
class Field:
    """One field of a model.

    Attributes:
        name: The Python name.
        key: The JSON key.
        type: The annotation.
        required: Whether it must be present when reading.
        none_is_default: Whether leaving it out means ``None``.
        unset: Whether its type includes ``Unset``.
        init: Whether it is an argument of the constructor.
    """

    name: str
    key: str
    type: Any
    required: bool
    none_is_default: bool
    unset: bool
    init: bool = True


@dataclass(frozen=True)
class Model:
    """How to take apart and build a class.

    Attributes:
        cls: The class.
        fields: Its fields, in order.
        by_attributes: Whether instances are filled without ``__init__``.
        missing: Required arguments that are not fields, such as an ``InitVar``. The
            class can be sent but not read.
    """

    cls: type
    fields: tuple[Field, ...]
    by_attributes: bool = False
    missing: tuple[str, ...] = ()


def json_name(tp: Any) -> Optional[str]:
    """Return the name given with `JsonName`, if there is one."""
    while True:
        tp = unalias(tp)
        for item in metadata(tp):
            if isinstance(item, JsonName):
                return item.name
        if typing.get_origin(tp) is not Annotated:
            return None
        tp = typing.get_args(tp)[0]


def _hints(cls: type) -> dict[str, Any]:
    """Return the annotations of a class, with their markers."""
    return typing.get_type_hints(cls, include_extras=True)


def _declarer(cls: type, name: str) -> type:
    """Return the class that annotates a name, as seen from a class."""
    owners = (c for c in cls.__mro__ if name in inspect.get_annotations(c))
    return next(owners, cls)


def is_classvar(tp: Any) -> bool:
    """Tell whether an annotation is a ``ClassVar``."""
    return tp is ClassVar or typing.get_origin(tp) is ClassVar


def is_pydantic(tp: Any) -> bool:
    """Tell whether a type is a pydantic model, without importing pydantic."""
    module = sys.modules.get("pydantic")
    return (
        module is not None and isinstance(tp, type) and issubclass(tp, module.BaseModel)
    )


def build_model(tp: Any, wire_name: Any) -> Model:
    """Describe a dataclass or a class with annotated attributes.

    Args:
        tp: The class, or an alias such as ``Page[Pet]``.
        wire_name: Turns a Python name into a JSON key.

    Raises:
        TypeError: The class cannot be converted without a hook.
    """
    cls = typing.get_origin(tp) or tp
    hints = {
        name: substitute(hint, typevar_values(tp, _declarer(cls, name)))
        for name, hint in _hints(cls).items()
    }

    def make(name: str, default: Any, required: bool, init: bool = True) -> Field:
        hint = hints[name]
        return Field(
            name=name,
            key=json_name(hint) or wire_name(name),
            type=hint,
            required=required,
            none_is_default=default is None,
            unset=allows_unset(hint),
            init=init,
        )

    if dataclasses.is_dataclass(cls):
        fields = []
        for item in dataclasses.fields(cls):
            factory = item.default_factory
            required = item.default is MISSING and factory is MISSING
            fields.append(make(item.name, item.default, required, item.init))
        given = {field.name for field in fields if field.init}
        missing = [
            name
            for name, parameter in inspect.signature(
                typing.cast(type, cls)
            ).parameters.items()
            if parameter.default is parameter.empty
            and parameter.kind not in (parameter.VAR_KEYWORD, parameter.VAR_POSITIONAL)
            and name not in given
        ]
        return Model(typing.cast(type, cls), tuple(fields), missing=tuple(missing))

    names = [n for n in hints if not n.startswith("_") and not is_classvar(hints[n])]
    if not names:
        raise TypeError(
            f"{cls.__name__} has no annotated fields, so it cannot be converted; "
            f"register a hook for it"
        )
    if cls.__init__ is object.__init__:
        fields = [make(n, getattr(cls, n, MISSING), not hasattr(cls, n)) for n in names]
        return Model(cls, tuple(fields), by_attributes=True)

    parameters = dict(inspect.signature(cls).parameters)
    fields = []
    for name in names:
        parameter = parameters.pop(name, None)
        if parameter is None or parameter.kind is parameter.POSITIONAL_ONLY:
            raise TypeError(
                f"{cls.__name__}.__init__ has no keyword argument for the field "
                f"{name!r}; register a hook for the class"
            )
        required = parameter.default is inspect.Parameter.empty
        fields.append(make(name, parameter.default, required))
    for name, parameter in parameters.items():
        optional = parameter.kind in (parameter.VAR_KEYWORD, parameter.VAR_POSITIONAL)
        if parameter.default is parameter.empty and not optional:
            raise TypeError(
                f"{cls.__name__}.__init__ needs {name!r}, which is not an annotated "
                f"field; register a hook for the class"
            )
    return Model(cls, tuple(fields))


def literal_tags(tp: Any, wire_name: Any) -> dict[str, frozenset[Any]]:
    """Return the JSON keys of a model that are typed as ``Literal``.

    A union of literals and another type, such as ``Union[Literal["cat"], str]``,
    counts with its literals.
    """
    return _tags(tp, wire_name, only=False)


def tag_of(value: Any) -> tuple[bool, Any]:
    """Return a value that differs for ``1`` and ``True``, which are equal.

    It stays the same for ``1`` and ``1.0``, which JSON does not tell apart.
    """
    return isinstance(value, bool), value


def closed_tags(tp: Any, wire_name: Any) -> frozenset[str]:
    """Return the keys of a model that accept nothing but their literals."""
    return frozenset(_tags(tp, wire_name, only=True))


def _tags(tp: Any, wire_name: Any, only: bool) -> dict[str, frozenset[Any]]:
    """Return the literals of each key, if it has ``only`` literals or any."""
    tags = {}
    for key, hint in model_keys(tp, wire_name)[1].items():
        if only and typing.get_origin(strip(bare_key_type(hint))) is not typing.Literal:
            continue
        values = [
            tag_of(value.value if isinstance(value, enum.Enum) else value)
            for member in members(bare_key_type(hint))
            if typing.get_origin(strip(member)) is typing.Literal
            for value in typing.get_args(strip(member))
        ]
        if values:
            tags[key] = frozenset(values)
    return tags


def _wraps_key(origin: Any) -> bool:
    """Tell whether it is ``Required``, ``NotRequired`` or ``ReadOnly``."""
    # ReadOnly is new in Python 3.13, and typing_extensions has its own before.
    name = getattr(origin, "_name", None)
    return origin in (typing.Required, typing.NotRequired) or name == "ReadOnly"


def bare_key_type(tp: Any) -> Any:
    """Remove ``Required``, ``NotRequired`` and ``ReadOnly`` from a key type."""
    while _wraps_key(typing.get_origin(tp)):
        tp = typing.get_args(tp)[0]
    return tp


def _is_required(tp: type, key: str, hint: Any) -> bool:
    """Tell whether a ``TypedDict`` needs a key.

    Python cannot work it out when the annotations are postponed, so the resolved
    annotation decides, and ``total`` only if that says nothing.
    """
    while _wraps_key(origin := typing.get_origin(hint)) or origin is Annotated:
        if origin in (typing.Required, typing.NotRequired):
            return origin is typing.Required
        hint = typing.get_args(hint)[0]
    return key in getattr(tp, "__required_keys__", ())


def pydantic_keys(name: str, field: Any) -> list[str]:
    """Return the JSON keys from which pydantic reads a field, the main one first."""
    alias = field.validation_alias or field.alias or name
    choices = getattr(alias, "choices", [alias])
    return [choice for choice in choices if isinstance(choice, str)] or [name]


def _variables(tp: Any) -> set[Any]:
    """Return the type variables in a type."""
    return {tp} if isinstance(tp, typing.TypeVar) else {*_parameters(tp)}


def _parameters(tp: Any) -> tuple[Any, ...]:
    """Return the open parameters of a class or an alias."""
    return tuple(getattr(tp, "__parameters__", ()))


def _typeddict_hints(tp: Any) -> dict[str, Any]:
    """Return the types of the keys of a ``TypedDict``, without type variables.

    It has the keys of its bases too, but each base has type variables of its own.

    Python does not tell whether a key is inherited or declared again with the same
    type variable. It is inherited, because a class cannot change the type of a key.
    Type checkers accept a change only if the type was ``Any`` or ``object``.

    Raises:
        TypeError: It could be such a change.
    """
    cls = typing.get_origin(tp) or tp
    values = typevar_values(tp, cls)
    variables = set(_parameters(cls))
    raw = typing.get_type_hints(cls, include_extras=True)
    hints = {key: substitute(hint, values) for key, hint in raw.items()}
    for base in original_bases(cls):
        origin = typing.get_origin(base) or base
        if typing.is_typeddict(origin):
            theirs = typing.get_type_hints(origin, include_extras=True)
            filled = typevar_values(base, origin)
            for key, hint in _typeddict_hints(substitute(base, values)).items():
                if raw[key] != theirs[key]:
                    continue  # declared again
                if hints[key] != hint and any(
                    filled.get(variable) in (Any, object)
                    for variable in variables & _variables(raw[key])
                ):
                    raise TypeError(
                        f"{cls.__name__}.{key} may come from {origin.__name__} or be "
                        f"declared again; give {cls.__name__} a type variable with "
                        f"another name"
                    )
                hints[key] = hint
    return hints


def model_keys(tp: Any, wire_name: Any) -> tuple[frozenset[str], dict[str, Any]]:
    """Return the required JSON keys of a model, and the types of all its keys."""
    if is_pydantic(tp):
        keys = {pydantic_keys(n, f)[0]: f for n, f in tp.model_fields.items()}
        required = {key for key, f in keys.items() if f.is_required()}
        return frozenset(required), {key: f.annotation for key, f in keys.items()}
    base = typing.get_origin(tp) or tp
    if typing.is_typeddict(base):
        hints = _typeddict_hints(tp)
        required = {k for k, hint in hints.items() if _is_required(base, k, hint)}
        return frozenset(required), hints
    model = build_model(tp, wire_name)
    return (
        frozenset(f.key for f in model.fields if f.required),
        {f.key: f.type for f in model.fields},
    )
