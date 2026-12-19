# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The fields of the classes that the built-in converter understands."""

from __future__ import annotations

import dataclasses
import inspect
import sys
import typing
from dataclasses import dataclass
from typing import Annotated, Any, ClassVar, Optional

from ._types import allows_unset, metadata, strip, substitute, unalias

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
    """

    cls: type
    fields: tuple[Field, ...]
    by_attributes: bool = False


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
    values = dict(
        zip(getattr(cls, "__parameters__", ()), typing.get_args(tp), strict=False)
    )
    hints = {name: substitute(hint, values) for name, hint in _hints(cls).items()}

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
        return Model(typing.cast(type, cls), tuple(fields))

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
    """Return the JSON keys of a model that are typed as ``Literal``."""
    tags = {}
    for key, hint in model_keys(tp, wire_name)[1].items():
        bare = strip(hint)
        if typing.get_origin(bare) is typing.Literal:
            tags[key] = frozenset(typing.get_args(bare))
    return tags


def model_keys(tp: Any, wire_name: Any) -> tuple[frozenset[str], dict[str, Any]]:
    """Return the required JSON keys of a model, and the types of all its keys."""
    if is_pydantic(tp):
        types = {f.alias or n: f.annotation for n, f in tp.model_fields.items()}
        required = {f.alias or n for n, f in tp.model_fields.items() if f.is_required()}
        return frozenset(required), types
    if typing.is_typeddict(tp):
        hints = typing.get_type_hints(tp, include_extras=True)
        return frozenset(tp.__required_keys__), hints
    model = build_model(tp, wire_name)
    return (
        frozenset(f.key for f in model.fields if f.required),
        {f.key: f.type for f in model.fields},
    )
