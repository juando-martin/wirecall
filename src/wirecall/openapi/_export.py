# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Writing an OpenAPI definition from a client class."""

from __future__ import annotations

import copy
import dataclasses
import datetime
import decimal
import enum
import http
import inspect
import json
import re
import typing
import uuid
from collections.abc import Iterator, Mapping
from typing import Any, Literal, Optional
from urllib.parse import urlsplit

from .._base import BaseClient, _clean_base_url, _key_header, _services_of
from .._bound import make_binding
from .._converter import Converter, _is_hook_for
from .._endpoint import Plan, Unresolved, endpoints_of, join_path, make_plan
from .._examples import MockResponse
from .._fields import Discriminator, bare_key_type, is_pydantic, model_keys
from .._headers import SECRET_QUERY, Headers
from .._jsonobject import JsonObject
from .._markers import (
    BodyParam,
    FileParam,
    FormParam,
    HeaderParam,
    JsonBody,
    ParamInfo,
    ParamMarker,
    PathParam,
    QueryParam,
    is_query_model,
    is_raw_type,
    query_fields,
)
from .._messages import origin_of
from .._readers import (
    AutoReader,
    HeadersReader,
    JsonReader,
    NoneReader,
    PagesReader,
    ResponseReader,
    WithResponseReader,
    build_reader,
)
from .._sentinels import Unset
from .._types import (
    MAPPINGS,
    SEQUENCES,
    NoneType,
    allows_none,
    allows_unset,
    is_list,
    is_union,
    members,
    metadata,
    strip,
    type_name,
    unalias,
    without_none,
)

Json = dict[str, Any]

#: Whether data is received, sent, or sent with only the fields that were set.
_Way = Literal["read", "write", "patch"]
_WAYS: tuple[_Way, ...] = ("read", "write", "patch")
_SUFFIX = {"read": "", "write": "Input", "patch": "Patch"}
_REF = "#/components/schemas/"
_MARK = "x-wirecall-class"
_METHODS = ("GET", "PUT", "POST", "DELETE", "OPTIONS", "HEAD", "PATCH", "TRACE")
_JSON = "application/json"
_FORM = "application/x-www-form-urlencoded"
_MULTIPART = "multipart/form-data"
_SECTION = re.compile(
    r"^(Args|Arguments|Attributes|Example|Examples|Note|Notes|Raises|Returns|Yields):$"
)
_SCALARS: tuple[tuple[type, Json], ...] = (
    (bool, {"type": "boolean"}),
    (int, {"type": "integer"}),
    (float, {"type": "number"}),
    (uuid.UUID, {"type": "string", "format": "uuid"}),
    (datetime.datetime, {"type": "string", "format": "date-time"}),
    (datetime.date, {"type": "string", "format": "date"}),
    (datetime.time, {"type": "string", "format": "time"}),
    (bytes, {"type": "string", "contentEncoding": "base64"}),
    (str, {"type": "string"}),
)


