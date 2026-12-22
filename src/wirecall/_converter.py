# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Conversion between models and JSON data."""

from __future__ import annotations

import base64
import binascii
import collections.abc as cabc
import datetime
import decimal
import enum
import json
import math
import re
import threading
import typing
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Optional, Protocol, TypeVar, Union

from ._fields import (
    Discriminator,
    Model,
    bare_key_type,
    build_model,
    closed_tags,
    is_pydantic,
    literal_tags,
    model_keys,
    tag_of,
)
from ._jsonobject import JsonObject
from ._sentinels import UNSET, Unset
from ._types import (
    MAPPINGS,
    SEQUENCES,
    NoneType,
    is_list,
    is_simple,
    is_union,
    members,
    metadata,
    original_bases,
    strip,
    type_name,
    unalias,
)

C = TypeVar("C")


class ConverterProtocol(Protocol):
    """What the library needs from a converter.

    `BaseConverter` implements everything except `unstructure` and `structure`.
    """

    def unstructure(self, obj: Any, *, partial: bool = False) -> Any:
        """Turn a model into data that can be written as JSON.

        Args:
            obj: The value to send.
            partial: Whether only the fields that were set should be sent, as
                in a PATCH.
        """
        ...

    def structure(self, data: Any, tp: Any) -> Any:
        """Turn decoded JSON into an instance of a type.

        Raises:
            ValueError: The data does not fit.
        """
        ...

    def to_param(self, obj: Any) -> Union[str, list[str], None]:
        """Turn a value into text for a path, query, header or form.

        Returns:
            The text, a list of texts, or ``None`` to leave it out.

        Raises:
            TypeError: The value has no text form.
        """
        ...

    def wire_name(self, name: str) -> str:
        """Return the name that the API uses for a Python name."""
        ...

    def dump_json(self, data: Any) -> bytes:
        """Encode data as JSON."""
        ...

    def load_json(self, raw: bytes, tp: Any) -> Any:
        """Decode JSON that will be read as a type.

        Raises:
            ValueError: It is not JSON.
        """
        ...


@dataclass(frozen=True)
class _Done:
    """The result of reading a union, or its error.

    Attributes:
        data: The data, kept so that its identity stays valid.
        tp: The union, for the same reason.
        value: The result.
        error: The reason and the place, if it failed.
    """

    data: Any
    tp: Any
    value: Any
    error: Optional[tuple[str, str]] = None


class _Attempts:
    """What one call of ``structure`` remembers about unions inside unions."""

    def __init__(self) -> None:
        self.depth = 0
        #: What the current attempts have read. It may be part of the result.
        self.trail: list[tuple[tuple[int, int, bool], _Done]] = []
        #: What failed attempts have read. Nobody has it, so it can be used once.
        self.failed: dict[tuple[int, int, bool], _Done] = {}


_LOCAL = threading.local()


