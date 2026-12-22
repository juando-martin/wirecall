# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Turning schemas into Python types.

The whole client is worked out twice. The first time finds out which schemas are
sent and which are received, because that decides how they look. Only the second
time counts.
"""

from __future__ import annotations

import functools
import json
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from typing import Any, Literal, Optional

from ._definition import Definition, Json
from ._errors import GenerateError, Notes
from ._layout import docstring, first_paragraph, literal, sentence, wrap
from ._names import MEMBERS, TYPE_NAMES, pascal, singular, snake, unique, words
from ._settings import Settings

Way = frozenset[Literal["in", "out", "hook"]]
SENT: Way = frozenset({"in"})
RECEIVED: Way = frozenset({"out"})
BOTH: Way = SENT | RECEIVED
# The body of a webhook: a request body for readOnly and writeOnly, but read here.
HOOK: Way = frozenset({"hook"})


def _facing(way: Way) -> Way:
    """Return the direction that readOnly and writeOnly mean for a way."""
    return frozenset("in" if w == "hook" else w for w in way)


def _reads(way: Way) -> bool:
    """Tell whether bodies of this way arrive here, so that they must be lenient."""
    return bool(way & {"out", "hook"})


#: Keys that say something about the type, and not only about a place or a rule.
_SHAPE = {
    "$ref", "additionalProperties", "allOf", "anyOf", "const", "enum", "format",
    "items", "oneOf", "patternProperties", "prefixItems", "properties", "type",
}  # fmt: skip

#: The order of the members of a union. Wirecall tries them one after the other, so
#: what accepts less has to come first.
_RANKS = {
    "None": 0, "literal": 0, "bool": 1, "int": 2, "float": 3, "UUID": 4, "dt.date": 5,
    "dt.datetime": 6, "dt.time": 7, "Decimal": 8, "bytes": 9, "file": 9, "model": 20,
    "list": 21, "dict": 22, "str": 30,
}  # fmt: skip

_FORMATS = {
    "date-time": "datetime",
    "date": "date",
    "time": "time",
    "uuid": "UUID",
    "byte": "bytes",
    "base64": "bytes",
    "decimal": "Decimal",
}
_CODE = {"datetime": "dt.datetime", "date": "dt.date", "time": "dt.time"}

#: The types of JSON for the values of Python.
_KINDS = {
    "str": "string", "bool": "boolean", "int": "integer", "float": "number",
    "list": "array", "dict": "object",
}  # fmt: skip

_MANY_VALUES = 6

#: Many times more than the largest real definitions need.
_MOST_STEPS = 1_000_000


@dataclass(frozen=True)
class Type:
    """A Python type.

    Attributes:
        code: How to write it, without ``Optional``.
        kind: ``"scalar"``, ``"literal"``, ``"model"``, ``"list"``, ``"dict"``,
            ``"union"``, ``"file"`` or ``"any"``.
        null: Whether it can also be ``None``.
        item: The type of the items of a list.
        members: The members of a union.
        parts: The types of the items of a tuple, in order.
        values: The values of a literal.
        named: Whether the code is a name for something else.
    """

    code: str
    kind: str = "scalar"
    null: bool = False
    item: Optional[Type] = None
    members: tuple[Type, ...] = ()
    parts: tuple[Type, ...] = ()
    values: tuple[Any, ...] = ()
    named: bool = False

    @property
    def optional(self) -> str:
        """The code, with ``Optional`` if it can be ``None``."""
        return self.maybe() if self.null else self.code

    def maybe(self) -> str:
        """Return the code for a value that may be ``None``."""
        if self.kind == "any" or self.code == "None":
            return self.code
        return f"Optional[{self.code}]"

    @property
    def unsettable(self) -> str:
        """The code for a value that may be ``None`` or left out."""
        if self.kind == "any":
            return self.code
        if self.code == "None":
            return "Union[None, Unset]"
        return f"Union[{self.code}, None, Unset]"

    @property
    def simple(self) -> bool:
        """Whether it is a single value with a text form."""
        if self.kind == "union":
            return all(member.simple for member in self.members)
        return self.kind in ("scalar", "literal")

    @property
    def flat(self) -> bool:
        """Whether it is simple, or a list of simple values."""
        if self.parts:
            return all(part.simple for part in self.parts)
        if self.kind == "list":
            return self.item is not None and self.item.simple
        return self.simple

    @property
    def rank(self) -> int:
        """The place in a union."""
        if self.members:
            return max(member.rank for member in self.members)
        return _RANKS[self.code if self.kind == "scalar" else self.kind]


ANY = Type("Any", "any", null=True)
STR = Type("str")


@dataclass
class Shape:
    """The properties of an object, with all the parts of ``allOf`` put together.

    Attributes:
        properties: The schemas by name.
        required: The names that must be there.
        variants: The shapes of a ``oneOf`` next to the properties.
        label: A name for it, if it is a variant.
        extra: Whether it describes other keys too.
        open: Whether it says that other keys are allowed, but not what they are.
        loose: The properties that one of the alternatives does not mention. The
            values that the others list are not all that is allowed.
    """

    properties: dict[str, Any] = field(default_factory=dict)
    required: dict[str, None] = field(default_factory=dict)
    variants: list[Shape] = field(default_factory=list)
    label: str = ""
    extra: bool = False
    open: bool = False
    loose: set[str] = field(default_factory=set)

    def add(self, other: Shape) -> None:
        """Add the properties of another shape, which may refine the own ones."""
        for name, schema in other.properties.items():
            self._combine(name, schema, name in other.loose)
        self.extra = self.extra or other.extra
        self.open = self.open or other.open
        self.required.update(other.required)
        if self.variants:
            self.add_alternatives(other.variants)
        else:
            self.variants = other.variants

    def _combine(self, name: str, schema: Any, loose: bool) -> None:
        """Add a property, which has to fit the own one too."""
        if name not in self.properties:
            self.properties[name] = schema
            if loose:
                self.loose.add(name)
            return
        own = self.properties[name]
        if loose and _has_enum(schema):
            return
        if name in self.loose and _has_enum(own):
            self.properties[name] = schema
        elif _has_enum(own) and _allows_all(schema, own):
            # The values stay, but the later description wins.
            more = schema if isinstance(schema, dict) else {}
            self.properties[name] = {**own, **more}
        else:
            self.properties[name] = _refine(own, schema)
        self.loose.discard(name)

    def add_alternatives(
        self, others: list[Shape], known: Optional[dict[int, Shape]] = None
    ) -> None:
        """Add the properties of shapes of which only one has to fit.

        A property may have the values of each, within the limits of the own one.

        Args:
            others: The shapes.
            known: The flat forms that are worked out already, by identity.
        """
        known = {} if known is None else known
        flat = [other.flat(known) for other in others]
        for name in dict.fromkeys(name for other in flat for name in other.properties):
            found = [o.properties[name] for o in flat if name in o.properties]
            schema = functools.reduce(_widen, found)
            loose = len(found) < len(flat) or any(name in o.loose for o in flat)
            self._combine(name, schema, loose)
        self.extra = self.extra or any(other.extra for other in flat)
        self.open = self.open or any(other.open for other in flat)

    def flat(self, known: Optional[dict[int, Shape]] = None) -> Shape:
        """Return a copy with the properties of the variants as its own."""
        known = {} if known is None else known
        if id(self) not in known:
            copy = replace(
                self,
                properties=dict(self.properties),
                required=dict(self.required),
                variants=[],
                loose=set(self.loose),
            )
            copy.add_alternatives(self.variants, known)
            known[id(self)] = copy
        return known[id(self)]


class _Tag(dict[str, Any]):
    """The schema of a discriminator, which has only the values of its model."""


def _refine(first: Any, second: Any) -> Any:
    """Combine two schemas of one property; the later part of ``allOf`` wins."""
    if isinstance(first, _Tag) and isinstance(second, _Tag):
        return _Tag(
            {**first, "enum": list(dict.fromkeys(first["enum"] + second["enum"]))}
        )
    if not isinstance(first, dict) or not isinstance(second, dict):
        return first if second is True else second
    if not second.keys() & _SHAPE:
        return {**first, **second}
    ours, theirs = first.get("enum"), second.get("enum")
    if isinstance(ours, list) and isinstance(theirs, list):
        both = [value for value in theirs if value in ours]
        if both and both != theirs:
            return type(second)({**second, "enum": both})
    if second.keys() & {"properties", "allOf"} and first.keys() & {
        "properties",
        "allOf",
        "$ref",
    }:
        return {"allOf": [first, second]}
    return second


def _has_enum(schema: Any) -> bool:
    """Tell whether a schema lists its values, and not as a discriminator."""
    listed = isinstance(schema, dict) and isinstance(schema.get("enum"), list)
    return listed and not isinstance(schema, _Tag)


def _kind(listed: Json) -> Any:
    """Return the type of a schema that lists its values, also if it is left out."""
    kind = listed.get("type")
    if kind is None and all(isinstance(value, str) for value in listed["enum"]):
        return "string"
    return kind


def _allows_all(schema: Any, listed: Json) -> bool:
    """Tell whether a schema allows every value that another one lists."""
    if not isinstance(schema, dict):
        return schema is True
    kind = _kind(listed)
    plain = schema.keys() & _SHAPE <= {"type", "format"}
    return plain and schema.get("type", kind) == kind


def _widen(first: Any, second: Any) -> Any:
    """Combine the schemas that two alternatives have for one property."""
    if _has_enum(first) and _has_enum(second):
        if _kind(first) != _kind(second):
            return second
        more = [value for value in first["enum"] if value not in second["enum"]]
        return {**second, "enum": [*second["enum"], *more]} if more else second
    if _has_enum(first) and _allows_all(second, first):
        return second
    if _has_enum(second) and _allows_all(first, second):
        return first
    return _refine(first, second)


def _has_model(tp: Type) -> bool:
    """Tell whether a type is a model, or has one inside."""
    inner = (*tp.members, *tp.parts, *([tp.item] if tp.item else []))
    return tp.kind == "model" or any(map(_has_model, inner))


def as_text(tp: Type) -> Type:
    """Return the type for a place that holds only text, where base64 is a ``str``."""
    if tp.kind == "scalar" and tp.code == "bytes":
        return replace(tp, code="str")
    if tp.parts:
        parts = tuple(map(as_text, tp.parts))
        if parts == tp.parts:
            return tp
        code = f"Tuple[{', '.join(part.optional for part in parts)}]"
        return Type(code, "list", tp.null, parts=parts)
    if tp.kind == "list" and tp.item is not None:
        # Items of any type arrive as text here, as a value of any type does.
        item = STR if tp.item.kind == "any" else as_text(tp.item)
        same = item == tp.item
        return tp if same else Type(f"List[{item.optional}]", "list", tp.null, item)
    if tp.kind == "union":
        members = tuple(dict.fromkeys(map(as_text, tp.members)))
        if members == tp.members:
            return tp
        if len(members) == 1:
            return replace(members[0], null=tp.null)
        ordered = tuple(sorted(members, key=lambda member: member.rank))
        code = f"Union[{', '.join(member.code for member in ordered)}]"
        return Type(code, "union", tp.null, members=ordered)
    return tp


def _nullable(schema: Json) -> bool:
    """Tell whether the keys next to the type allow ``null``."""
    kind = schema.get("type")
    return schema.get("nullable") is True or (isinstance(kind, list) and "null" in kind)


@dataclass
class _Class:
    """A dataclass whose fields are still to be worked out."""

    name: str
    shape: Shape
    way: Way
    ref: Optional[str]
    key: str
    description: str
    place: tuple[int, int]


class Models:
    """Collects the models that a client needs.

    Args:
        definition: The definition.
        settings: The configuration.
        notes: Receives what cannot be expressed.
        before: The result of the first time.
    """

    def __init__(
        self,
        definition: Definition,
        settings: Settings,
        notes: Notes,
        before: Optional[Models] = None,
    ) -> None:
        self.definition = definition
        self.settings = settings
        self.notes = notes
        self.before = before
        self.ways: dict[str, Way] = {}
        self.needs: dict[str, set[str]] = defaultdict(set)
        self.one_way: set[str] = set()
        self.tags: dict[str, dict[str, list[str]]] = before.tags if before else {}
        self.split = before._find_split() if before else set()
        self.best = False
        # What the client imports besides TYPE_NAMES, which the first time finds out.
        self.library: set[str] = set(before.library) if before else set()
        # Names that generated files define besides the models.
        self.reserved: set[str] = set(before.reserved) if before else set()
        self.taken = {*TYPE_NAMES, *self.library, *self.reserved}
        self.classes: list[tuple[tuple[int, int], str, str]] = []
        self.aliases: list[tuple[str, str]] = []
        self._types: dict[tuple[str, Way], Type] = {}
        self._active: list[tuple[str, Way]] = []
        self._inline: dict[tuple[int, Way, bool], tuple[Any, Type]] = {}
        self._waiting: list[_Class] = []
        self._owner: Optional[str] = None
        self._place = (10**9, 0)
        self._steps = 0
        self._circles = 0
        self._shapes: dict[str, Shape] = {}
        self._name_components()
        self.camel = self._is_camel()

    # -- names ---------------------------------------------------------------

    def _name_components(self) -> None:
        """Give every component a name, whether it is used or not."""
        schemas = self._schemas()
        self.order = {ref: number for number, ref in enumerate(schemas)}
        self.names: dict[str, str] = {}
        self.keys = {ref: ref.rpartition("/")[2] for ref in schemas}
        renamed = self.settings.models
        for ref, key in self.keys.items():
            key = self.keys[ref] = key.replace("~1", "/").replace("~0", "~")
            if key in renamed:
                self.settings.use("models", key)
                self.names[ref] = unique([renamed[key]], self.taken)
        for ref, key in self.keys.items():
            if ref not in self.names:
                name = pascal(key)
                self.names[ref] = unique(_class_names(name), self.taken)
        self.children = self._find_children(schemas)

    def _schemas(self) -> Json:
        """Return the schemas of the components, by reference."""
        components = self.definition.root.get("components")
        schemas = components.get("schemas") if isinstance(components, dict) else None
        if not isinstance(schemas, dict):
            return {}
        return {
            f"#/components/schemas/{k.replace('~', '~0').replace('/', '~1')}": v
            for k, v in schemas.items()
        }

    def _is_camel(self) -> bool:
        """Tell whether most properties are written like ``photoUrls``."""
        from .._converter import camel_case

        camel = plain = 0
        for schema in self._schemas().values():
            properties = schema.get("properties") if isinstance(schema, dict) else None
            for wire in properties if isinstance(properties, dict) else ():
                name = snake(wire)
                camel += name != wire and camel_case(name) == wire
                plain += name == wire and "_" in wire
        return camel > plain

    def wire(self, name: str) -> str:
        """Return the name that the converter gives to a Python name."""
        from .._converter import camel_case

        return camel_case(name) if self.camel else name

    def field_name(self, wire: str, taken: set[str]) -> str:
        """Return a Python name for a property or a parameter."""
        name = snake(wire)
        return unique([f"{name}_"] if name in MEMBERS else [name], taken)

    # -- the first time ------------------------------------------------------

    def _find_split(self) -> set[str]:
        """Return the components that need a class for each direction."""
        both = {ref for ref, way in self.ways.items() if _facing(way) == BOTH}
        users: dict[str, set[str]] = defaultdict(set)
        for user, needed in self.needs.items():
            for node in needed:
                users[node].add(user)
        found: set[str] = set()
        waiting = list(self.one_way)
        while waiting:
            node = waiting.pop()
            # What is not used in both directions needs no second class.
            if node not in found and (node in both or node.startswith("schema ")):
                found.add(node)
                waiting += users[node]
        return found & both

    def _find_children(self, schemas: Json) -> dict[str, list[str]]:
        """Find the models that extend a base model with a discriminator."""
        direct: dict[str, list[str]] = defaultdict(list)
        for ref, schema in schemas.items():
            parts = schema.get("allOf") if isinstance(schema, dict) else None
            for part in parts if isinstance(parts, list) else ():
                if isinstance(part, dict) and isinstance(part.get("$ref"), str):
                    direct[part["$ref"]].append(ref)
        found = {}
        for ref, schema in schemas.items():
            if not direct.get(ref) or not _tag_of(schema):
                continue
            if schema.keys() & {"oneOf", "anyOf"}:
                continue
            children: list[str] = []
            queue = list(direct[ref])
            while queue:
                child = queue.pop(0)
                if child != ref and child not in children:
                    children.append(child)
                    queue += direct.get(child, [])
            found[ref] = children
        return found

    def _remember_tags(self, schema: Json, members: list[str]) -> None:
        """Remember the discriminator values of the members of a union."""
        tag = _tag_of(schema)
        if tag is None:
            return
        mapping = schema["discriminator"].get("mapping")
        values: dict[str, list[str]] = defaultdict(list)
        for value, target in mapping.items() if isinstance(mapping, dict) else ():
            if isinstance(target, str):
                values[self._last(target) if "#" in target else target].append(value)
        for ref in members:
            last, name = self._last(ref), _name_in(ref)
            names = [*values.get(last, []), *values.get(name, [])] or [name]
            known = self.tags.setdefault(last, {}).setdefault(tag, [])
            known += [name for name in names if name not in known]

    def _last(self, ref: str) -> str:
        """Return the reference at the end of a chain of references."""
        return self.definition.follow({"$ref": ref}, ref)[1] or ref

    # -- types ---------------------------------------------------------------

    def type(
        self, schema: Any, hint: str, way: Way, *, files: bool = False, where: str = ""
    ) -> Type:
        """Return the type for a schema.

        Args:
            schema: The schema, which may be a reference.
            hint: A name, in case it needs a class of its own.
            way: Whether it is sent, received or both.
            files: Whether binary strings are files, as in a multipart body.
            where: The place, for the notes.
        """
        if not isinstance(schema, dict) or not schema:
            return ANY
        # A schema that several places share gets only one name.
        key = (id(schema), way, files)
        # Each schema is a node of its own, so that all who share it need the same.
        node = f"schema {id(schema)}"
        if self._owner is not None:
            self.needs[self._owner].add(node)
        if key not in self._inline:
            owner, self._owner = self._owner, node
            try:
                found = self._make(schema, hint, way, files, where or hint)
            finally:
                self._owner = owner
            self._inline[key] = (schema, found)
        return self._inline[key][1]

    def _make(self, schema: Json, hint: str, way: Way, files: bool, where: str) -> Type:
        """Work out the type for a schema; see `type`."""
        self._count()
        null = _nullable(schema)
        if isinstance(schema.get("$ref"), str):
            rest = {k: v for k, v in schema.items() if k != "$ref"}
            if rest.keys() & {"properties", "allOf", "oneOf", "anyOf"}:
                both = {"allOf": [{"$ref": schema["$ref"]}, rest]}
                return self._make(both, hint, way, files, where)
            found = self._component(schema["$ref"], way, files, where)
            return replace(found, null=found.null or null)
        kind = schema.get("type")
        if isinstance(kind, list):
            kinds = [k for k in kind if k != "null"]
            if len(kinds) > 1 and "enum" not in schema and "const" not in schema:
                parts = [{**schema, "type": k} for k in kinds]
                return self._union(parts, hint, way, null, files, where)
            kind = kinds[0] if len(kinds) == 1 else None
            if kind is None and not kinds:
                return ANY
        if "const" in schema:
            return self._values([schema["const"]], kind, hint, way, null, where)
        if isinstance(schema.get("enum"), list) and schema["enum"]:
            if isinstance(schema, _Tag):
                way = SENT  # one that accepted any text would fit other models
            return self._values(schema["enum"], kind, hint, way, null, where)
        if schema.keys() & {"properties", "allOf"}:
            parts = [p for p in _list(schema, "allOf") if _says_something(p)]
            own = schema.keys() & (_SHAPE - {"allOf", "type"})
            if len(parts) == 1 and not own:
                found = self.type(parts[0], hint, way, files=files, where=where)
                return replace(found, null=found.null or null)
            shape = self.shape(schema)
            if shape.properties or shape.variants:
                return self._object(shape, schema, hint, way, null, where)
            for part in parts:
                found = self.type(part, hint, way, files=files, where=where)
                if found.kind != "any":
                    return replace(found, null=found.null or null)
        for word in ("oneOf", "anyOf"):
            parts = [p for p in _list(schema, word) if not _is_rule(p)]
            if parts:
                refs = [
                    p["$ref"]
                    for p in parts
                    if isinstance(p, dict) and isinstance(p.get("$ref"), str)
                ]
                self._remember_tags(schema, refs)
                return self._union(parts, hint, way, null, files, where)
        if kind is None:
            kind = (
                "array"
                if schema.keys() & {"items", "prefixItems"}
                else "object"
                if schema.keys() & {"additionalProperties", "patternProperties"}
                else None
            )
        return replace(self._plain(schema, kind, hint, way, files, where), null=null)

    def _count(self) -> None:
        """Count a step, so that a small definition cannot keep it busy for ever."""
        self._steps += 1
        if self._steps > _MOST_STEPS:
            raise GenerateError("the models of the definition are too entangled")

    def _plain(
        self, schema: Json, kind: Any, hint: str, way: Way, files: bool, where: str
    ) -> Type:
        """Return the type for one of the basic types of JSON."""
        if kind == "array":
            items = schema.get("items")
            first = schema.get("prefixItems")
            if isinstance(first, list) and first:
                closed = items is False or (
                    isinstance(items, dict) and items == {"not": {}}
                )
                least = schema.get("minItems", 0)
                if closed and type(least) is int and least >= len(first):
                    # Exactly these items, in this order.
                    found = tuple(
                        self.type(
                            part, f"{hint}Item{index}", way, files=files, where=where
                        )
                        for index, part in enumerate(first, 1)
                    )
                    code = f"Tuple[{', '.join(part.optional for part in found)}]"
                    return Type(code, "list", parts=found)
                if not closed and not isinstance(items, dict):
                    # Any items may follow those of prefixItems.
                    return Type("List[Any]", "list", item=ANY)
                parts = [*first, *([items] if isinstance(items, dict) else [])]
                item = self._union(parts, hint, way, False, files, where)
            else:
                name = singular(hint)
                name = name if name != hint else f"{hint}Item"
                item = self.type(items, name, way, files=files, where=where)
            return Type(f"List[{item.optional}]", "list", item=item)
        if kind == "object":
            extra = schema.get("additionalProperties")
            patterns = schema.get("patternProperties")
            several: list[Any] = []
            if isinstance(patterns, dict):
                several += [p for p in patterns.values() if p is not False]
            if extra or not several:
                several.append(extra)
            if len(several) > 1:
                value = self._union(several, f"{hint}Value", way, False, False, where)
            else:
                value = self.type(several[0], f"{hint}Value", way, where=where)
            return Type(f"Dict[str, {value.optional}]", "dict", item=value)
        if kind == "string":
            return self._string(schema, files)
        if kind in ("integer", "number", "boolean"):
            names = {"integer": "int", "number": "float", "boolean": "bool"}
            return Type(names[kind])
        if kind not in (None, "null"):
            self.notes.add("type that does not exist", f"{where}: {kind}")
        return ANY

    def _string(self, schema: Json, files: bool) -> Type:
        """Return the type for a string, by its format."""
        shape = schema.get("format")
        media = schema.get("contentMediaType")
        if files and (shape == "binary" or (media and "contentEncoding" not in schema)):
            return Type("Upload", "file")
        if schema.get("contentEncoding") == "base64":
            shape = "byte"
        if not isinstance(shape, str):
            return STR
        name = self.settings.formats.get(shape) or _FORMATS.get(shape, "str")
        return Type(_CODE.get(name, name))

    def _values(
        self, values: list[Any], kind: Any, hint: str, way: Way, null: bool, where: str
    ) -> Type:
        """Return the type for an enum or a constant."""
        null = null or None in values
        kept: dict[Any, Any] = {}
        for value in values:
            if value is None:
                continue
            if kind == "string" and type(value) in (int, float):
                value = str(value)
            elif kind == "integer" and isinstance(value, str) and value.isdecimal():
                value = int(value)
            if not isinstance(value, (str, int)):
                # Literal knows no floats, lists or objects.
                kinds = {_KINDS.get(type(v).__name__) for v in values if v is not None}
                if "number" in kinds:
                    kinds.discard("integer")
                parts = [
                    self._plain({}, name, hint, way, False, where)
                    for name in sorted(kinds, key=str)
                ]
                return replace(self._join(parts, hint, way), null=null)
            kept.setdefault((type(value), value), value)
        if not kept:
            # Only null is allowed, or nothing at all.
            return Type("None", null=True) if None in values else ANY
        found = self._literal(tuple(kept.values()), hint, way, kind == "number")
        return replace(found, null=null)

    def _literal(
        self, values: tuple[Any, ...], hint: str, way: Way, number: bool = False
    ) -> Type:
        """Return a literal, which accepts new values if it is received.

        Args:
            values: The values.
            hint: A name, if it needs one.
            way: Whether it is sent, received or both.
            number: Whether whole numbers may also arrive as ``1.0``.
        """
        code = f"Literal[{', '.join(map(literal, values))}]"
        closed = Type(code, "literal", values=values)
        kinds = [k for k in (int, str) if any(type(v) is k for v in values)]
        number = number and int in kinds
        if not _reads(way) or not kinds or (len(values) < 2 and not number):
            found = closed
        else:
            others = [Type(k.__name__) for k in kinds]
            if number:
                others.insert(1, Type("float"))
            names = ", ".join([code, *(t.code for t in others)])
            found = Type(f"Union[{names}]", "union", members=(closed, *others))
        if len(values) > _MANY_VALUES:
            found = self._alias(unique(_class_names(hint), self.taken), found)
        return found

    def _alias(self, name: str, tp: Type) -> Type:
        """Give a type a name."""
        self.aliases.append((name, tp.code))
        return replace(tp, code=name, named=True)

    # -- unions --------------------------------------------------------------

    def _union(
        self,
        parts: list[Any],
        hint: str,
        way: Way,
        null: bool,
        files: bool,
        where: str,
    ) -> Type:
        """Return the type for any of several schemas."""
        found: list[Type] = []
        for number, part in enumerate(parts, 1):
            if isinstance(part, dict) and part.get("type") == "null":
                null = True
                continue
            label = _label(part, hint, number)
            member = self.type(part, label, way, files=files, where=where)
            if member.code == "None":
                # Only null, as from {"const": null}.
                null = True
                continue
            null = null or (member.null and member.kind != "any")
            found.append(replace(member, null=False))
        if any(member.kind == "any" for member in found):
            if len(found) > 1:
                self.notes.add("union with a member of any type, now Any", where)
            return ANY
        return replace(self._join(found, hint, way), null=null)

    def _join(self, found: list[Type], hint: str, way: Way) -> Type:
        """Put types into a union, in an order that wirecall can read."""
        if not found:
            return ANY
        if len({member.code for member in found}) == 1:
            return found[0]
        for kind, start in (("list", "List["), ("dict", "Dict[str, ")):
            # A model with optional fields fits any object, so List[A] would accept
            # the items of List[B]. The models have to be compared one by one.
            same = [
                m for m in found if m.kind == kind and m.item and _has_model(m.item)
            ]
            if len({m.code for m in same}) > 1:
                items = [m.item for m in same if m.item]
                one = self._join([replace(i, null=False) for i in items], hint, way)
                one = replace(one, null=any(i.null for i in items))
                whole = Type(f"{start}{one.optional}]", kind, item=one)
                found = [m for m in found if m not in same] + [whole]
        if len(found) == 1:
            return found[0]
        members: list[Type] = []
        for member in found:
            # A name for a union can only stay if nothing in it hides other members.
            models = all(m.kind == "model" for m in member.members)
            inner = member.members if member.members and not models else (member,)
            members += inner
        values: dict[Any, Any] = {}
        for member in members:
            for value in member.values:
                values.setdefault((type(value), value), value)
        rest = {m.code: m for m in members if m.kind != "literal"}
        if values:
            tp = self._literal(tuple(values.values()), hint, way)
            if len(values) > _MANY_VALUES and rest:
                # Its name would be lost, because the union takes it apart.
                name, code = self.aliases.pop()
                self.taken.discard(name)
                tp = replace(tp, code=code, named=False)
            for member in tp.members or (tp,):
                rest.setdefault(member.code, member)
            if not rest.keys() - {m.code for m in tp.members or (tp,)}:
                return tp
        ordered = sorted(rest.values(), key=lambda member: member.rank)
        several = [m for m in ordered if m.kind == "model" or m.members]
        self.best = self.best or len(several) > 1 or any(m.members for m in several)
        if len(ordered) == 1:
            return ordered[0]
        code = f"Union[{', '.join(member.code for member in ordered)}]"
        return Type(code, "union", members=tuple(ordered))

    def join_results(self, found: list[Type], hint: str) -> Type:
        """Put the results of several statuses into one type."""
        if any(member.kind == "any" for member in found):
            return ANY
        null = any(member.null for member in found)
        plain = [replace(member, null=False) for member in found]
        return replace(self._join(plain, hint, RECEIVED), null=null)

    # -- components ----------------------------------------------------------

    def _component(self, ref: str, way: Way, files: bool, where: str) -> Type:
        """Return the type for a reference."""
        schema, last = self.definition.follow({"$ref": ref}, where)
        ref = last or ref
        if not schema:
            return ANY
        if self._owner is not None:
            self.needs[self._owner].add(ref)
        self.ways[ref] = self.ways.get(ref, frozenset()) | way
        if files:
            mark = (f"{ref} with files", way)
            if mark in self._active:
                self.notes.add("recursive type that is not an object, now Any", ref)
                return ANY
            self._active.append(mark)
            try:
                return self.type(schema, pascal(_name_in(ref)), way, files=True)
            finally:
                self._active.pop()
        if self.before is not None and ref not in self.split:
            way = self.before.ways.get(ref, way) | way
        elif self.before is not None and _facing(way) == SENT:
            # One class for what the client sends and what webhooks bring.
            way = (self.before.ways.get(ref, way) & {"in", "hook"}) | way
        key = (ref, way)
        if key not in self._types:
            if key in self._active:
                self.notes.add("recursive type that is not an object, now Any", ref)
                return ANY
            self._active.append(key)
            owner, place = self._owner, self._place
            self._owner = ref
            self._place = (self.order.get(ref, len(self.order)), 0)
            try:
                self._types[key] = self._named(ref, schema, way)
            finally:
                self._active.pop()
                self._owner, self._place = owner, place
        return self._types[key]

    def _name_of(self, ref: str, way: Way) -> str:
        """Return the name of a component."""
        if ref not in self.names:
            # It is in another file, or in an unusual place of this one.
            name = pascal(_name_in(ref))
            self.names[ref] = unique(_class_names(name), self.taken)
        name = self.names[ref]
        if ref in self.split and _facing(way) == SENT:
            key = f"{ref} input"
            if key not in self.names:
                self.names[key] = unique([f"{name}Input"], self.taken)
            return self.names[key]
        return name

    def _named(self, ref: str, schema: Json, way: Way) -> Type:
        """Return the type of a component, with its name if it needs one."""
        name = self._name_of(ref, way)
        if self._is_object(schema):
            shape = self.shape(schema)
            null = _nullable(schema)
            if shape.variants:
                return self._object(shape, schema, name, way, null, ref, ref=ref)
            tp = self._class(name, shape, schema, way, ref)
            children = self.children.get(ref, [])
            if not children:
                return replace(tp, null=null)
            self._remember_tags(schema, children)
            found = [self._component(child, way, False, ref) for child in children]
            # Any other value of the tag gives the base model.
            whole = self._join([*found, tp], name, way)
            alias = unique([f"Any{name}", f"Any{name}Type"], self.taken)
            return replace(self._alias(alias, whole), null=null)
        # The name belongs to the component, also if something inside wants it.
        found_type = self._make(schema, f"{name}Option", way, False, ref)
        if found_type.named or len(found_type.members) + len(found_type.values) < 2:
            return found_type
        return self._alias(name, found_type)

    # -- objects -------------------------------------------------------------

    def _is_object(self, schema: Json) -> bool:
        """Tell whether a component becomes a class of its own."""
        if "enum" in schema or "const" in schema or "$ref" in schema:
            return False
        if not schema.keys() & {"properties", "allOf"}:
            return False
        parts = [part for part in _list(schema, "allOf") if _says_something(part)]
        if len(parts) == 1 and not schema.keys() & (_SHAPE - {"allOf", "type"}):
            return False  # only another name for that part
        shape = self.shape(schema)
        return bool(shape.properties or shape.variants)

    def shape(
        self, schema: Any, seen: tuple[str, ...] = (), tagged: bool = False
    ) -> Shape:
        """Put the properties of an object and all its parts together.

        Args:
            schema: The schema.
            seen: The references that led here.
            tagged: Whether it is a member of a union, so that its discriminator has
                only its own values. A part of another model may have more.
        """
        self._count()
        shape = Shape()
        if isinstance(schema, dict) and isinstance(schema.get("$ref"), str):
            ref = schema["$ref"]
            if ref in seen:
                self.notes.add("model that contains itself with allOf", ref)
                self._circles += 1
                return shape
            target, last = self.definition.follow(schema, ref)
            known = self._shapes.get(ref)
            if known is None:
                circles = self._circles
                known = self.shape(target, (*seen, ref))
                if circles == self._circles:
                    # Inside a circle, it depends on the way that led here.
                    self._shapes[ref] = known
            shape = known
            shape.label = pascal((last or ref).rpartition("/")[2])
            shape = Shape(
                dict(shape.properties),
                dict(shape.required),
                list(shape.variants),
                shape.label,
                shape.extra,
                shape.open,
                set(shape.loose),
            )
            if tagged:
                self._tag(shape, last or ref)
            schema = {k: v for k, v in schema.items() if k != "$ref"}
        if not isinstance(schema, dict):
            return shape
        for part in _list(schema, "allOf"):
            shape.add(self.shape(part, seen))
        own = schema.get("properties")
        required = schema.get("required")
        patterns = schema.get("patternProperties")
        others = [schema.get("additionalProperties")]
        others += patterns.values() if isinstance(patterns, dict) else []
        shape.extra = shape.extra or any(map(_says_something, others))
        shape.open = shape.open or any(other is True or other == {} for other in others)
        shape.add(
            Shape(
                dict(own) if isinstance(own, dict) else {},
                {name: None for name in required if isinstance(name, str)}
                if isinstance(required, list)
                else {},
            )
        )
        shape.add_alternatives([self.shape(p, seen) for p in _list(schema, "anyOf")])
        members = _list(schema, "oneOf")
        refs = [p["$ref"] for p in members if isinstance(p, dict) and (
            isinstance(p.get("$ref"), str)
        )]  # fmt: skip
        self._remember_tags(schema, refs)
        variants = [self.shape(part, seen, True) for part in members]
        for variant, part in zip(variants, members, strict=True):
            variant.label = _title(part) or variant.label
            if isinstance(part, dict) and part.get("$ref") in refs:
                # The property may belong to the object around the variants.
                self._tag(variant, self._last(part["$ref"]), shape.properties)
        full = [v for v in variants if v.properties or v.variants]
        if len(full) > 1 and not shape.variants:
            shape.variants = full
        else:
            shape.add_alternatives(variants)
        return shape

    def _tag(self, shape: Shape, ref: str, around: Optional[Json] = None) -> None:
        """Limit the discriminators of a model to its own values."""
        for name, values in self.tags.get(ref, {}).items():
            if around and name in around:
                shape.properties.setdefault(name, around[name])
            if name in shape.properties:
                shape.properties[name] = self._tagged(shape.properties[name], values)

    def _tagged(self, schema: Any, values: list[str]) -> Any:
        """Limit the property of a discriminator to the values of one model."""
        target, _ = self.definition.follow(schema)
        own = [target["const"]] if "const" in target else _list(target, "enum", Any)
        if own:
            values = [v for v in own if v in values] or own
        note = target.get("description")
        return _Tag({"enum": values, **({"description": note} if note else {})})

    def _object(
        self,
        shape: Shape,
        schema: Json,
        hint: str,
        way: Way,
        null: bool,
        where: str,
        ref: Optional[str] = None,
    ) -> Type:
        """Return one class, or a union with a class for each variant."""
        if not shape.variants:
            name = hint if ref else unique(_class_names(hint), self.taken)
            return replace(self._class(name, shape, schema, way, ref), null=null)
        found = []
        for number, variant in enumerate(shape.variants, 1):
            whole = Shape(
                dict(shape.properties), dict(shape.required), extra=shape.extra
            )
            whole.add(variant)
            label = f"{hint}{variant.label or number}"
            found.append(self._object(whole, schema, label, way, False, where))
        joined = self._join(found, hint, way)
        return replace(self._alias(hint, joined) if ref else joined, null=null)

    def _class(
        self, name: str, shape: Shape, schema: Json, way: Way, ref: Optional[str]
    ) -> Type:
        """Plan a dataclass. Its fields come later, so that it can contain itself."""
        if ref is not None:
            self._tag(shape, ref)
        if shape.extra:
            self.notes.add("keys that the model does not name, left out", name)
        number, step = self._place
        self._place = (number, step + 1)
        place = (number, step) if ref is None else (number, -1)
        text = schema.get("description") or schema.get("title") or ""
        key = self.keys.get(ref, "") if ref else ""
        owner = ref or self._owner
        self._waiting.append(_Class(name, shape, way, owner, key, text, place))
        return Type(name, "model")

    def finish(self) -> None:
        """Work out the fields of all the planned classes."""
        index = 0
        while index < len(self._waiting):
            item = self._waiting[index]
            index += 1
            self._owner = item.ref
            number, step = item.place
            self._place = (number, 1000 * (step + 2)) if number < 10**9 else item.place
            self.classes.append((item.place, item.name, self._render(item)))
        self._waiting.clear()
        self._owner = None

    def only_sent(self, ref: Optional[str]) -> bool:
        """Tell whether the class for a schema that is sent has no ``readOnly`` fields.

        A class that is also received keeps them, unless it became two.
        """
        if ref is None or ref in self.split:
            return True
        if self.before is None:
            return False
        return _facing(self.before.ways.get(ref, SENT)) == SENT

    def _one_way(self, schema: Any) -> Optional[Way]:
        """Return the only direction of a property, if it has one."""
        for node in (schema, self.definition.follow(schema)[0]):
            if not isinstance(node, dict):
                continue
            if node.get("readOnly") is True and node.get("writeOnly") is not True:
                return RECEIVED
            if node.get("writeOnly") is True and node.get("readOnly") is not True:
                return SENT
        return None

    def _render(self, item: _Class) -> str:
        """Write a dataclass."""
        taken: set[str] = set()
        lines, entries = [], []
        sends, reads = "in" in item.way, _reads(item.way)
        names = (item.name, item.key)
        if sends:
            self.note_unknown(item.shape, item.name)
        for wire, schema in item.shape.properties.items():
            must = wire in item.shape.required
            only = self._one_way(schema)
            if only is not None and not _facing(item.way) & only:
                continue
            if only is not None and must and item.ref is not None:
                self.one_way.add(item.ref)
            if self.settings.may_miss(names, wire) or (self.settings.lenient and reads):
                must = False
            name = self.field_name(wire, taken)
            where = f"{item.name}.{wire}"
            tp = self.type(schema, item.name + pascal(wire), item.way, where=where)
            code, default = tp.optional, ""
            if not must:
                if sends and tp.null:
                    code = tp.unsettable
                    default = " = UNSET"
                else:
                    code, default = tp.maybe(), " = None"
            elif sends and len(tp.values) == 1 and not tp.null:
                default = f" = {literal(tp.values[0])}"
            if self.wire(name) != wire:
                code = f"Annotated[{code}, JsonName({literal(wire)})]"
            lines.append(wrap(f"{name}: {code}{default}", 4))
            if self.settings.descriptions and isinstance(schema, dict):
                entries.append((name, self.describe(schema, name)))
        summary = sentence(item.description) or f"{' '.join(words(item.name))}."
        doc = docstring(summary, 4, entries=entries, title="Attributes")
        fields = "\n" + "\n".join(lines) + "\n" if lines else ""
        return f"@dataclass(kw_only=True)\nclass {item.name}:\n{doc}{fields}"

    def note_extra(self, shape: Shape, where: str) -> None:
        """Note that a body may have other keys, which cannot be sent."""
        if shape.extra or shape.open:
            self.notes.add("keys that the model does not name, left out", where)

    def note_unknown(self, shape: Shape, where: str) -> None:
        """Note the fields that have to be sent, but that nothing describes."""
        for name in shape.required:
            if name not in shape.properties:
                what = "required field that is not described, left out"
                self.notes.add(what, f"{where}.{name}")

    def describe(self, schema: Any, name: str = "") -> str:
        """Return one sentence about a parameter or a field, if it says anything."""
        if not isinstance(schema, dict):
            return ""
        text = schema.get("description")
        if not text and "$ref" not in schema:
            text = schema.get("title")
        text = sentence(text)
        if name and "".join(words(text)).lower() == "".join(words(name)).lower():
            text = ""
        if schema.get("deprecated") is True:
            text = f"Deprecated. {text}".strip()
        default = schema.get("default")
        if isinstance(default, (str, int, float)) and default != "":
            shown = first_paragraph(json.dumps(default, ensure_ascii=False))
            if len(shown) < 60:
                text = f"{text} Default: {shown}.".strip()
        return text

    # -- output --------------------------------------------------------------

    def render(self) -> str:
        """Return the code of all models, then the names for unions and enums."""
        parts = [code for _, _, code in sorted(self.classes, key=lambda c: c[:2])]
        names = {name: code for name, code in self.aliases}
        lines = [wrap(f"{name} = {names[name]}") for name in _ordered(names)]
        if lines:
            parts.append("\n".join(lines) + "\n")
        return "\n\n".join(parts)

    def defined(self) -> set[str]:
        """Return the names that ``models.py`` has."""
        return {name for _, name, _ in self.classes} | {n for n, _ in self.aliases}


def _ordered(aliases: dict[str, str]) -> Iterator[str]:
    """Yield the names so that each one comes after those that it uses."""
    import re

    done: set[str] = set()

    def visit(name: str) -> Iterator[str]:
        if name in done:
            return
        done.add(name)
        code = re.sub(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"", "", aliases[name])
        for other in re.findall(r"\w+", code):
            if other in aliases:
                yield from visit(other)
        yield name

    for name in sorted(aliases):
        yield from visit(name)


def _class_names(name: str) -> list[str]:
    """Return what to call a class, the best first."""
    return [name, f"{name}Model"]


def _title(schema: Any) -> str:
    """Return the title of a schema as the end of a class name."""
    title = schema.get("title") if isinstance(schema, dict) else None
    if not isinstance(title, str) or not words(title) or len(title) > 40:
        return ""
    return pascal(title).removeprefix("Model") or ""


def _label(schema: Any, hint: str, number: int) -> str:
    """Return a name for a member of a union."""
    title = _title(schema)
    if title:
        return title if title.startswith(hint) else f"{hint}{title}"
    return f"{hint}{number}"


def _list(schema: Json, key: str, kind: Any = (dict, bool)) -> list[Any]:
    """Return the value of a key if it is a list, else an empty one."""
    value = schema.get(key)
    if not isinstance(value, list):
        return []
    return value if kind is Any else [item for item in value if isinstance(item, kind)]


def _tag_of(schema: Any) -> Optional[str]:
    """Return the property of a discriminator."""
    found = schema.get("discriminator") if isinstance(schema, dict) else None
    name = found.get("propertyName") if isinstance(found, dict) else None
    return name if isinstance(name, str) else None


def _name_in(ref: str) -> str:
    """Return the name of a schema in a reference, or that of its file."""
    file, _, pointer = ref.partition("#")
    if pointer.strip("/"):
        name = pointer.rpartition("/")[2]
        return name.replace("~1", "/").replace("~0", "~")
    return PurePosixPath(file).stem or ref


def _is_rule(schema: Any) -> bool:
    """Tell whether a member of a union only limits the values, and has no type."""
    if schema is False:
        return True
    return isinstance(schema, dict) and bool(schema) and not _says_something(schema)


def _says_something(schema: Any) -> bool:
    """Tell whether a schema is more than a rule such as ``required``."""
    return isinstance(schema, dict) and bool(schema.keys() & _SHAPE)