def export(
    client: type,
    *,
    title: Optional[str] = None,
    version: str = "0.0.0",
    schemas: Optional[Mapping[type, Mapping[str, Any]]] = None,
    security: Optional[Mapping[str, Mapping[str, Any]]] = None,
    notes: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Return the OpenAPI 3.1 definition of a client class.

    It says only what the class knows. What cannot be said is left out, and listed in
    ``notes``. Nothing is sent, and no instance is made.

    Args:
        client: A subclass of `wirecall.Client` or `wirecall.AsyncClient`.
        title: The title of the API. By default, the name of the class.
        version: The version of the API.
        schemas: The JSON Schema of classes that the client cannot describe, such as
            those with hooks in the converter.
        security: The security schemes of the API by name, as in
            ``{"bearer": {"type": "http", "scheme": "bearer"}}``. Any one of them is
            enough for each endpoint, except those with ``auth=None``.
        notes: A list to which everything that is left out is added.

    Returns:
        The definition, as data for JSON.

    Raises:
        TypeError: It is no client class, or it is generic, or a type that an
            endpoint names does not exist.
    """
    if not (isinstance(client, type) and issubclass(client, BaseClient)):
        raise TypeError(f"export() needs a client class, not {client!r}")
    if getattr(client, "__parameters__", ()):
        raise TypeError(
            f"{client.__name__} is generic; export a subclass that fills it in"
        )
    exporter = _Exporter(client, dict(schemas or {}), dict(security or {}))
    try:
        result = exporter.run(title or client.__name__, version)
    except (NameError, Unresolved) as error:  # a type of an error model, for example
        raise TypeError(f"{client.__name__}: {error}") from error
    if notes is not None:
        notes.extend(exporter.notes)
    return result


def _docs(thing: Any) -> tuple[str, str]:
    """Return the first paragraph of a docstring and the next ones, without sections."""
    text = inspect.cleandoc(getattr(thing, "__doc__", None) or "")
    kept = []
    for line in text.splitlines():
        if _SECTION.match(line):
            break
        kept.append(line)
    first, _, rest = "\n".join(kept).strip().partition("\n\n")
    return " ".join(first.split()), rest.strip()


def _class_docs(cls: type) -> str:
    """Return the docstring that a class has of its own."""
    text = cls.__dict__.get("__doc__") or ""
    if text.startswith(f"{cls.__name__}("):  # dataclasses write one with the fields
        return ""
    return "\n\n".join(filter(None, _docs(cls)))


# -- schemas ------------------------------------------------------------------


class _Schemas:
    """Describes types as the default converter reads and writes them.

    Named classes become components. While they are collected, references hold a
    number, because the names depend on whether both directions agree.
    """

    def __init__(
        self, converter: Any, given: dict[type, Mapping[str, Any]], note: Any
    ) -> None:
        self.converter = converter
        self.note = note
        self._given = given
        cls = type(converter)
        self.known = (
            isinstance(converter, Converter)
            and cls.structure is Converter.structure
            and cls.unstructure is Converter.unstructure
        )
        self._keys: dict[tuple[Any, _Way], int] = {}
        self._types: list[tuple[Any, _Way]] = []
        self._schemas: list[Json] = []

    def of(self, tp: Any, way: _Way) -> Json:
        """Return the schema of a type."""
        custom = self._given.get(typing.get_origin(strip(tp)) or strip(tp))
        if custom is not None:
            return self._component(tp, way, lambda: copy.deepcopy(dict(custom)))
        if not self.known:
            return {}
        reading = way == "read"
        bare = strip(tp)
        origin = typing.get_origin(bare) or bare
        converter = self.converter
        hooks = converter._structure_hooks if reading else converter._unstructure_hooks
        if _is_hook_for(origin, hooks) or (reading and origin in converter._resolvers):
            self.note(
                f"{type_name(bare)} has a hook in the converter, so its schema is "
                f"open; give one with schemas="
            )
            return {}
        if bare in (Any, object) or isinstance(bare, typing.TypeVar):
            return {}
        if bare in (None, NoneType):
            return {"type": "null"}
        if is_union(bare):
            return self._union(tp, bare, way)
        if origin is Literal:
            return self._enum(typing.get_args(bare), way)
        if origin in SEQUENCES:
            return self._sequence(bare, origin, way)
        if origin in MAPPINGS:
            args = typing.get_args(bare)
            inner = self.of(args[1], way) if len(args) == 2 else {}
            return {
                "type": "object",
                **({"additionalProperties": inner} if inner else {}),
            }
        if bare is JsonObject:
            return {"type": "object"}
        if isinstance(origin, type) and issubclass(origin, enum.Enum):
            return self._component(bare, way, lambda: self._enum(tuple(origin), way))
        if isinstance(origin, type) and issubclass(origin, decimal.Decimal):
            return self._decimal(reading)
        for cls, schema in _SCALARS:
            if isinstance(origin, type) and issubclass(origin, cls):
                return dict(schema)
        if is_pydantic(bare):
            return self._component(bare, way, lambda: self._pydantic(bare, way))
        return self._component(bare, way, lambda: self._model(bare, way))

    def _decimal(self, reading: bool) -> Json:
        """Describe a ``Decimal``, which is read from numbers and from text."""
        if reading:
            return {"type": ["string", "number"], "format": "decimal"}
        if self.converter.decimal_as_number:
            return {"type": "number"}
        return {"type": "string", "format": "decimal"}

    def _enum(self, values: tuple[Any, ...], way: _Way) -> Json:
        """Describe fixed values. A hook for sending does not count for reading."""
        if way == "read":
            values = tuple(v.value if isinstance(v, enum.Enum) else v for v in values)
        data = [self.converter.unstructure(value) for value in values]
        kinds = {str: "string", bool: "boolean", int: "integer", NoneType: "null"}
        found = {kinds.get(type(item)) for item in data}
        schema: Json = {}
        if len(found) == 1 and None not in found:
            schema["type"] = found.pop()
        return (
            {**schema, "enum": data} if len(data) != 1 else {**schema, "const": data[0]}
        )

    def _union(self, tp: Any, bare: Any, way: _Way) -> Json:
        """Describe a union; ``Unset`` is never a value."""
        options = [m for m in members(bare) if strip(m) is not Unset]
        null = any(strip(m) in (None, NoneType) for m in options)
        options = [m for m in options if strip(m) not in (None, NoneType)]
        found: list[Json] = []
        for option in options:
            schema = self.of(option, way)
            if schema not in found:
                found.append(schema)
        if {} in found:
            return {}
        if len(found) == 1 and null and isinstance(found[0].get("type"), str):
            if "enum" not in found[0] and "const" not in found[0]:
                return {**found[0], "type": [found[0]["type"], "null"]}
        tagged = self._discriminator(tp, options, found, way)
        if tagged and not null:
            return tagged
        if tagged:
            found = [tagged]
        if null:
            found.append({"type": "null"})
        return found[0] if len(found) == 1 else {"anyOf": found}

    def _discriminator(
        self, tp: Any, options: list[Any], found: list[Json], way: _Way
    ) -> Json:
        """Return a ``oneOf`` if one key tells the models apart, or nothing."""
        if len(found) < 2 or len(found) != len(options):
            return {}
        for option in options:  # the fields of these say nothing, or do not exist
            origin = typing.get_origin(strip(option)) or strip(option)
            if origin in self._given or _is_hook_for(
                origin, self.converter._unstructure_hooks
            ):
                return {}
        if not all(
            self.converter._is_model(m) and "$ref" in s
            for m, s in zip(options, found, strict=True)
        ):
            return {}
        given = [m.key for m in metadata(unalias(tp)) if isinstance(m, Discriminator)]
        keys = given or self.converter._shared_tags(options)[:1]
        if not keys:
            return {}
        mapping: dict[str, str] = {}
        for option, schema in zip(options, found, strict=True):
            required = self.converter._model_keys(option)[0]
            if way != "read" and is_pydantic(strip(option)):
                # The names for sending can be others.
                required = set(self.resolve(schema).get("required", ()))
            for _, value in self.converter._literal_tags(option).get(keys[0], ()):
                if not isinstance(value, str) or keys[0] not in required:
                    return {}  # OpenAPI needs a required text
                if value in mapping:
                    return {}  # it fits more than one
                mapping[value] = schema["$ref"]
        if len(mapping) < len(options):
            return {}
        if not self.converter._all_closed(keys[0], options):
            return {}  # another value may fit more than one
        ordered = dict(sorted(mapping.items()))
        return {
            "oneOf": found,
            "discriminator": {"propertyName": keys[0], "mapping": ordered},
        }

    def _sequence(self, bare: Any, origin: Any, way: _Way) -> Json:
        """Describe a list, a set or a tuple."""
        args = typing.get_args(bare)
        if origin is tuple and args and args[-1] is not Ellipsis:
            items = [] if args == ((),) else [self.of(arg, way) for arg in args]
            size = {"minItems": len(items), "maxItems": len(items)}
            return {
                "type": "array",
                **({"prefixItems": items} if items else {}),
                **size,
            }
        return {"type": "array", "items": self.of(args[0], way) if args else {}}

    # -- classes --------------------------------------------------------------

    def _component(self, tp: Any, way: _Way, make: Any) -> Json:
        """Return a reference to the schema of a class, made only once."""
        key = strip(tp), way
        number = self._keys.get(key)
        if number is None:
            number = self._keys[key] = len(self._schemas)
            self._types.append(key)
            self._schemas.append({})
            self._schemas[number] = make()
        return {"$ref": f"{_REF}{number}"}

    def resolve(self, schema: Json) -> Json:
        """Follow the references of a schema to the one that says something."""
        while set(schema) == {"$ref"}:
            number = str(schema["$ref"]).removeprefix(_REF)
            # A schema that was given can refer to something else.
            if not number.isdecimal() or int(number) >= len(self._schemas):
                break
            schema = self._schemas[int(number)]
        return schema

    def _model(self, tp: Any, way: _Way) -> Json:
        """Describe a class by its fields."""
        cls = typing.get_origin(tp) or tp
        fields: list[tuple[str, Any, bool]] = []
        if typing.is_typeddict(cls):
            required, types = model_keys(tp, None)
            for key, hint in types.items():
                hint = bare_key_type(hint)
                optional = way != "read" and allows_unset(hint)
                fields.append((key, hint, key in required and not optional))
        else:
            for item in self.converter._model(tp).fields:
                needed = item.required and item.init
                if way != "read":
                    needed = item.required and not item.unset
                fields.append((item.key, item.type, needed))
        schema: Json = {"type": "object"}
        text = _class_docs(cls)
        if text:
            schema["description"] = text
        schema["properties"] = {key: self.of(hint, way) for key, hint, _ in fields}
        names = [key for key, _, needed in fields if needed]
        if names:
            schema["required"] = names
        return schema

    def _pydantic(self, tp: Any, way: _Way) -> Json:
        """Let a pydantic model describe itself, with its definitions as components."""
        mode = "validation" if way == "read" else "serialization"
        try:
            maker, classes = _class_finder()
            options: Json = {"mode": mode, "ref_template": "#/$defs/{model}"}
            if _takes_generator(tp):
                options["schema_generator"] = maker
            schema = copy.deepcopy(tp.model_json_schema(**options))
        except Exception as error:
            self.note(f"{tp.__name__} has no schema: {type(error).__name__}")
            return {}
        inner = schema.pop("$defs", {})
        marks = {name: item.get(_MARK) for name, item in inner.items()}
        numbers: dict[str, str] = {}
        for name in inner:
            # The model itself, if it contains itself.
            if schema == {"$ref": f"#/$defs/{name}"}:
                numbers[name] = f"{_REF}{self._keys[tp, way]}"
                schema = inner[name]
                continue
            numbers[name] = f"{_REF}{len(self._schemas)}"
            cls = classes.get(marks[name])
            part = _Part(tp, name, cls)
            self._keys[part, way] = len(self._schemas)
            self._types.append((part, way))
            if cls in self._given:
                inner[name] = copy.deepcopy(dict(self._given[cls]))
            self._schemas.append(inner[name])
        omit = way != "read" and self.converter.omit_none

        def fix(data: Any) -> Any:
            if isinstance(data, list):
                return [fix(item) for item in data]
            if not isinstance(data, dict):
                return data
            data.pop(_MARK, None)
            data = {
                key: {name: fix(item) for name, item in value.items()}
                if key in ("properties", "patternProperties")
                and isinstance(value, dict)
                else value
                if key in ("default", "const", "enum", "examples")
                else fix(value)
                for key, value in data.items()
            }
            if "default" in data and not _is_json(data["default"]):
                self.note(f"a default of {tp.__name__} is not JSON, so it is left out")
                del data["default"]
            if data.get("uniqueItems") and isinstance(data.get("default"), list):
                # The order of a set changes from one process to another.
                data["default"] = sorted(data["default"], key=json.dumps)
            found = numbers.get(str(data.get("$ref", "")).rpartition("/")[2])
            if "$ref" in data and found:
                data["$ref"] = found
            mapping = data.get("discriminator")
            if isinstance(mapping, dict) and "mapping" in mapping:
                mapping["mapping"] = {
                    key: numbers.get(ref.rpartition("/")[2], ref)
                    for key, ref in mapping["mapping"].items()
                }
            if isinstance(data.get("properties"), dict) and "required" in data:
                optional = {
                    key
                    for key, item in data["properties"].items()
                    if omit
                    and isinstance(item, dict)
                    and item.get("default", 0) is None
                }
                left = [name for name in data["required"] if name not in optional]
                if way == "patch" or not left:
                    del data["required"]
                else:
                    data["required"] = left
            return data

        for name, number in numbers.items():
            index = int(number[len(_REF) :])
            given = classes.get(marks.get(name)) in self._given
            if index != self._keys[tp, way] and not given:
                self._schemas[index] = fix(inner[name])
        return typing.cast(Json, fix(schema))

    # -- names ----------------------------------------------------------------

    def components(self) -> tuple[Json, dict[str, str]]:
        """Return the named schemas, and the name for each numbered reference.

        A class that is both read and sent has one schema if both are the same.
        """
        groups: dict[Any, list[int]] = {}
        for number, (tp, _) in enumerate(self._types):
            groups.setdefault(_group(tp), []).append(number)
        for group in groups.values():
            group.sort(key=lambda n: _WAYS.index(self._types[n][1]))
        # Two are the same unless something in them differs, also further inside.
        stands = {n: group[0] for group in groups.values() for n in group}
        while True:
            texts = {
                number: json.dumps(
                    _rename(
                        _same(schema),
                        {f"{_REF}{n}": str(s) for n, s in stands.items()},
                    ),
                    sort_keys=True,
                    default=str,
                )
                for number, schema in enumerate(self._schemas)
            }
            new: dict[int, int] = {}
            for group in groups.values():
                chosen: list[int] = []
                for number in group:
                    same = (
                        n
                        for n in chosen
                        if texts[n] == texts[number] and stands[n] == stands[number]
                    )
                    new[number] = next(same, number)
                    if new[number] == number:
                        chosen.append(number)
            if new == stands:
                break
            stands = new
        names: dict[int, str] = {}
        taken: set[str] = set()
        for group in groups.values():
            first = self._types[group[0]][1]
            for number in group:
                if stands[number] != number:
                    continue
                tp, way = self._types[number]
                name = _component_name(tp) + ("" if way == first else _SUFFIX[way])
                unique, count = name, 2
                while unique in taken:
                    unique, count = f"{name}{count}", count + 1
                taken.add(unique)
                names[number] = unique
        refs = {f"{_REF}{n}": f"{_REF}{names[stands[n]]}" for n in stands}
        # Of those that are the same, the one with most descriptions and defaults.
        found: Json = {}
        for number, schema in enumerate(self._schemas):
            name, said = names[stands[number]], _rename(schema, refs)
            if name not in found or _size(said) > _size(found[name]):
                found[name] = said
        return dict(sorted(found.items())), refs


@dataclasses.dataclass(frozen=True)
class _Part:
    """A definition inside the schema of a pydantic model."""

    model: Any
    name: str
    cls: Any


def _takes_generator(model: Any) -> bool:
    """Tell whether a pydantic model takes a schema generator and has no other."""
    from pydantic.json_schema import GenerateJsonSchema

    found = inspect.signature(model.model_json_schema).parameters
    if "schema_generator" in found:
        return found["schema_generator"].default is GenerateJsonSchema
    return any(item.kind is item.VAR_KEYWORD for item in found.values())


def _class_finder() -> tuple[Any, dict[Any, Any]]:
    """Return a schema generator for pydantic that marks the schemas of classes.

    A mark is a number, by which the mapping gives the class. Pydantic itself tells
    only a name, which two classes can share.
    """
    from pydantic.json_schema import GenerateJsonSchema

    classes: dict[Any, Any] = {}

    class Finder(GenerateJsonSchema):
        def _marked(self, schema: Any, result: Any) -> Any:
            cls = schema.get("cls")
            if cls is None or "$ref" in result:
                return result
            classes[len(classes)] = cls
            return {**result, _MARK: len(classes) - 1}

        def model_schema(self, schema: Any) -> Any:
            return self._marked(schema, super().model_schema(schema))

        def dataclass_schema(self, schema: Any) -> Any:
            return self._marked(schema, super().dataclass_schema(schema))

        def enum_schema(self, schema: Any) -> Any:
            return self._marked(schema, super().enum_schema(schema))

        def typed_dict_schema(self, schema: Any) -> Any:
            return self._marked(schema, super().typed_dict_schema(schema))

    return Finder, classes


def _group(tp: Any) -> Any:
    """Return what the schemas of one class have in common."""
    if isinstance(tp, _Part):
        return ("pydantic", tp.name) if tp.cls is None else tp.cls
    return tp


def _size(schema: Any) -> int:
    """Tell how much a schema says."""
    return len(json.dumps(schema, default=str))


def _same(schema: Any) -> Any:
    """Return what matters when two schemas of one class are compared.

    Pydantic adds titles and defaults, and writes ``null`` in another way.
    """
    if isinstance(schema, list):
        return [_same(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    found = {
        key: {name: _same(item) for name, item in value.items()}
        if key in ("properties", "patternProperties") and isinstance(value, dict)
        else value
        if key in ("const", "enum")
        else _same(value)
        for key, value in schema.items()
        if key not in ("title", "description", "default")
    }
    kinds = found.get("type")
    if isinstance(kinds, list) and len(kinds) == 2 and kinds[1] == "null":
        rest = {**found, "type": kinds[0]}
        return {"anyOf": [rest, {"type": "null"}]}
    return found


def _component_name(tp: Any) -> str:
    """Return a name such as ``PagePet`` for ``Page[Pet]``."""
    if isinstance(tp, _Part):
        if tp.cls is not None and not getattr(tp.cls, "__parameters__", ()):
            return _component_name(tp.cls)
        return re.sub(r"[^A-Za-z0-9._-]+", "", tp.name) or "Model"
    name = getattr(typing.get_origin(tp) or tp, "__name__", "Model")
    for arg in typing.get_args(tp):
        name += "".join(
            part[:1].upper() + part[1:]
            for part in re.findall(r"[A-Za-z0-9]+", type_name(strip(arg)))
        )
    return re.sub(r"[^A-Za-z0-9._-]+", "", name) or "Model"


def _rename(data: Any, refs: Mapping[str, str], mapping: bool = False) -> Any:
    """Replace references, also those in the mapping of a discriminator."""
    if isinstance(data, list):
        return [_rename(item, refs) for item in data]
    if isinstance(data, dict):
        return {
            key: refs.get(value, value)
            if (mapping or key == "$ref") and isinstance(value, str)
            else _rename(value, refs, mapping=key == "mapping")
            for key, value in data.items()
        }
    return data


# -- operations ---------------------------------------------------------------


class _Exporter:
    """Collects the operations of a client class."""

    def __init__(
        self,
        client: type[BaseClient],
        schemas: dict[type, Mapping[str, Any]],
        security: dict[str, Mapping[str, Any]],
    ) -> None:
        self.client = client
        self.converter: Any = client.converter
        self.security = security
        self.notes: list[str] = []
        self.where = ""
        self.schemas = _Schemas(self.converter, schemas, self._note_type)
        self.paths: dict[str, Json] = {}
        self._shapes: dict[str, str] = {}
        url = client.base_url
        # A password in the URL is for the client, not for the definition.
        self.server = _clean_base_url(url)[0] if url else ""

    def note(self, text: str) -> None:
        """Remember something that is left out of the current endpoint."""
        self._add(f"{self.where}: {text}" if self.where else text)

    def _note_type(self, text: str) -> None:
        """Remember something about a type, once for all endpoints."""
        self._add(text)

    def _add(self, text: str) -> None:
        """Keep a note, unless it is there already."""
        if text not in self.notes:
            self.notes.append(text)

    def run(self, title: str, version: str) -> Json:
        """Return the definition."""
        info: Json = {"title": title, "version": version}
        if self.client.base_url and "@" in self.client.base_url:
            self.note("the credentials in base_url are left out")
        if getattr(self.converter, "coerce", False) is True:
            self.note(
                "the converter has coerce=True, so numbers and booleans may be texts, "
                "which the schemas do not say"
            )
        text = _class_docs(self.client)
        if text:
            info["description"] = text
        if not self.schemas.known:
            self.note(
                f"the converter {type(self.converter).__name__} is not the default "
                f"one, so schemas are open"
            )
        tags = []
        for trail, around, plans in self._services(
            self.client, "", frozenset(), (), ()
        ):
            cls = around[-1]
            if trail and plans:
                about = _class_docs(cls)
                tags.append(
                    {"name": trail, **({"description": about} if about else {})}
                )
            hidden = sorted(n for n, v in cls.headers.items() if v is not None)
            if hidden:
                self.where = ""
                self.note(f"fixed headers of {cls.__name__}: {', '.join(hidden)}")
            for name, plan in plans:
                self.where = f"{trail}.{name}" if trail else name
                self._endpoint(self.where, trail, around, plan)
        self.where = ""
        result: Json = {"openapi": "3.1.0", "info": info}
        if self.server:
            result["servers"] = [{"url": self.server.rstrip("/")}]
        if self.security:
            result["security"] = [{name: []} for name in self.security]
        if tags:
            result["tags"] = tags
        components, refs = self.schemas.components()
        result["paths"] = _rename(self.paths, refs)
        parts: Json = {}
        if components:
            parts["schemas"] = components
        if self.security:
            parts["securitySchemes"] = copy.deepcopy(dict(self.security))
        if parts:
            result["components"] = parts
        return result

    def _services(
        self,
        cls: Any,
        prefix: str,
        bound: frozenset[str],
        trail: tuple[str, ...],
        above: tuple[Any, ...],
    ) -> Iterator[tuple[str, tuple[Any, ...], list[tuple[str, Plan]]]]:
        """Yield the attributes that lead to a service, the classes, and its plans."""
        if cls in above:
            self.where = ".".join(trail)
            self.note("the service contains itself, so it is described only once")
            return
        bound = bound.union(cls._wirecall_binds)
        found = []
        for name, declaration in endpoints_of(cls).items():
            try:
                plan = self.client._plans.get((declaration, cls, prefix, bound))
                if plan is None:
                    plan = make_plan(declaration, cls, prefix, self.converter, bound)
            except Unresolved as error:
                raise TypeError(f"{cls.__name__}.{name}: {error}") from error
            found.append((name, plan))
        yield ".".join(trail), (*above, cls), found
        for name, child in _services_of(cls).items():
            path = join_path(prefix, child._path)
            yield from self._services(child, path, bound, (*trail, name), (*above, cls))

    def _server_of(self, options: Json) -> str:
        """Return the server of an endpoint by the rules of `BaseClient._server`."""
        other = options.get("base_url")
        if not other:
            return self.server
        declared = _clean_base_url(self.client._declared_server())[0]
        if declared.rstrip("/") != self.server.rstrip("/"):
            return self.server
        return _clean_base_url(other)[0]

    def _endpoint(
        self, key: str, tag: str, around: tuple[Any, ...], plan: Plan
    ) -> None:
        """Add the operation of an endpoint, which is in the last class ``around``."""
        cls = around[-1]
        spec, options = plan.spec, typing.cast(Json, plan.endpoint.options)
        method = plan.endpoint.method
        if method not in _METHODS:
            self.note(f"OpenAPI has no operations with the method {method}")
            return
        operation: Json = {"operationId": key}
        if tag:
            operation["tags"] = [tag]
        function = spec.declaration.function
        summary, text = _docs(function)
        if summary:
            operation["summary"] = summary
        if text:
            operation["description"] = text
        if hasattr(getattr(cls, spec.declaration.name, None), "__deprecated__") or (
            hasattr(function, "__deprecated__")
        ):
            operation["deprecated"] = True
        server = self._server_of(options)
        path = plan.endpoint.path
        if not path and urlsplit(server).path and server[-1] != "/":
            # The URL of the server itself, but a path in OpenAPI is never empty.
            server, _, last = server.rpartition("/")
            path = f"/{last}"
        if server.rstrip("/") != self.server.rstrip("/"):
            operation["servers"] = [{"url": server.rstrip("/")}]
        if self.security and "auth" in options and options["auth"] is None:
            operation["security"] = []
        if not path.startswith("/"):
            path = f"/{path}"
        # Paths that differ only in the names of placeholders are one in OpenAPI.
        shape = re.sub(r"\{[^{}]*\}", "{}", path)
        known = self._shapes.setdefault(shape, path)
        names = dict(
            zip(
                re.findall(r"\{(.*?)\}", path),
                re.findall(r"\{(.*?)\}", known),
                strict=True,
            )
        )
        parameters = self._parameters(around, plan, options, names)
        if parameters:
            operation["parameters"] = parameters
        body = self._body(cls, plan, options)
        if body:
            operation["requestBody"] = body
        operation["responses"] = self._responses(cls, plan, options)
        item = self.paths.setdefault(known, {})
        if method.lower() in item:
            self._join(item[method.lower()], operation, f"{method} {known}")
        else:
            item[method.lower()] = operation

    def _join(self, first: Json, second: Json, where: str) -> None:
        """Add the media types of a second endpoint with the same request.

        The requests may differ in one fixed value, such as ``stream``.
        """
        described = {"operationId", "tags", "summary", "description", "responses"}

        def request(operation: Json) -> Json:
            return {k: v for k, v in operation.items() if k not in described}

        either = _either(request(first), request(second))
        answers = _both_answers(first["responses"], second["responses"])
        if (
            either is None
            or answers is None
            or (either == request(first) and answers == first["responses"])
        ):
            self.note(f"left out, because {first['operationId']} has {where} already")
            return
        first.update(either, responses=answers)
        self.note(f"described together with {first['operationId']}")

    # -- parameters -----------------------------------------------------------

    def _parameters(
        self, around: tuple[Any, ...], plan: Plan, options: Json, names: dict[str, str]
    ) -> list[Json]:
        """Describe what goes into the path, the query and the headers."""
        found: list[Json] = []
        values: dict[str, tuple[ParamInfo, PathParam]] = {
            marker.name or info.name: (info, marker)
            for info, marker in plan.spec.parameters
            if isinstance(marker, PathParam)
        }
        for cls in around:
            if cls._wirecall_binds:
                try:
                    values.update(make_binding(cls, self.converter))
                except Unresolved as error:
                    raise TypeError(f"{cls.__name__}: {error}") from error
        for name, ours in names.items():
            bound, place = values[name]
            schema = self._text_schema(bound.type)
            if place.multi:
                self.note(f"{name} may contain slashes, which OpenAPI cannot say")
            found.append(
                {"name": ours, "in": "path", "required": True, "schema": schema}
            )
        for info, marker in plan.spec.parameters:
            if isinstance(marker, QueryParam):
                found += self._query(info, marker)
            elif isinstance(marker, HeaderParam):
                name = marker.header_name(info.name)
                if name.lower() in ("accept", "content-type", "authorization"):
                    self.note(f"the header {name} has another place in OpenAPI")
                    continue
                found.append(self._parameter(name, "header", info))
            elif not isinstance(marker, (PathParam, BodyParam, FormParam, FileParam)):
                self.note(
                    f"{info.name} has the marker {type(marker).__name__}, which is not "
                    f"part of the library"
                )
        key = _key_header(options)
        if key and not any(p["in"] == "header" and p["name"] == key for p in found):
            found.append({"name": key, "in": "header", "schema": {"type": "string"}})
        fixed = sorted(
            n for n, v in options.get("headers", {}).items() if v is not None
        )
        if fixed:
            self.note(f"fixed headers: {', '.join(fixed)}")
        taken = {p["name"] for p in found if p["in"] == "query"}
        for name, value in options.get("query", {}).items():
            text = self.converter.to_param(value)
            if text is None:
                continue
            if _has_set(value):
                self.note(f"the fixed value of {name} has no order, so it is left out")
                continue
            if name.lower() in SECRET_QUERY:
                self.note(f"the fixed value of {name} may be secret, so it is left out")
                if name not in taken:
                    plain = {"type": "string"}
                    found.append(
                        {"name": name, "in": "query", "required": True, "schema": plain}
                    )
                continue
            if name in taken:
                self.note(
                    f"the fixed query value of {name} is sent besides the parameter"
                )
                continue
            kind = "array" if isinstance(text, list) else "string"
            schema = {"type": kind, "const": text}
            found.append(
                {"name": name, "in": "query", "required": True, "schema": schema}
            )
        unique: dict[tuple[str, str], Json] = {}
        for item in found:
            name = item["name"].lower() if item["in"] == "header" else item["name"]
            if (item["in"], name) in unique:
                self.note(f"{item['name']} is sent by two parameters")
                continue
            unique[item["in"], name] = item
        return list(unique.values())

    @staticmethod
    def _needed(info: ParamInfo) -> bool:
        """Tell whether a parameter is always sent."""
        needed = info.default is inspect.Parameter.empty
        return needed and not allows_none(info.type) and not allows_unset(info.type)

    def _text_schema(self, tp: Any) -> Json:
        """Describe a value that is sent as text; ``None`` leaves it out."""
        rest = [m for m in members(tp) if strip(m) not in (None, NoneType, Unset)]
        if len(rest) == 1:
            return self.schemas.of(rest[0], "write")
        return self.schemas.of(typing.Union[tuple(rest)], "write") if rest else {}

    def _parameter(self, name: str, place: str, info: ParamInfo) -> Json:
        """Describe a parameter with a single value or a plain list."""
        found: Json = {"name": name, "in": place}
        if self._needed(info):
            found["required"] = True
        return {**found, "schema": self._text_schema(info.type)}

    def _query(self, info: ParamInfo, marker: QueryParam) -> list[Json]:
        """Describe a query parameter in its style."""
        style = marker.style_for(info.type, self.converter)
        name = marker.name or info.wire_name
        if style == "flat":
            return self._flat(info)
        found = self._parameter(name, "query", info)
        if style == "json":
            schema = found.pop("schema")
            return [{**found, "content": {_JSON: {"schema": schema}}}]
        if style in ("csv", "pipe", "space"):
            return [{**found, **_joined(style)}]
        if style == "deep":
            schema = self.schemas.resolve(found["schema"])
            properties = schema.get("properties", {}).values()
            if properties and all(map(self._is_single, properties)):
                return [{**found, "style": "deepObject", "explode": True}]
        if style in ("deep", "mixed"):
            self.note(f"OpenAPI has no style for {name}, sent as {style!r}")
            found["schema"] = {}
        return [found]

    def _is_single(self, schema: Json) -> bool:
        """Tell whether a schema describes one value, not a list or an object."""
        schema = self.schemas.resolve(schema)
        kinds = schema.get("type", ())
        kinds = {kinds} if isinstance(kinds, str) else set(kinds)
        return bool(kinds or "const" in schema or "enum" in schema) and not (
            kinds & {"array", "object"}
        )

    def _flat(self, info: ParamInfo) -> list[Json]:
        """Describe each field of a model as a parameter."""
        schema = self.schemas.resolve(self._text_schema(info.type))
        properties = schema.get("properties")
        if not properties:
            self.note(f"the fields of {info.name} are not known, so they are left out")
            return []
        marked = (
            query_fields(info.type, self.converter) if is_query_model(info.type) else {}
        )
        found = []
        for key, inner in properties.items():
            field = marked.get(key)
            item: Json = {"name": field.name if field else key, "in": "query"}
            always = self._needed(info) and key in schema.get("required", ())
            if always and not self._nullable(inner):  # a null is not sent
                item["required"] = True
            item["schema"] = inner
            if field and field.style != "repeat":
                item.update(_joined(field.style))
            found.append(item)
        return found

    def _nullable(self, schema: Any) -> bool:
        """Tell whether a schema allows null."""
        if not isinstance(schema, dict):
            return bool(schema)  # true allows everything
        schema = self.schemas.resolve(schema)
        kinds = schema.get("type")
        return (
            not schema
            or None in schema.get("enum", ())
            or ("const" in schema and schema["const"] is None)
            or kinds == "null"
            or (isinstance(kinds, list) and "null" in kinds)
            or any(self._nullable(item) for item in schema.get("anyOf", ()))
        )

    # -- bodies ---------------------------------------------------------------

    def _header(self, cls: Any, options: Json, name: str, near: bool = False) -> Any:
        """Return a fixed header of an endpoint, or ``None``.

        With ``near``, only the endpoint itself counts. The first place that has it
        wins, also if it removes the header.
        """
        places: list[Any] = [options.get("headers", {})]
        foreign = (
            "auth" in options
            and options["auth"] is None
            and origin_of(self._server_of(options)) != origin_of(self.server)
        )
        if not near and not foreign:  # another server gets no headers of the client
            places += [cls.headers, self.client.headers]
        for place in places:
            for key, value in place.items():
                if key.lower() == name:
                    return value
        return None

    def _media(self, cls: Any, plan: Plan, own: str, over: bool) -> list[str]:
        """Return the media types that a body can have, which headers may change."""
        options = typing.cast(Json, plan.endpoint.options)
        fixed = self._header(cls, options, "content-type", over)
        usual = own if fixed is None else str(fixed)
        for info, marker in plan.spec.parameters:
            if not isinstance(marker, HeaderParam):
                continue
            if marker.header_name(info.name).lower() != "content-type":
                continue
            found = [] if self._needed(info) else [usual]
            for member in members(info.type):
                bare = strip(member)
                if typing.get_origin(bare) is Literal:
                    found += [str(value) for value in typing.get_args(bare)]
                elif bare not in (None, NoneType, Unset):
                    return ["*/*"]
            return list(dict.fromkeys(found))
        return [usual]

    def _body(self, cls: Any, plan: Plan, options: Json) -> Json:
        """Describe the body, or return nothing."""
        way: _Way = "patch" if plan.endpoint.method == "PATCH" else "write"
        fixed = options.get("json", {})
        bodies = [(i, m) for i, m in plan.spec.parameters if isinstance(m, BodyParam)]
        forms: list[tuple[ParamInfo, ParamMarker]] = [
            (i, m)
            for i, m in plan.spec.parameters
            if isinstance(m, (FormParam, FileParam))
        ]
        if forms:
            return self._form(cls, plan, forms, bool(options.get("multipart")))
        if not bodies and not fixed:
            return {}
        embedded = [(i, m) for i, m in bodies if m.embed]
        if embedded or not bodies:
            content: Json
            schema: Json = {"type": "object", "properties": {}}
            required = []
            for info, marker in embedded:
                key = marker.name or info.wire_name
                schema["properties"][key] = self.schemas.of(info.type, way)
                always = info.default is inspect.Parameter.empty
                if always and not allows_unset(info.type):
                    required.append(key)
            if required:
                schema["required"] = required
            schema = self._with_fixed(schema, fixed)
            media = self._media(cls, plan, _JSON, False)
            content = {name: {"schema": schema} for name in media}
            return {"required": True, "content": content}
        ((info, marker),) = bodies
        needed = self._needed(info)
        texts = [strip(m) for m in members(info.type)]
        raw = is_raw_type(info.type) or (
            marker.content_type is not None and str in texts
        )
        if marker._wirecall_whole:
            media = self._media(
                cls, plan, marker.content_type or "application/xml", True
            )
            self.note("the XML of the body is not described")
            content = {name: {} for name in media}
        elif raw and not isinstance(marker, JsonBody):
            own = marker.content_type or "application/octet-stream"
            media = self._media(cls, plan, own, bool(marker.content_type))
            content = {name: {} for name in media}
        else:
            # Raw members of a union are sent as they are, and the others as JSON.
            hint = _without(info.type, NoneType, Unset)
            bytes_too = not isinstance(marker, JsonBody) and any(
                is_raw_type(m) for m in members(hint)
            )
            if bytes_too:
                hint = _without(
                    hint, *(strip(m) for m in members(hint) if is_raw_type(m))
                )
            schema = self.schemas.of(hint, way)
            if fixed:
                schema = self._with_fixed(schema, fixed, needed)
                needed = True
            own = marker.content_type or _JSON
            media = self._media(cls, plan, own, bool(marker.content_type))
            content = {name: {"schema": schema} if schema else {} for name in media}
            if bytes_too:
                own = marker.content_type or "application/octet-stream"
                for name in self._media(cls, plan, own, bool(marker.content_type)):
                    # With one media type for both, the schema cannot hold.
                    content[name] = {}
        return {**({"required": True} if needed else {}), "content": content}

    def _with_fixed(self, schema: Json, fixed: Json, needed: bool = True) -> Json:
        """Return the schema of an object to which the client adds fixed keys."""
        if not fixed:
            return schema
        found: Json = {**self.schemas.resolve(schema)}
        if "properties" not in found:
            self.note("the fixed keys of the body are described, but not the rest")
            found = {"type": "object"}
        properties: Json = {**found.get("properties", {})}
        required = list(found.get("required", ())) if needed else []
        for key, value in fixed.items():
            properties[key] = {"const": self.converter.unstructure(value)}
            if key.lower() in SECRET_QUERY:
                properties[key] = {}
                self.note(f"the fixed value of {key} may be secret, so it is left out")
            elif _has_set(value):
                properties[key] = {}
                self.note(f"the fixed value of {key} has no order, so it is left out")
            if key not in required:
                required.append(key)
        return {**found, "properties": properties, "required": required}

    def _form(
        self,
        cls: Any,
        plan: Plan,
        forms: list[tuple[ParamInfo, ParamMarker]],
        multipart: bool,
    ) -> Json:
        """Describe a form, whose media type may depend on whether there is a file."""
        properties: Json = {}
        encoding: Json = {}
        required, files, others = [], set(), False
        for info, marker in forms:
            name = getattr(marker, "name", None) or info.wire_name
            if name in properties:
                self.note(f"{name} is sent by two parameters")
                continue
            if isinstance(marker, FileParam):
                files.add(name)
                one = {"type": "string", "contentMediaType": "application/octet-stream"}
                many = any(is_list(m) for m in members(info.type))
                properties[name] = {"type": "array", "items": one} if many else one
            else:
                assert isinstance(marker, FormParam)
                if marker.style in ("deep", "mixed", "flat"):
                    self.note(
                        f"OpenAPI has no style for {name}, sent as {marker.style!r}"
                    )
                    others = True
                    continue
                properties[name] = self._text_schema(info.type)
                if marker.style == "json":
                    encoding[name] = {"contentType": _JSON}
                elif marker.style != "repeat":
                    encoding[name] = _joined(marker.style)
                if marker.content_type:
                    encoding.setdefault(name, {})["contentType"] = marker.content_type
            if self._needed(info):
                required.append(name)

        def media(names: list[str]) -> Json:
            schema: Json = {
                "type": "object",
                "properties": {n: properties[n] for n in names},
            }
            needed = [name for name in required if name in names]
            if needed:
                schema["required"] = needed
            styles = {name: encoding[name] for name in names if name in encoding}
            return {"schema": schema, **({"encoding": styles} if styles else {})}

        plain = [name for name in properties if name not in files]
        content: Json = {}
        if not multipart and not files & set(required):
            if plain or others:
                for one_type in self._media(cls, plan, _FORM, False):
                    content[one_type] = media(plain)
        if multipart or files:
            content[_MULTIPART] = media(list(properties))
        return {**({"required": True} if required else {}), "content": content}

    # -- responses ------------------------------------------------------------

    def _responses(self, cls: Any, plan: Plan, options: Json) -> Json:
        """Describe the answers that the client knows of."""
        spec = plan.spec
        answer: Json = {"description": "Success"}
        if plan.endpoint.method != "HEAD":
            content = self._content(plan)
            accept = self._header(cls, options, "accept")
            wanted = _media_of(str(accept)) if accept else "*/*"
            if len(content) == 1 and wanted != "*/*":
                content = {wanted: next(iter(content.values()))}
            if content:
                answer["content"] = content
        examples = options.get("examples", {})
        success = sorted(s for s in examples if 200 <= s < 300)
        found: Json = {}
        for status in success or ["2XX"]:
            found[str(status)] = copy.deepcopy(answer)
            if status in (204, 205):  # these never have a body
                found[str(status)] = {"description": _phrase(status)}
        for places in self._errors(cls, options):
            key, model = places
            reader: Any = build_reader(model)
            if isinstance(reader, JsonReader):
                schema = self.schemas.of(model, "read")
                body: Json = {_JSON: {"schema": schema} if schema else {}}
            else:
                body = {_media_of(reader.accept): {}}
                self.note(f"the body of the error {key} is not described")
            found[str(key)] = {"description": _phrase(key), "content": body}
        for status in sorted(spec.none_on):
            found[str(status)] = {"description": _phrase(status)}
        for status, value in examples.items():
            data, media_type = _example(value)
            if isinstance(value, MockResponse) and not value.content and data is None:
                found.setdefault(str(status), {"description": _phrase(status)})
                continue  # without a body
            if data is None and isinstance(value, MockResponse) or not _is_json(data):
                self.note(f"the example of {status} is not JSON")
                continue
            if str(status) not in found:
                # An exact status hides the range, so it repeats what that says.
                wide: Json = found.get(f"{status // 100}XX") or found.get("default", {})
                found[str(status)] = {
                    **copy.deepcopy(wide),
                    "description": _phrase(status),
                }
            entry = found[str(status)]
            content = entry.setdefault("content", {})
            if not media_type:
                media_type = next((name for name in content if "json" in name), _JSON)
            # The model is the same with another media type for JSON.
            usual: Json = next(
                (item for name, item in content.items() if "json" in name), {}
            )
            media = content.setdefault(media_type, copy.deepcopy(usual))
            media["examples"] = {"example": {"value": copy.deepcopy(data)}}
        return dict(sorted(found.items()))

    def _content(self, plan: Plan) -> Json:
        """Describe the body of a successful answer."""
        reader: Any = plan.spec.reader
        while isinstance(reader, WithResponseReader):
            reader = reader.inner
        if plan.spec.generator:
            self.note("it is a generator, so the answers of the server are not known")
            return {}
        if isinstance(reader, (NoneReader, HeadersReader)):
            return {}
        if isinstance(reader, JsonReader):
            tp = without_none(reader.type) if plan.spec.none_on else reader.type
            schema = self.schemas.of(tp, "read")
            return {_JSON: {"schema": schema} if schema else {}}
        if isinstance(reader, PagesReader):
            self.note("the pages are not described, only their items are known")
        elif isinstance(reader, (AutoReader, ResponseReader)):
            self.note("the result type does not tell what the server answers")
        elif reader.accept != "*/*":
            self.note("the content of the answer is not described")
        return {_media_of(reader.accept): {}}

    def _errors(self, cls: Any, options: Json) -> Iterator[tuple[Any, Any]]:
        """Yield the error models that can apply, the closest ones first."""
        seen: set[Any] = set()
        places = [options.get("error_models", {}), cls.error_models]
        for models in (*places, self.client.error_models):
            fresh = []
            for key, model in models.items():
                covers = {key, "default"}
                if isinstance(key, int):
                    covers.add(f"{key // 100}XX")
                if not covers & seen:
                    fresh.append(key)
                    yield key, model
            seen.update(fresh)


def _example(value: Any) -> tuple[Any, str]:
    """Return the data of an example, and its media type if it has one of its own."""
    if not isinstance(value, MockResponse):
        return value, ""
    media = Headers(value.headers).get("Content-Type", "").partition(";")[0].strip()
    if value.json is not None or "json" not in media:
        return value.json, media
    try:
        return json.loads(typing.cast(Any, value.content)), media
    except (TypeError, ValueError):
        return None, media


def _is_json(data: Any) -> bool:
    """Tell whether data can be written as JSON, which has no ``NaN``."""
    try:
        json.dumps(data, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return False
    return True


def _has_set(value: Any) -> bool:
    """Tell whether a value contains a set, whose order changes between processes."""
    if isinstance(value, (set, frozenset)):
        return len(value) > 1
    if isinstance(value, Mapping):
        return any(_has_set(item) for item in value.values())
    if dataclasses.is_dataclass(value):
        return any(
            _has_set(getattr(value, f.name, None)) for f in dataclasses.fields(value)
        )
    if is_pydantic(type(value)):
        return any(_has_set(item) for item in vars(value).values())
    return isinstance(value, (list, tuple)) and any(_has_set(item) for item in value)


def _without(tp: Any, *kinds: Any) -> Any:
    """Return a union without some members, keeping what is around it if possible."""
    if not any(strip(m) in (None, *kinds) for m in members(tp)):
        return tp
    rest = [m for m in members(tp) if strip(m) not in (None, *kinds)]
    return typing.Union[tuple(rest)] if rest else tp


def _spread(answers: Json, others: Json) -> Json:
    """Repeat what a range of statuses says for the exact statuses of others.

    An exact status hides the range, so both have to be described with the same ones.
    """
    found: Json = copy.deepcopy(answers)
    for status in others:
        wide = answers.get(f"{status[0]}XX")
        if wide is None and status[0] in "345":
            wide = answers.get("default")
        if status in found or wide is None:
            continue
        found[status] = {**copy.deepcopy(wide), "description": _phrase(status)}
        if status in ("204", "205"):  # these never have a body
            found[status].pop("content", None)
    exact = any(status[0] == "2" and status not in ("204", "205") for status in others)
    if "2XX" not in others and exact:
        found.pop("2XX", None)  # the exact ones are what is known
    return found


def _both_answers(first: Json, second: Json) -> Optional[Json]:
    """Describe the answers of two endpoints together, unless they contradict."""
    found, more = _spread(first, second), _spread(second, first)
    for status, answer in more.items():
        if status not in found:
            found[status] = answer
            continue
        mine = found[status]
        if ("content" in mine) != ("content" in answer):
            return None  # OpenAPI cannot say that there may be no body
        for media, content in answer.get("content", {}).items():
            known = mine["content"].setdefault(media, content)
            if known.get("schema") != content.get("schema"):
                return None
            if "examples" in content:
                known.setdefault("examples", content["examples"])
    return dict(sorted(found.items()))


def _values_in(request: Json) -> dict[tuple[Any, ...], Any]:
    """Return the schemas of the parameters and of the keys of a body, by place."""
    found: dict[tuple[Any, ...], Any] = {}
    for index, parameter in enumerate(request.get("parameters", ())):
        if "schema" in parameter:
            found["parameters", index, "schema"] = parameter["schema"]
    for media, content in request.get("requestBody", {}).get("content", {}).items():
        schema = content.get("schema")
        fields = schema.get("properties") if isinstance(schema, dict) else None
        if isinstance(fields, dict):
            place = ("requestBody", "content", media, "schema", "properties")
            found.update({(*place, key): value for key, value in fields.items()})
    return found


def _either(first: Json, second: Json) -> Optional[Json]:
    """Describe two requests as one, if at most one fixed value is different."""
    if first == second:
        return first
    ours, theirs = _values_in(first), _values_in(second)
    places = [place for place in ours if ours[place] != theirs.get(place)]
    if len(places) != 1 or places[0] not in theirs:
        return None
    (place,) = places
    schema = _either_value(ours[place], theirs[place], place[0] == "parameters")
    if schema is None:
        return None
    made = []
    for request in (first, second):
        node = request = copy.deepcopy(request)
        for key in place[:-1]:
            node = node[key]
        node[place[-1]] = schema
        made.append(request)
    return made[0] if made[0] == made[1] else None


def _either_value(first: Any, second: Any, text: bool) -> Optional[Json]:
    """Return a schema for the values of two schemas that list theirs.

    Args:
        first: A schema.
        second: Another one.
        text: Whether the values are sent as text, so that ``true`` is a boolean.
    """
    values: list[Any] = []
    others = []
    for schema in (first, second):
        if not isinstance(schema, dict):
            return None
        rest = {k: v for k, v in schema.items() if k not in ("const", "enum")}
        if "const" in schema:
            found = [schema["const"]]
        elif "enum" in schema:
            found = schema["enum"]
        elif schema.get("type") == "boolean":
            found = ["false", "true"] if text else [False, True]
        else:
            return None
        if text or all(isinstance(value, bool) for value in found):
            found = [{"false": False, "true": True}.get(str(v), v) for v in found]
        # In Python, but not in JSON, true is equal to 1.
        known = [(type(value), value) for value in values]
        values += [value for value in found if (type(value), value) not in known]
        others.append(rest)
    if all(isinstance(value, bool) for value in values):
        for rest in others:
            rest.pop("type", None)
        if others[0] != others[1]:
            return None
        only = {"const": values[0]} if len(values) == 1 else {}
        return {"type": "boolean", **only, **others[0]}
    if text:
        values = [str(v).lower() if isinstance(v, bool) else v for v in values]
    return {**others[0], "enum": values} if others[0] == others[1] else None


def _joined(style: str) -> Json:
    """Return how OpenAPI names the style of a list in one text."""
    names = {"csv": "form", "pipe": "pipeDelimited", "space": "spaceDelimited"}
    return {"style": names[style], "explode": False}


def _media_of(accept: str) -> str:
    """Return the first media type of an ``Accept`` header."""
    return accept.split(",")[0].split(";")[0].strip()


def _phrase(status: Any) -> str:
    """Return a short description of a status."""
    try:
        return http.HTTPStatus(int(status)).phrase
    except ValueError:
        return "Error" if status == "default" else f"Status {status}"
