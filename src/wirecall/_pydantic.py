# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""What both converters need to work with pydantic models.

It never imports pydantic by itself at import time, because it is an extra.
"""

from __future__ import annotations

import dataclasses
import decimal
import json
import sys
import typing
from collections.abc import Iterable, Iterator, Mapping
from typing import Annotated, Any

from ._converter import ExactFloat, StructureError
from ._fields import bare_key_type, is_pydantic, pydantic_keys
from ._sentinels import UNSET
from ._types import MAPPINGS, SEQUENCES, is_union, members, unalias


def validate_json(validate: Any, data: Any, tp: Any) -> Any:
    """Read JSON data with pydantic's rules for JSON.

    They matter for strict models, where a date may be a string in JSON but not
    in Python data.

    Args:
        validate: A function of pydantic that takes JSON text.
        data: The decoded JSON data.
        tp: The type that is read, to find its ``Decimal`` fields.

    Raises:
        StructureError: The data does not fit.
    """
    pydantic = sys.modules["pydantic"]
    try:
        return validate(_to_json(data, [tp]))
    except pydantic.ValidationError as error:
        first = error.errors(include_url=False)[0]
        path = "".join(
            f"[{step}]" if isinstance(step, int) else f".{step}"
            for step in first["loc"]
        )
        raise StructureError(first["msg"], path) from error


def _to_json(data: Any, types: Iterable[Any]) -> str:
    """Encode decoded JSON again, without losing digits of a ``Decimal``.

    Pydantic reads a JSON number through a float, but a string exactly. So a
    number that a float cannot hold is written as a string where the type allows
    a ``Decimal`` and nothing that would take the string or the float instead.
    """
    parts: list[str] = []
    _write(data, types, parts)
    return "".join(parts)


def _write(data: Any, types: Iterable[Any], parts: list[str]) -> None:
    """Add the JSON of a value to the parts.

    Every level writes into the same list: joining the text of each level would
    copy a deep value once for every level above it.
    """
    if isinstance(data, ExactFloat):
        exact = decimal.Decimal(data.text)
        if exact == decimal.Decimal(repr(float(data))):
            parts.append(data.text)
            return
        wanted = list(_flat(types))
        others = (str, float, Any, object)
        if decimal.Decimal in wanted and not any(tp in others for tp in wanted):
            parts.append(json.dumps(data.text))
        else:
            parts.append(data.text)
    elif isinstance(data, list):
        flat = list(_flat(types))
        parts.append("[")
        for index, item in enumerate(data):
            if index:
                parts.append(",")
            _write(item, _item_types(flat, index, len(data)), parts)
        parts.append("]")
    elif isinstance(data, dict):
        flat = list(_flat(types))
        parts.append("{")
        for index, (key, value) in enumerate(data.items()):
            if index:
                parts.append(",")
            parts.append(f"{json.dumps(key)}:")
            _write(value, _value_types(flat, key), parts)
        parts.append("}")
    else:
        parts.append(json.dumps(data))


@dataclasses.dataclass(frozen=True)
class _Path:
    """The rest of the way to a value that pydantic reads through an ``AliasPath``."""

    steps: tuple[Any, ...]
    tp: Any

    def after(self, *steps: Any) -> list[Any]:
        """Return what is behind a step that may be written in several ways."""
        if self.steps[0] not in steps:
            return []
        return [_Path(self.steps[1:], self.tp)] if self.steps[1:] else [self.tp]


def _paths(field: Any) -> Iterator[_Path]:
    """Yield the paths of a field that lead into nested data."""
    alias = field.validation_alias
    for choice in getattr(alias, "choices", [alias]):
        if steps := getattr(choice, "path", None):
            yield _Path(tuple(steps), field.annotation)


def _flat(types: Iterable[Any]) -> Iterator[Any]:
    """Yield the plain types behind aliases, unions, markers and root models."""
    for tp in types:
        tp = unalias(tp)
        if typing.get_origin(tp) is Annotated:
            yield from _flat([typing.get_args(tp)[0]])
        elif is_union(tp):
            yield from _flat(members(tp))
        elif is_pydantic(tp) and tp.__pydantic_root_model__:
            yield from _flat([tp.model_fields["root"].annotation])
        else:
            yield tp


def _item_types(types: list[Any], index: int, size: int) -> list[Any]:
    """Return what the item of an array can be."""
    found: list[Any] = []
    for tp in types:
        if isinstance(tp, _Path):
            found += tp.after(index, index - size)
            continue
        args = typing.get_args(tp)
        if typing.get_origin(tp) not in SEQUENCES or not args:
            continue
        if typing.get_origin(tp) is tuple and args[-1] is not Ellipsis:
            if len(args) == size:
                found.append(args[index])
        else:
            found.append(args[0])
    return found


def _value_types(types: list[Any], key: str) -> list[Any]:
    """Return what the value of a key of an object can be."""
    found: list[Any] = []
    for tp in types:
        origin, args = typing.get_origin(tp) or tp, typing.get_args(tp)
        if isinstance(tp, _Path):
            found += tp.after(key)
        elif origin in MAPPINGS:
            found += args[1:]
        elif is_pydantic(tp):
            for name, item in tp.model_fields.items():
                if key == name or key in pydantic_keys(name, item):
                    found.append(item.annotation)
                for path in _paths(item):
                    found += path.after(key)
        elif hasattr(origin, "__required_keys__") or dataclasses.is_dataclass(origin):
            # typing.is_typeddict() does not know those of typing_extensions.
            hint = typing.get_type_hints(origin, include_extras=True).get(key)
            if hint is not None:
                found.append(bare_key_type(hint))
    return found


def exclusions(obj: Any, omit_none: bool) -> Any:
    """Return pydantic's ``exclude`` for the fields that must not be sent.

    Args:
        obj: A model, or anything that has models inside.
        omit_none: Whether to exclude fields that are ``None`` by default.
    """
    if is_pydantic(type(obj)):
        if type(obj).__pydantic_root_model__:
            return exclusions(obj.root, omit_none)
        defaults = {name: f.default for name, f in type(obj).model_fields.items()}
        items = [(name, getattr(obj, name)) for name in defaults]
        items += (obj.model_extra or {}).items()
    elif dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        defaults = {}
        items = [(f.name, getattr(obj, f.name)) for f in dataclasses.fields(obj)]
    elif isinstance(obj, (list, tuple)):
        defaults, items = {}, list(enumerate(obj))
    elif isinstance(obj, Mapping):
        defaults, items = {}, list(obj.items())
    else:
        return {}
    exclude: dict[Any, Any] = {}
    for name, value in items:
        none = omit_none and value is None and defaults.get(name, ...) is None
        if value is UNSET or none:
            exclude[name] = True
        elif inner := exclusions(value, omit_none):
            exclude[name] = inner
    return exclude
