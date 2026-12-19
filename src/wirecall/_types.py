# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""Questions about type annotations."""

from __future__ import annotations

import collections.abc as cabc
import datetime
import decimal
import enum
import re
import sys
import types
import typing
import uuid
from collections.abc import Iterator
from typing import Annotated, Any, Literal, NewType, TypeVar, Union

from ._sentinels import Unset

NoneType = type(None)

SCALARS: tuple[type, ...] = (
    str,
    int,
    float,
    bool,
    decimal.Decimal,
    uuid.UUID,
    datetime.date,
    datetime.datetime,
    datetime.time,
    enum.Enum,
)

SEQUENCES: frozenset[Any] = frozenset(
    {
        list,
        tuple,
        set,
        frozenset,
        cabc.Sequence,
        cabc.Set,
        cabc.Collection,
        cabc.Iterable,
        cabc.MutableSequence,
    }
)

MAPPINGS: frozenset[Any] = frozenset({dict, cabc.Mapping, cabc.MutableMapping})

_ALIAS_TYPES: tuple[Any, ...] = (
    (typing.TypeAliasType,) if sys.version_info >= (3, 12) else ()
)


def is_union(tp: Any) -> bool:
    """Tell whether a type is a ``Union`` or ``X | Y``."""
    origin = typing.get_origin(tp)
    return origin is Union or origin is types.UnionType


def unalias(tp: Any) -> Any:
    """Resolve ``NewType`` and ``type X = ...`` to the type behind them."""
    while True:
        if isinstance(tp, NewType):
            tp = tp.__supertype__
        elif _ALIAS_TYPES and isinstance(tp, _ALIAS_TYPES):
            tp = tp.__value__
        else:
            return tp


def strip(tp: Any) -> Any:
    """Remove ``Annotated``, ``NewType`` and aliases from the outside of a type."""
    while True:
        tp = unalias(tp)
        if typing.get_origin(tp) is not Annotated:
            return tp
        tp = typing.get_args(tp)[0]


def metadata(tp: Any) -> tuple[Any, ...]:
    """Return the extra arguments of ``Annotated``, or nothing."""
    return tuple(getattr(tp, "__metadata__", ()))


def members(tp: Any) -> list[Any]:
    """Return the members of a union, flattened; or the type itself."""
    bare = strip(tp)
    if not is_union(bare):
        return [tp]
    result: list[Any] = []
    for arg in typing.get_args(bare):
        result.extend(members(arg))
    return result


def allows_none(tp: Any) -> bool:
    """Tell whether ``None`` is a value of the type."""
    return any(strip(m) in (None, NoneType) for m in members(tp))


def allows_unset(tp: Any) -> bool:
    """Tell whether ``UNSET`` is a value of the type."""
    return any(strip(m) is Unset for m in members(tp))


def without_none(tp: Any) -> Any:
    """Return an optional type without its ``None``."""
    if not allows_none(tp) or not is_union(strip(tp)):
        return tp
    rest = [m for m in members(tp) if strip(m) not in (None, NoneType)]
    return Union[tuple(rest)]


def is_simple(tp: Any) -> bool:
    """Tell whether a parameter of this type goes into the query by default."""
    tp = strip(tp)
    if tp in (None, NoneType, Unset):
        return True
    if is_union(tp):
        return all(is_simple(m) for m in typing.get_args(tp))
    origin = typing.get_origin(tp)
    if origin is Literal:
        return True
    if origin in SEQUENCES:
        args = [a for a in typing.get_args(tp) if a is not Ellipsis]
        return bool(args) and all(is_simple(a) and not is_list(a) for a in args)
    return isinstance(tp, type) and issubclass(tp, SCALARS)


def is_list(tp: Any) -> bool:
    """Tell whether the type is a list, tuple, set or similar."""
    tp = strip(tp)
    return tp in SEQUENCES or typing.get_origin(tp) in SEQUENCES


def substitute(tp: Any, values: dict[Any, Any]) -> Any:
    """Replace type variables in a type."""
    if isinstance(tp, TypeVar):
        return values.get(tp, tp)
    parameters = getattr(tp, "__parameters__", ())
    if not parameters or isinstance(tp, type):
        return tp
    return tp[tuple(values.get(p, p) for p in parameters)]


def has_typevars(tp: Any) -> bool:
    """Tell whether a type still has an open type variable."""
    if isinstance(tp, TypeVar):
        return True
    return bool(getattr(tp, "__parameters__", ())) and not isinstance(tp, type)


def original_bases(cls: type) -> tuple[Any, ...]:
    """Return the bases of a class with their type arguments."""
    return tuple(cls.__dict__.get("__orig_bases__", cls.__bases__))


def typevar_values(cls: Any, owner: type) -> dict[Any, Any]:
    """Return what a class puts in the type variables of one of its bases.

    Args:
        cls: The class or a generic alias such as ``Page[Pet]``.
        owner: The base class that declares the variables.
    """

    def search(current: Any, values: dict[Any, Any]) -> Iterator[dict[Any, Any]]:
        origin = typing.get_origin(current) or current
        args = typing.get_args(current)
        variables = getattr(origin, "__parameters__", ())
        filled = {
            variable: substitute(arg, values)
            for variable, arg in zip(variables, args, strict=False)
        }
        if origin is owner:
            yield filled
        if isinstance(origin, type):
            for base in original_bases(origin):
                yield from search(base, filled)

    return next(search(cls, {}), {})


def type_name(tp: Any) -> str:
    """Return a short name of a type for messages."""
    if tp is None or tp is NoneType:
        return "None"
    if isinstance(tp, type) and not typing.get_args(tp):
        return tp.__name__
    # Where a class of this library or of typing lives does not matter to readers.
    return re.sub(r"\b(typing|wirecall(\.\w+)*)\.(?=\w)", "", str(tp))