class StructureError(ValueError):
    """Data that does not fit a type, with the place where it was found.

    Args:
        reason: What is wrong.
        path: The way to the value, from the outside, such as ``.tags[2]``.
    """

    def __init__(self, reason: str, path: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.path = path

    def inside(self, step: str) -> StructureError:
        """Return the same error, seen from one level further out."""
        return StructureError(self.reason, step + self.path)

    def __str__(self) -> str:
        return f"{self.path}: {self.reason}" if self.path else self.reason


class ExactFloat(float):
    """A float that remembers how it was written, to read a ``Decimal`` from."""

    text: str

    def __new__(cls, text: str) -> ExactFloat:
        value = super().__new__(cls, text)
        value.text = text
        return value


def _plain(data: Any) -> Any:
    """Replace `ExactFloat` by plain floats inside untyped data."""
    if isinstance(data, ExactFloat):
        return float(data)
    if isinstance(data, list):
        return [_plain(item) for item in data]
    if isinstance(data, dict):
        return {key: _plain(value) for key, value in data.items()}
    return data


def camel_case(name: str) -> str:
    """Turn ``photo_urls`` into ``photoUrls``, for `Converter`.

    Underscores at the start stay, so ``_id`` does not change.
    """
    return re.sub(r"(?<=[^_])_+([^_]?)", lambda match: match[1].upper(), name)


class BaseConverter:
    """The parts of a converter that do not depend on the kind of models.

    Subclass it and implement `unstructure` and `structure`.

    Args:
        field_name: Turns a Python name into the name that the API uses, such
            as `camel_case`. By default names are kept.
    """

    def __init__(self, field_name: Optional[Callable[[str], str]] = None) -> None:
        self.field_name = field_name
        self._decimals: dict[Any, bool] = {}

    def unstructure(self, obj: Any, *, partial: bool = False) -> Any:
        """Turn a model into data that can be written as JSON."""
        raise NotImplementedError

    def structure(self, data: Any, tp: Any) -> Any:
        """Turn decoded JSON into an instance of a type."""
        raise NotImplementedError

    def wire_name(self, name: str) -> str:
        """Return the name that the API uses for a Python name."""
        return self.field_name(name) if self.field_name else name

    def to_param(self, obj: Any) -> Union[str, list[str], None]:
        """Turn a value into text for a path, query, header or form.

        Raises:
            TypeError: The value is a model or another type without a text form.
        """
        if obj is None or obj is UNSET:
            return None
        if isinstance(obj, enum.Enum):
            return self.to_param(obj.value)
        if isinstance(obj, bool):
            return "true" if obj else "false"
        if isinstance(obj, str):
            return str(obj)
        if isinstance(obj, (int, float, decimal.Decimal, uuid.UUID)):
            return str(obj)
        if isinstance(obj, (datetime.date, datetime.time)):
            return obj.isoformat()
        if isinstance(obj, (list, tuple, cabc.Set)):
            return [self._one_param(item) for item in obj]
        raise TypeError(
            f"cannot send {type(obj).__name__} as a parameter; "
            f"use Body[...] or register a hook"
        )

    def _one_param(self, item: Any) -> str:
        """Turn one item of a list into text."""
        text = self.to_param(item)
        if not isinstance(text, str):
            raise TypeError("a list parameter cannot contain None or another list")
        return text

    def dump_json(self, data: Any) -> bytes:
        """Encode data as compact JSON.

        Raises:
            ValueError: The data contains NaN or an infinity.
        """
        return json.dumps(
            data, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")

    def load_json(self, raw: bytes, tp: Any) -> Any:
        """Decode JSON, keeping the digits of numbers read as ``Decimal``."""
        try:
            wanted = self._decimals.get(tp)
        except TypeError:  # Annotated with something that has no hash
            wanted = _mentions_decimal(tp, set())
        if wanted is None:
            wanted = self._decimals[tp] = _mentions_decimal(tp, set())
        if wanted:
            return json.loads(raw, parse_float=ExactFloat)
        return json.loads(raw)


def _mentions_decimal(tp: Any, seen: set[int]) -> bool:
    """Tell whether a type has a ``Decimal`` somewhere inside."""
    tp = strip(tp)
    if tp is decimal.Decimal:
        return True
    if id(tp) in seen:
        return False
    seen.add(id(tp))
    inner = list(typing.get_args(tp))
    origin = typing.get_origin(tp) or tp
    if isinstance(origin, type) and origin.__module__ != "builtins":
        try:
            hints = typing.get_type_hints(origin)
        except (NameError, TypeError):
            hints = {}
        inner.extend(hints.values())
        # The bases may fill in type variables, such as Page[Price].
        inner.extend(original_bases(origin))
    if is_pydantic(tp):
        inner.extend(field.annotation for field in tp.model_fields.values())
    return any(_mentions_decimal(item, seen) for item in inner)


def _is_hook_for(tp: Any, hooks: Mapping[Any, Any]) -> Any:
    """Return the hook of a type or of its nearest base class."""
    if isinstance(tp, type):
        for base in tp.__mro__:
            if base in hooks:
                return hooks[base]
        return None
    try:
        return hooks.get(tp)
    except TypeError:
        return None


_STRING_FORMS: tuple[type, ...] = (
    datetime.date,
    datetime.time,
    uuid.UUID,
    decimal.Decimal,
    bytes,
)


class Converter(BaseConverter):
    """The default converter.

    It supports dataclasses, classes with annotated attributes, ``TypedDict``,
    pydantic v2 models, enums, literals, dates and times, ``Decimal``, ``UUID``,
    bytes as base64, the standard containers, unions and `JsonObject`.

    Args:
        field_name: Turns a Python name into the name that the API uses, such
            as `camel_case`.
        omit_none: Whether to leave out model fields that are ``None`` when
            that is also their default.
        unknown: ``"ignore"`` or ``"error"``: what to do with JSON keys that a
            model does not declare.
        coerce: Whether to read numbers and booleans that are sent as strings.
        decimal_as_number: Whether to send a ``Decimal`` as a JSON number, which
            can lose digits, instead of a string.
        unions: What to do with a union of models that have nothing to tell them
            apart. ``"strict"`` rejects it when the client class is created.
            ``"best"`` tries them all, and takes the one that declares most of the
            keys in the data.
    """

    def __init__(
        self,
        field_name: Optional[Callable[[str], str]] = None,
        *,
        omit_none: bool = True,
        unknown: Literal["ignore", "error"] = "ignore",
        coerce: bool = False,
        decimal_as_number: bool = False,
        unions: Literal["strict", "best"] = "strict",
    ) -> None:
        super().__init__(field_name)
        if unions not in ("strict", "best"):
            raise ValueError("unions must be 'strict' or 'best'")
        if unknown not in ("ignore", "error"):
            raise ValueError("unknown must be 'ignore' or 'error'")
        self.omit_none = omit_none
        self.unknown = unknown
        self.coerce = coerce
        self.decimal_as_number = decimal_as_number
        self.unions = unions
        self._structure_hooks: dict[Any, Callable[[Any, Any], Any]] = {}
        self._unstructure_hooks: dict[Any, Callable[[Any], Any]] = {}
        self._resolvers: dict[Any, Callable[[Any], Any]] = {}
        self._models: dict[Any, Model] = {}
        self._keys: dict[Any, tuple[frozenset[str], dict[str, Any]]] = {}
        self._tags: dict[Any, dict[str, frozenset[Any]]] = {}
        self._closed_tags: dict[Any, frozenset[str]] = {}
        # The types that passed a check, for sending (False) and reading (True).
        self._checked: dict[bool, set[Any]] = {False: set(), True: set()}

    # -- hooks ----------------------------------------------------------------

    def _forget_checks(self) -> None:
        """Check every type again, because a new hook changes what passes."""
        for passed in self._checked.values():
            passed.clear()

    def register_structure_hook(
        self, tp: type[C], hook: Callable[[Any, Any], C]
    ) -> None:
        """Set how a class is read.

        Args:
            tp: The class. Subclasses without their own hook use it too.
            hook: Called with the JSON data and the wanted type.
        """
        self._structure_hooks[tp] = hook
        self._forget_checks()

    def register_unstructure_hook(self, tp: type[C], hook: Callable[[C], Any]) -> None:
        """Set how the instances of a class are sent.

        Args:
            tp: The class. Subclasses without their own hook use it too.
            hook: Returns JSON data, or anything that can be converted to it.
        """
        self._unstructure_hooks[tp] = hook
        self._forget_checks()

    def register_subclass_resolver(
        self, tp: type[C], resolver: Callable[[Any], type[C]]
    ) -> None:
        """Set how the class to build is chosen when a base class is declared.

        Args:
            tp: The base class.
            resolver: Returns the class for the JSON data.
        """
        self._resolvers[tp] = resolver
        self._forget_checks()

    # -- sending --------------------------------------------------------------

    def to_param(self, obj: Any) -> Union[str, list[str], None]:
        """Turn a value into text, applying the hooks first."""
        hook = _is_hook_for(type(obj), self._unstructure_hooks)
        if hook is not None:
            result = hook(obj)
            if type(result) is type(obj):
                return super().to_param(result)
            if isinstance(result, (dict, list, tuple)):
                raise TypeError(
                    f"the hook for {type(obj).__name__} does not give a single value, "
                    f"so it cannot be a parameter"
                )
            return self.to_param(result)
        return super().to_param(obj)

    def unstructure(self, obj: Any, *, partial: bool = False) -> Any:
        """Turn any supported value into JSON data, by its runtime type.

        Raises:
            TypeError: The value has a class that cannot be converted.
        """
        hook = _is_hook_for(type(obj), self._unstructure_hooks)
        if hook is not None:
            result = hook(obj)
            if type(result) is type(obj):
                return result
            return self.unstructure(result, partial=partial)
        if obj is None or obj is UNSET:
            return None
        if isinstance(obj, enum.Enum):
            return self.unstructure(obj.value, partial=partial)
        if isinstance(obj, (bool, int, float, str)):
            return obj
        if isinstance(obj, decimal.Decimal):
            return float(obj) if self.decimal_as_number else str(obj)
        if isinstance(obj, uuid.UUID):
            return str(obj)
        if isinstance(obj, (datetime.date, datetime.time)):
            return obj.isoformat()
        if isinstance(obj, (bytes, bytearray)):
            return base64.b64encode(obj).decode("ascii")
        if is_pydantic(type(obj)):
            return self._dump_pydantic(obj, partial)
        if isinstance(obj, JsonObject):
            return self.unstructure(dict(obj), partial=partial)
        if isinstance(obj, Mapping):
            data = {}
            for key, value in obj.items():
                if value is UNSET:
                    continue
                name = self._key(key)
                if name in data:
                    raise TypeError(f"two keys of a dict are sent as {name!r}")
                data[name] = self.unstructure(value, partial=partial)
            return data
        if isinstance(obj, (list, tuple, cabc.Set)):
            if hasattr(obj, "_fields"):
                raise TypeError(
                    f"{type(obj).__name__} is a NamedTuple; register a hook for it"
                )
            return [self.unstructure(item, partial=partial) for item in obj]
        return self._dump_model(obj, partial)

    def _key(self, key: Any) -> str:
        """Turn a mapping key into the text that JSON requires."""
        text = self.to_param(key)
        if not isinstance(text, str):
            raise TypeError(f"cannot use {key!r} as a JSON key")
        return text

    def _dump_model(self, obj: Any, partial: bool) -> dict[str, Any]:
        """Turn an object into a JSON object, field by field."""
        data = {}
        for field in self._model(type(obj)).fields:
            try:
                value = getattr(obj, field.name)
            except AttributeError:
                raise TypeError(
                    f"{type(obj).__name__} object has no value for {field.name!r}"
                ) from None
            if value is UNSET:
                continue
            if value is None and self._omits_none(field.unset, field.none_is_default):
                continue
            data[field.key] = self.unstructure(value, partial=partial)
        return data

    def _omits_none(self, unset: bool, none_is_default: bool) -> bool:
        """Tell whether a ``None`` is left out instead of sent as null."""
        return self.omit_none and none_is_default and not unset

    def _dump_pydantic(self, obj: Any, partial: bool) -> Any:
        """Let a pydantic model dump itself, with this converter's rule for None."""
        from ._pydantic import exclusions

        options: dict[str, Any] = {"mode": "json", "by_alias": True}
        if partial:
            options["exclude_unset"] = True
        exclude = exclusions(obj, self.omit_none and not partial)
        return obj.model_dump(exclude=exclude or None, **options)

    # -- receiving ------------------------------------------------------------

    def structure(self, data: Any, tp: Any) -> Any:
        """Build an instance of a type from JSON data, strictly.

        Raises:
            StructureError: The data does not fit. It names the place.
            TypeError: The type cannot be converted.
        """
        before = getattr(_LOCAL, "attempts", None)
        _LOCAL.attempts = _Attempts()
        try:
            return self._read(data, tp, self.coerce)
        finally:
            _LOCAL.attempts = before

    def _model(self, tp: Any) -> Model:
        """Return the fields of a class, worked out only once."""
        model = self._models.get(tp)
        if model is None:
            model = self._models[tp] = build_model(tp, self.wire_name)
        return model

    def _read(self, data: Any, tp: Any, coerce: bool) -> Any:
        """Build a value of a type. Hooks come first, then the built-in rules."""
        hook = _is_hook_for(typing.get_origin(tp) or tp, self._structure_hooks)
        if hook is not None:
            try:
                return hook(_plain(data), tp)
            except StructureError:
                raise
            except (ValueError, KeyError, TypeError) as error:
                raise StructureError(f"{type(error).__name__}: {error}") from error
        resolver = self._resolvers.get(tp) if isinstance(tp, type) else None
        if resolver is not None:
            try:
                chosen = resolver(data)
            except (ValueError, KeyError, TypeError) as error:
                raise StructureError(
                    f"no class of {type_name(tp)} for this data: {error!r}"
                ) from error
            if chosen is not tp:
                return self._read(data, chosen, coerce)
        unaliased = unalias(tp)
        if typing.get_origin(unaliased) is Annotated:
            inner = typing.get_args(unaliased)[0]
            for item in metadata(unaliased):
                if isinstance(item, Discriminator):
                    return self._read_tagged(data, inner, item.key, coerce)
            return self._read(data, inner, coerce)
        if unaliased is not tp:
            return self._read(data, unaliased, coerce)
        if tp is Any or tp is object:
            return _plain(data)
        if tp is None or tp is NoneType:
            if data is None:
                return None
            raise _mismatch("null", data)
        if is_union(tp):
            return self._read_union(data, tp, coerce)
        origin = typing.get_origin(tp)
        if origin is Literal:
            for value in typing.get_args(tp):
                raw = value.value if isinstance(value, enum.Enum) else value
                if raw == data and type(raw) is type(data):
                    return value
            wanted = ", ".join(repr(v) for v in typing.get_args(tp))
            raise StructureError(f"expected one of {wanted}, got {_show(data)}")
        if tp in SEQUENCES or origin in SEQUENCES:
            return self._read_sequence(data, tp, coerce)
        if tp in MAPPINGS or origin in MAPPINGS:
            return self._read_mapping(data, tp, coerce)
        if isinstance(tp, type) and issubclass(tp, SCALAR_TYPES):
            return _read_scalar(data, tp, coerce)
        if tp is JsonObject:
            if not isinstance(data, dict):
                raise _mismatch("object", data)
            return JsonObject(_plain(data))
        if is_pydantic(tp):
            from ._pydantic import validate_json

            return validate_json(tp.model_validate_json, data, tp)
        if typing.is_typeddict(origin or tp):
            return self._read_typeddict(data, tp, coerce)
        return self._read_model(data, tp, coerce)

    def _read_sequence(self, data: Any, tp: Any, coerce: bool) -> Any:
        """Build a list, set or tuple from a JSON array."""
        if not isinstance(data, list):
            raise _mismatch("array", data)
        origin = typing.get_origin(tp) or tp
        args = typing.get_args(tp)
        if origin is tuple and args and args[-1] is not Ellipsis:
            if args == ((),):
                args = ()
            if len(args) != len(data):
                raise StructureError(f"expected {len(args)} items, got {len(data)}")
            types = list(args)
        else:
            types = [args[0] if args else Any] * len(data)
        items = []
        for index, (item, wanted) in enumerate(zip(data, types, strict=True)):
            try:
                items.append(self._read(item, wanted, coerce))
            except StructureError as error:
                raise error.inside(f"[{index}]") from error.__cause__
        if origin is tuple:
            return tuple(items)
        if origin in (set, cabc.Set):
            return set(items)
        if origin is frozenset:
            return frozenset(items)
        return items

    def _read_mapping(self, data: Any, tp: Any, coerce: bool) -> Any:
        """Build a dict from a JSON object."""
        if not isinstance(data, dict):
            raise _mismatch("object", data)
        args = typing.get_args(tp) or (Any, Any)
        result = {}
        for key, value in data.items():
            try:
                # JSON keys are always text, so numbers are read from it.
                name = key if args[0] in (str, Any) else self._read(key, args[0], True)
                if name in result:
                    raise StructureError("another key has the same value")
                result[name] = self._read(value, args[1], coerce)
            except StructureError as error:
                raise error.inside(f"[{key!r}]") from error.__cause__
        return result

    def _read_typeddict(self, data: Any, tp: Any, coerce: bool) -> Any:
        """Build a ``TypedDict``, and check its required keys."""
        if not isinstance(data, dict):
            raise _mismatch("object", data)
        required, types = model_keys(tp, self.wire_name)
        result = {}
        for key, value in data.items():
            if key not in types:
                self._reject_unknown(key)
                continue
            try:
                result[key] = self._read(value, bare_key_type(types[key]), coerce)
            except StructureError as error:
                raise error.inside(f".{key}") from error.__cause__
        for key in types:
            if key in required and key not in data:
                raise StructureError("missing", f".{key}")
        return result

    def _reject_unknown(self, key: str) -> None:
        """Raise an error for an unknown key, if the converter is set to."""
        if self.unknown == "error":
            raise StructureError("unknown key", f".{key}")

    def _read_model(self, data: Any, tp: Any, coerce: bool) -> Any:
        """Build an object by calling its class with the fields."""
        model = self._model(tp)
        if not isinstance(data, dict):
            raise _mismatch(model.cls.__name__, data)
        values: dict[str, Any] = {}
        known = set()
        for field in model.fields:
            known.add(field.key)
            if field.key not in data:
                if field.required and field.init:
                    raise StructureError("missing", f".{field.name}")
                continue
            try:
                value = self._read(data[field.key], field.type, coerce)
            except StructureError as error:
                raise error.inside(f".{field.name}") from error.__cause__
            values[field.name] = value
        if self.unknown == "error":
            for key in data:
                if key not in known:
                    self._reject_unknown(key)
        return make_instance(model, values)

    # -- unions ---------------------------------------------------------------

    def _read_union(self, data: Any, tp: Any, coerce: bool) -> Any:
        """Build the member of a union that fits the data, or remember it."""
        if not isinstance(data, (dict, list)):
            return self._find_member(data, tp, coerce)
        attempts: _Attempts = _LOCAL.attempts
        key = (id(data), id(tp), coerce)
        done = attempts.failed.pop(key, None)
        if done is None:
            try:
                done = _Done(data, tp, self._find_member(data, tp, coerce))
            except StructureError as error:
                done = _Done(data, tp, None, (error.reason, error.path))
        if attempts.depth:
            attempts.trail.append((key, done))
        if done.error is not None:
            raise StructureError(*done.error)
        return done.value

    def _attempt(self, data: Any, tp: Any, coerce: bool) -> Any:
        """Read a member of a union that may be the wrong one.

        What it read before it failed is kept for the next member. Without that, the
        work for nested unions would double at every level.
        """
        attempts: _Attempts = _LOCAL.attempts
        start = len(attempts.trail)
        attempts.depth += 1
        try:
            return self._read(data, tp, coerce)
        except StructureError:
            attempts.failed.update(attempts.trail[start:])
            del attempts.trail[start:]
            raise
        finally:
            attempts.depth -= 1
            if not attempts.depth:
                attempts.trail.clear()

    def _find_member(self, data: Any, tp: Any, coerce: bool) -> Any:
        """Build the member of a union that fits the data."""
        options = [m for m in members(tp) if strip(m) is not Unset]
        if data is None and any(strip(m) in (None, NoneType) for m in options):
            return None
        options = [m for m in options if strip(m) not in (None, NoneType)]
        if len(options) == 1:
            return self._read(data, options[0], coerce)
        models = [m for m in options if self._is_model(m)]
        wrong: Optional[StructureError] = None
        if len(models) > 1 and isinstance(data, dict):
            hint, chosen = self._choose(data, models)
            if hint is not None:
                try:
                    return self._attempt(data, hint, coerce)
                except StructureError as error:
                    wrong = error
                    chosen = None if chosen is hint else chosen
            if chosen is not None:
                try:
                    return self._attempt(data, chosen, coerce)
                except StructureError as error:
                    if len(options) == len(models) and wrong is None:
                        raise
                    wrong = wrong or error
            options = [m for m in options if m not in models]
            if self.unions == "best":
                try:
                    return self._read_best(data, models, coerce)
                except StructureError as error:
                    if not options:
                        raise wrong or error from None
        last = StructureError("no member of the union fits")
        for relaxed in (False, True) if coerce else (False,):
            for option in options:
                try:
                    return self._attempt(data, option, relaxed)
                except StructureError as error:
                    last = error
        if len(models) == 1 and isinstance(data, dict):
            # The data is an object, so the error of the only model is the useful one.
            return self._read(data, models[0], coerce)
        if len(options) == 1 and not models:
            raise last
        if wrong is not None:
            raise wrong
        names = ", ".join(type_name(strip(m)) for m in members(tp))
        raise StructureError(f"expected one of {names}, got {_show(data)}")

    def _read_best(self, data: dict[str, Any], models: list[Any], coerce: bool) -> Any:
        """Build the model that fits and declares most of the keys in the data."""

        def known(model: Any) -> int:
            return len(data.keys() & self._model_keys(model)[1].keys())

        first: Optional[StructureError] = None
        # The sort keeps the order of models that know as many keys.
        ordered = sorted(models, key=known, reverse=True)
        for relaxed in (False, True) if coerce else (False,):
            first = None
            for model in ordered:
                try:
                    return self._attempt(data, model, relaxed)
                except StructureError as error:
                    first = first or error
        raise first or StructureError("no member of the union fits")

    def _read_tagged(self, data: Any, tp: Any, key: str, coerce: bool) -> Any:
        """Build the member of a union that the discriminator field names."""
        if data is None and any(strip(m) in (None, NoneType) for m in members(tp)):
            return None
        if not isinstance(data, dict):
            raise _mismatch("object", data)
        if key not in data:
            raise StructureError("missing", f".{key}")
        for option in members(tp):
            if strip(option) in (None, NoneType, Unset):
                continue
            tags = self._literal_tags(option)
            if _hashable(data[key]) and tag_of(data[key]) in tags.get(key, ()):
                return self._read(data, option, coerce)
        raise StructureError(f"no model for {data[key]!r}", f".{key}")

    def _is_model(self, tp: Any) -> bool:
        """Tell whether a type is read from an object with known keys."""
        tp = strip(tp)
        origin = typing.get_origin(tp) or tp
        if not isinstance(origin, type) or origin in SEQUENCES or origin in MAPPINGS:
            return False
        if _is_hook_for(origin, self._structure_hooks) or origin in self._resolvers:
            return False
        if issubclass(origin, (*SCALAR_TYPES, JsonObject)) or origin in (
            NoneType,
            object,
            Unset,
        ):
            return False
        return True

    def _choose(self, data: dict[str, Any], models: list[Any]) -> tuple[Any, Any]:
        """Return the models of a union that match an object, if any.

        Returns:
            One that a tag only suggests, because the tag accepts other values too,
            and one that certainly matches.
        """
        hint = None
        shared = self._shared_tags(models)
        for key in shared:
            if key in data and _hashable(data[key]):
                for model in models:
                    if tag_of(data[key]) in self._literal_tags(model)[key]:
                        if self._all_closed(key, models):
                            return None, model
                        hint = hint or model
        # A tag that is missing or may have other values proves nothing.
        if any(key in data and self._all_closed(key, models) for key in shared):
            return hint, None
        for model, only in zip(models, self._own_keys(models), strict=True):
            if only and only.issubset(data):
                return hint, model
        return hint, None

    def _model_keys(self, tp: Any) -> tuple[frozenset[str], dict[str, Any]]:
        """Return the keys of a model, worked out only once."""
        tp = strip(tp)
        keys = self._keys.get(tp)
        if keys is None:
            keys = self._keys[tp] = model_keys(tp, self.wire_name)
        return keys

    def _literal_tags(self, tp: Any) -> dict[str, frozenset[Any]]:
        """Return the literals of a model, worked out only once."""
        tp = strip(tp)
        tags = self._tags.get(tp)
        if tags is None:
            tags = self._tags[tp] = literal_tags(tp, self.wire_name)
        return tags

    def _closed(self, tp: Any) -> frozenset[str]:
        """Return the keys that are only literals, worked out only once."""
        tp = strip(tp)
        keys = self._closed_tags.get(tp)
        if keys is None:
            keys = self._closed_tags[tp] = closed_tags(tp, self.wire_name)
        return keys

    def _shared_tags(self, models: list[Any]) -> list[str]:
        """Return the keys with different literals in every model.

        Those that accept nothing else come first.
        """
        tags = [self._literal_tags(m) for m in models]
        found = []
        for key in tags[0]:
            if all(key in other for other in tags):
                values = [value for other in tags for value in other[key]]
                if len(values) == len(set(values)):
                    found.append(key)
        return sorted(found, key=lambda key: not self._all_closed(key, models))

    def _all_closed(self, key: str, models: list[Any]) -> bool:
        """Tell whether a key accepts only literals in every model."""
        return all(key in self._closed(model) for model in models)

    def _own_keys(self, models: list[Any]) -> list[frozenset[str]]:
        """Return the required keys that only one of the models has."""
        keys = [self._model_keys(m) for m in models]
        result = []
        for index, (required, _) in enumerate(keys):
            others: set[str] = set()
            for position, (_, types) in enumerate(keys):
                if position != index:
                    others.update(types)
            result.append(required - others)
        return result

    # -- checks ---------------------------------------------------------------

    def can_param(self, tp: Any) -> bool:
        """Tell whether a type can be a path, query, header or form value."""
        tp = strip(tp)
        if is_union(tp):
            return all(self.can_param(m) for m in members(tp))
        if is_list(tp):
            args = [a for a in typing.get_args(tp) if a is not Ellipsis]
            return all(self.can_param(a) for a in args)
        origin = typing.get_origin(tp) or tp
        if _is_hook_for(origin, self._unstructure_hooks):
            return True
        return tp is Any or is_simple(tp)

    def check(self, tp: Any) -> None:
        """Check that a type can be read from JSON.

        Raises:
            TypeError: It cannot, or it has a union whose members cannot be
                told apart.
        """
        self._check_once(tp, reading=True)

    def check_send(self, tp: Any) -> None:
        """Check that a type can be sent as JSON.

        Raises:
            TypeError: It cannot.
        """
        self._check_once(tp, reading=False)

    def _check_once(self, tp: Any, *, reading: bool) -> None:
        """Check a type, skipping the models inside it that have passed before.

        The endpoints of a large API share most of their models.
        """
        seen: set[Any] = set()
        self._check(tp, seen, reading=reading)
        # Only now, because a model is marked as seen before its fields pass.
        self._checked[reading] |= seen

    def _check(self, tp: Any, seen: set[Any], *, reading: bool) -> None:
        """Look for unsupported types in a type, at any depth."""
        hooks: Mapping[Any, Any] = (
            self._structure_hooks if reading else self._unstructure_hooks
        )
        origin = typing.get_origin(tp) or tp
        if _is_hook_for(origin, hooks) or (reading and origin in self._resolvers):
            return
        unaliased = unalias(tp)
        if typing.get_origin(unaliased) is Annotated:
            inner = typing.get_args(unaliased)[0]
            if any(getattr(m, "_wirecall_whole", False) for m in metadata(unaliased)):
                raise TypeError(
                    f"the marker of {type_name(inner)} is for a whole body, not for a "
                    f"part of JSON"
                )
            tagged = [m for m in metadata(unaliased) if isinstance(m, Discriminator)]
            if tagged and reading:
                for option in members(inner):
                    if strip(option) in (None, NoneType, Unset):
                        continue
                    tags = self._literal_tags(option)
                    if tagged[0].key not in tags:
                        raise TypeError(
                            f"{type_name(strip(option))} has no Literal field for the "
                            f"discriminator {tagged[0].key!r}"
                        )
                    self._check(option, seen, reading=reading)
                return
            return self._check(inner, seen, reading=reading)
        tp = unaliased
        if isinstance(tp, TypeVar):
            raise TypeError(f"the type variable {tp} is not filled in")
        if tp in (Any, object, None, NoneType, Unset, JsonObject) or origin is Literal:
            return
        if is_union(tp):
            for option in members(tp):
                self._check(option, seen, reading=reading)
            if reading:
                self._check_union(tp)
            return
        if origin in SEQUENCES or origin in MAPPINGS:
            for arg in typing.get_args(tp):
                if arg is not Ellipsis and arg != ():
                    self._check(arg, seen, reading=reading)
            return
        if not isinstance(origin, type):
            raise TypeError(f"cannot convert {type_name(tp)}")
        if issubclass(origin, SCALAR_TYPES) or is_pydantic(tp):
            return
        if tp in seen or tp in self._checked[reading]:
            return
        seen.add(tp)
        name = origin.__name__
        if typing.is_typeddict(origin):
            keys = model_keys(tp, None)[1]
            types = {key: bare_key_type(hint) for key, hint in keys.items()}
        elif hasattr(origin, "_fields") and issubclass(origin, tuple):
            raise TypeError(f"{name} is a NamedTuple; register a hook for it")
        elif hasattr(origin, "__attrs_attrs__"):
            raise TypeError(
                f"{name} is an attrs class; use CattrsConverter or register a hook"
            )
        elif origin.__module__ in ("builtins", "io", "collections.abc", "typing"):
            raise TypeError(f"cannot convert {type_name(tp)}")
        else:
            model = self._model(tp)
            if reading and model.missing:
                raise TypeError(
                    f"{name}.__init__ needs {model.missing[0]!r}, which is not a "
                    f"field; give it a default or register a hook"
                )
            types = {f.name: f.type for f in model.fields}
        for key, inner in types.items():
            try:
                self._check(inner, seen, reading=reading)
            except TypeError as error:
                raise TypeError(f"{name}.{key}: {error}") from None

    def _check_union(self, tp: Any) -> None:
        """Reject unions whose members cannot be told apart when reading."""
        options = [m for m in members(tp) if strip(m) not in (None, NoneType, Unset)]
        models = [m for m in options if self._is_model(m)]
        strict = self.unions == "strict"
        if strict and len(models) > 1 and not self._shared_tags(models):
            if not all(self._own_keys(models)):
                names = ", ".join(type_name(strip(m)) for m in models)
                raise TypeError(
                    f"cannot tell {names} apart; give them a field with different "
                    f"Literal values, use Discriminator, or create the converter "
                    f'with unions="best"'
                )
        for index, later in enumerate(options):
            for earlier in options[:index]:
                if self._hides(strip(earlier), strip(later)):
                    first, second = type_name(strip(earlier)), type_name(strip(later))
                    raise TypeError(
                        f"in a union, {first} accepts everything that {second} does, "
                        f"so {second} would never be used; put {second} first"
                    )

    def _hides(self, first: Any, second: Any) -> bool:
        """Tell whether a type accepts all the JSON data of another."""
        if first in (Any, object):
            return True
        hooked = any(
            _is_hook_for(typing.get_origin(t) or t, self._structure_hooks)
            for t in (first, second)
        )
        if hooked or not isinstance(first, type):
            return (
                not hooked
                and typing.get_origin(first) in MAPPINGS
                and typing.get_args(first) in ((str, Any), (Any, Any))
                and self._is_model(second)
            )
        if first in MAPPINGS or first is JsonObject:
            return second in MAPPINGS or second is JsonObject or self._is_model(second)
        values: Optional[list[Any]] = None
        if typing.get_origin(second) is Literal:
            values = list(typing.get_args(second))
        elif isinstance(second, type) and issubclass(second, enum.Enum):
            values = [member.value for member in second]
        if values:
            raw = [v.value if isinstance(v, enum.Enum) else v for v in values]
            accepts: tuple[type, ...] = (int, float) if first is float else (first,)
            return first in (str, int, float, bool) and all(
                type(v) in accepts for v in raw
            )
        if not isinstance(second, type):
            return False
        if first is str:
            return issubclass(second, _STRING_FORMS)
        if first is float:
            return second is int
        return first is datetime.datetime and second is datetime.date


def make_instance(model: Model, values: dict[str, Any]) -> Any:
    """Build an object from the values of its fields.

    Raises:
        StructureError: The class does not accept them.
    """
    if model.by_attributes:
        instance: Any = object.__new__(model.cls)
        for name, value in values.items():
            setattr(instance, name, value)
        return instance
    values = dict(values)
    # Fields that the constructor does not take get the data afterwards, as
    # writing the object gives them.
    names = [f.name for f in model.fields if not f.init and f.name in values]
    later = {name: values.pop(name) for name in names}
    try:
        instance = model.cls(**values)
    except (ValueError, TypeError) as error:
        raise StructureError(f"{model.cls.__name__}: {error}") from error
    for name, value in later.items():
        # Frozen classes refuse setattr.
        object.__setattr__(instance, name, value)
    return instance


SCALAR_TYPES: tuple[type, ...] = (
    str,
    int,
    float,
    bytes,
    decimal.Decimal,
    uuid.UUID,
    datetime.date,
    datetime.time,
    enum.Enum,
)


def _hashable(data: Any) -> bool:
    """Tell whether JSON data can be looked up in a set."""
    return not isinstance(data, (dict, list))


def _show(data: Any) -> str:
    """Describe JSON data in a message without showing long values."""
    kinds = {dict: "object", list: "array", NoneType: "null"}
    if type(data) in kinds:
        return kinds[type(data)]
    name = "float" if isinstance(data, float) else type(data).__name__
    return name


def _mismatch(wanted: str, data: Any) -> StructureError:
    """Make the error for JSON data of the wrong kind."""
    return StructureError(f"expected {wanted}, got {_show(data)}")


def _read_scalar(data: Any, tp: type, coerce: bool) -> Any:
    """Read one value that is not an array or an object."""
    if issubclass(tp, enum.Enum):
        raw = _plain(data)
        for member in tp:
            if member.value == raw and type(member.value) is type(raw):
                return member
        if coerce and isinstance(raw, str):
            for member in tp:
                if str(member.value) == raw:
                    return member
        raise StructureError(f"{data!r} is not a value of {tp.__name__}")
    if issubclass(tp, bool):
        if isinstance(data, bool):
            return data
        if coerce and data in ("true", "false"):
            return data == "true"
        raise _mismatch("bool", data)
    if issubclass(tp, int):
        if isinstance(data, int) and not isinstance(data, bool):
            return tp(data)
        if coerce and isinstance(data, str):
            return _parse(tp, data, "int")
        if coerce and isinstance(data, float) and data.is_integer():
            return tp(data)
        raise _mismatch("int", data)
    if issubclass(tp, float):
        if isinstance(data, (int, float)) and not isinstance(data, bool):
            return tp(data)
        if coerce and isinstance(data, str):
            value = _parse(tp, data, "float")
            if math.isfinite(value):
                return value
        raise _mismatch("float", data)
    if issubclass(tp, decimal.Decimal):
        if isinstance(data, ExactFloat):
            return tp(data.text)
        if isinstance(data, str):
            return _parse(tp, data, "Decimal")
        if isinstance(data, (int, float)) and not isinstance(data, bool):
            return tp(str(data))
        raise _mismatch("Decimal", data)
    if not isinstance(data, str):
        raise _mismatch(tp.__name__, data)
    if issubclass(tp, str):
        return tp(data)
    if issubclass(tp, bytes):
        try:
            return tp(base64.b64decode(data, validate=True))
        except binascii.Error as error:
            raise StructureError(f"not valid base64: {error}") from error
    if issubclass(tp, uuid.UUID):
        return _parse(tp, data, "UUID")
    if issubclass(tp, (datetime.date, datetime.time)):
        return _parse(tp.fromisoformat, data, tp.__name__)
    raise _mismatch(tp.__name__, data)


def _parse(function: Callable[[str], C], text: str, wanted: str) -> C:
    """Call a parser and name the wanted type if it fails."""
    try:
        return function(text)
    except (ValueError, decimal.InvalidOperation):
        raise StructureError(f"expected {wanted}, got {text[:40]!r}") from None
