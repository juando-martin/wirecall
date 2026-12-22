# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Typed XML bodies, with the parser of the standard library."""

from __future__ import annotations

import base64
import codecs
import collections.abc as cabc
import copy
import datetime
import email.utils
import enum
import math
import re
import typing
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, Optional, TypeVar, Union, overload
from xml.etree.ElementTree import Element, ParseError, QName, TreeBuilder, XMLParser

from ._converter import (
    SCALAR_TYPES,
    ConverterProtocol,
    StructureError,
    _is_hook_for,
    _read_scalar,
    make_instance,
)
from ._errors import DecodeError, WirecallError
from ._fields import Field, Model, _declarer, build_model, is_pydantic
from ._jsonobject import JsonObject
from ._markers import BodyParam, ParamInfo, RequestBuilder
from ._messages import Response
from ._readers import BaseReader, ReadContext
from ._sentinels import UNSET, Unset
from ._types import (
    MAPPINGS,
    SEQUENCES,
    NoneType,
    allows_none,
    is_union,
    members,
    metadata,
    strip,
    type_name,
    unalias,
)

C = TypeVar("C")
T = TypeVar("T")

XML_ACCEPT = "application/xml, text/xml;q=0.9, */*;q=0.1"
_XML = "http://www.w3.org/XML/1998/namespace"
_XSI = "http://www.w3.org/2001/XMLSchema-instance"
_XMLNS = "http://www.w3.org/2000/xmlns/"
#: What XML 1.0 allows in a name, without the colon.
_START = (
    "A-Z_a-z\xc0-\xd6\xd8-\xf6\xf8-\u02ff\u0370-\u037d\u037f-\u1fff\u200c\u200d"
    "\u2070-\u218f\u2c00-\u2fef\u3001-\ud7ff\uf900-\ufdcf\ufdf0-\ufffd"
    "\U00010000-\U000effff"
)
_NAME = re.compile(f"[{_START}][{_START}\\-.0-9\xb7\u0300-\u036f\u203f\u2040]*")
_ILLEGAL = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_BOMS = (
    (codecs.BOM_UTF8, "utf-8-sig"),
    # Before UTF-16, whose mark is the start of this one.
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)


# -- markers ------------------------------------------------------------------


def _check_name(name: str) -> None:
    """Raise if a name cannot be that of an element or an attribute."""
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise TypeError(f"{name!r} is not an XML name; give the namespace with ns")


def _check_attribute(name: str) -> None:
    """Raise if a name cannot be that of an attribute."""
    _check_name(name)
    if name == "xmlns":
        raise TypeError("xmlns is not an attribute; give the namespace with ns")


def _check_ns(ns: Optional[str]) -> None:
    """Raise if a namespace is not text that can be written."""
    if ns is not None and (not isinstance(ns, str) or _ILLEGAL.search(ns)):
        raise TypeError(f"{ns!r} is not the URI of a namespace")
    if ns == _XMLNS:
        raise TypeError(f"the namespace {ns!r} is reserved")


@dataclass(frozen=True)
class XmlElement:
    """Says which child element holds a field.

    Attributes:
        name: Its name, without a prefix. By default, the name that the converter
            gives to the field.
        ns: The URI of its namespace, ``""`` for none or ``"*"`` to accept any when
            reading. By default, the namespace of the class.
        inside: The name of an element around it, or around all the items of a list.
            It has the namespace of the class.
    """

    name: Optional[str] = None
    ns: Optional[str] = None
    inside: Optional[str] = None

    def __post_init__(self) -> None:
        for name in (self.name, self.inside):
            if name is not None:
                _check_name(name)
        _check_ns(self.ns)


@dataclass(frozen=True)
class XmlAttribute:
    """Says that a field is an attribute.

    Attributes:
        name: Its name, without a prefix. By default, the name that the converter
            gives to the field.
        ns: The URI of its namespace, which attributes seldom have.
    """

    name: Optional[str] = None
    ns: str = ""

    def __post_init__(self) -> None:
        if self.name is not None:
            _check_attribute(self.name)
        if self.ns is None:
            raise TypeError("an attribute without a namespace has ns=''")
        _check_ns(self.ns)


@dataclass(frozen=True)
class XmlText:
    """Says that a field is the text of the element."""


@dataclass(frozen=True)
class XmlFlag:
    """Says that a ``bool`` tells whether an empty element is there.

    Attributes:
        name: Its name; see `XmlElement`.
        ns: The URI of its namespace; see `XmlElement`.
    """

    name: Optional[str] = None
    ns: Optional[str] = None

    def __post_init__(self) -> None:
        if self.name is not None:
            _check_name(self.name)
        _check_ns(self.ns)


@dataclass(frozen=True)
class XmlRest:
    """Says that a list of elements holds what no other field takes."""


_MARKERS = (XmlElement, XmlAttribute, XmlText, XmlFlag, XmlRest)


@dataclass(frozen=True)
class _Name:
    """The name that `xml_model` gives to a class."""

    name: str
    ns: Optional[str]


def xml_model(name: str, ns: Optional[str] = None) -> Callable[[type[C]], type[C]]:
    """Name the element of a class, and the namespace of its fields.

    Args:
        name: The name of the element, without a prefix.
        ns: The URI of its namespace. ``"*"`` accepts any when reading, and then the
            class cannot be sent.

    Returns:
        A decorator that returns the same class.
    """
    _check_name(name)
    _check_ns(ns)

    def decorate(cls: type[C]) -> type[C]:
        cls._wirecall_xml = _Name(name, ns)  # type: ignore[attr-defined]
        return cls

    return decorate


@dataclass(frozen=True)
class XmlBody(BodyParam):
    """Sends or reads a body as XML.

    Attributes:
        content_type: The media type to send, if it is not ``application/xml``.
    """

    _wirecall_whole = True

    def check(self, param: ParamInfo, converter: ConverterProtocol) -> None:
        """Check that the type can be sent."""
        if self.embed or self.name is not None:
            raise TypeError(
                f"the body parameter {param.name!r} is XML, so it cannot be a key of "
                f"a JSON object"
            )
        mapper_of(converter).check(param.type, reading=False)

    def apply(self, request: RequestBuilder, value: Any) -> None:
        """Set the body."""
        if value is None or value is UNSET:
            return
        data = mapper_of(request.converter).dump(value, request.param.type)
        request.set_raw(data, self.content_type or "application/xml")

    def _wirecall_reader(self, tp: Any) -> BaseReader:
        """Return the reader of a result with this marker."""
        return XmlReader(tp)


Xml = Annotated[T, XmlBody()]
"""Sends or reads a body as XML, as in ``-> Xml[Buckets]``."""


class XmlReader(BaseReader):
    """Reads XML with the markers of the models."""

    accept = XML_ACCEPT

    def __init__(self, tp: Any) -> None:
        super().__init__(allows_none(tp))
        self.type = tp

    def check(self, converter: ConverterProtocol) -> None:
        """Check that the type can be read."""
        mapper_of(converter).check(self.type, reading=True)

    def read(self, response: Response, context: ReadContext) -> Any:
        """Return the value that the XML body stands for."""
        body, name = response.content, type_name(strip(self.type))
        if not body.strip():
            if self.optional:
                return None
            raise DecodeError(
                f"{context.label()}: expected {name}, but the body is empty", response
            )
        try:
            root = parse_xml(body, response._declared_charset())
        except ValueError as error:
            raise DecodeError(
                f"{context.label()}: the body is not usable XML: {error}", response
            ) from error
        try:
            return mapper_of(context.converter).load(root, self.type)
        except StructureError as error:
            raise DecodeError(
                f"{context.label()}: {name}{error.path}: {error.reason}", response
            ) from error
        except WirecallError:
            raise
        except Exception as error:
            raise DecodeError(
                f"{context.label()}: {name}: {type(error).__name__}: {error}", response
            ) from error


# -- text and trees -----------------------------------------------------------


class _Builder(TreeBuilder):
    """Builds a tree, but refuses a document type, which could define entities."""

    def doctype(self, name: str, pubid: Any, system: Any) -> None:
        """Raise an error, whatever the document type says."""
        raise ValueError("it has a document type, which is not accepted")


def parse_xml(body: Union[bytes, str], charset: Optional[str] = None) -> Element:
    """Parse a document.

    Args:
        body: The document.
        charset: The charset of the Content-Type header, if it has one. It counts more
            than the declaration, and a byte order mark more than both.

    Raises:
        ValueError: It is not XML, or has a document type.
    """
    parser = XMLParser(target=_Builder())
    try:
        if isinstance(body, bytes):
            marks = (name for mark, name in _BOMS if body.startswith(mark))
            chosen = next(marks, charset)
            if chosen is not None:
                body = body.decode(chosen)
        parser.feed(body)
        root = parser.close()
    except (ParseError, LookupError) as error:
        raise ValueError(str(error)) from error
    return root


def _is_nil(element: Element) -> bool:
    """Tell whether an element says that it stands for nothing."""
    return element.get(f"{{{_XSI}}}nil", "").strip() in ("true", "1")


def _is_plain(tp: Any) -> bool:
    """Tell whether every text is a value of a type, white space included."""
    text = isinstance(tp, type) and issubclass(tp, str)
    return text and not issubclass(tp, enum.Enum)


def _known_values(tp: Any) -> tuple[Any, ...]:
    """Return the only values of a type, if it is an enum or a ``Literal``."""
    if isinstance(tp, type) and issubclass(tp, enum.Enum):
        return tuple(tp)
    return typing.get_args(tp) if typing.get_origin(tp) is Literal else ()


def _split(tag: Any) -> tuple[str, str]:
    """Return the namespace and the name in ``{uri}name``."""
    text: Any = tag.text if isinstance(tag, QName) else tag
    if not isinstance(text, str):
        raise TypeError(f"{text!r} is not the name of an element or an attribute")
    ns, _, name = text[1:].rpartition("}") if text[:1] == "{" else ("", "", text)
    if not _NAME.fullmatch(name) or _ILLEGAL.search(ns):
        raise ValueError(f"{text!r} is not an XML name")
    if ns == "*":
        raise ValueError(f"{name!r} has the namespace '*', so it can only be read")
    if ns == _XMLNS:
        raise ValueError(f"the namespace {ns!r} is reserved")
    return ns, name


def _join(ns: str, name: str) -> str:
    """Return a name as the parser writes it."""
    return f"{{{ns}}}{name}" if ns else name


def _escape(value: Any, attribute: bool = False) -> str:
    """Write text so that it is read back the same."""
    if not isinstance(value, str):
        raise TypeError(f"an element holds {type(value).__name__}, not text")
    wrong = _ILLEGAL.search(value)
    if wrong:
        raise ValueError(f"XML cannot hold the character {wrong[0]!r}")
    text = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = text.replace("\r", "&#13;")
    if attribute:
        text = text.replace('"', "&quot;").replace("\n", "&#10;")
        text = text.replace("\t", "&#9;")
    return text


def write_xml(root: Element) -> bytes:
    """Write a tree, with the namespace of the root as the default one.

    Raises:
        ValueError: A name or a character cannot be in XML.
    """
    default = _split(root.tag)[0]
    if default == _XML:  # it cannot be the default one
        default = ""
    prefixes = {_XML: "xml"}

    def prefix(ns: str) -> str:
        if ns not in prefixes:
            prefixes[ns] = "xsi" if ns == _XSI else f"ns{len(prefixes)}"
        return prefixes[ns]

    def write(element: Element, current: str) -> Iterator[str]:
        """Yield an element, inside one with a certain default namespace."""
        if callable(element.tag):  # a comment or a processing instruction
            return
        ns, name = _split(element.tag)
        extra = ""
        if ns in ("", default):
            if ns != current:
                extra, current = f' xmlns="{_escape(ns, True)}"', ns
        else:
            name = f"{prefix(ns)}:{name}"
        for key, value in element.items():
            key_ns, key = _split(key)
            if key == "xmlns":
                raise ValueError("xmlns is not an attribute; put the URI into the tag")
            key = f"{prefix(key_ns)}:{key}" if key_ns else key
            extra += f' {key}="{_escape(value, True)}"'
        if not element.text and not len(element):
            yield f"<{name}{extra}/>"
            return
        yield f"<{name}{extra}>{_escape(element.text or '')}"
        for child in element:
            yield from write(child, current)
            yield _escape(child.tail or "")
        yield f"</{name}>"

    # The prefixes are known only at the end, and belong into the first tag.
    pieces = list(write(root, ""))
    declared = "".join(
        f' xmlns:{name}="{_escape(ns, True)}"'
        for ns, name in prefixes.items()
        if ns != _XML
    )
    start = re.match(r"<[^\s/>]+", pieces[0])
    end = start.end() if start else 0
    pieces[0] = pieces[0][:end] + declared + pieces[0][end:]
    head = '<?xml version="1.0" encoding="UTF-8"?>\n'
    return (head + "".join(pieces)).encode("utf-8")


# -- the mapping of a class ---------------------------------------------------

_Kind = Literal["element", "attribute", "text", "flag", "rest"]
_Key = tuple[str, str]


@dataclass(frozen=True)
class _Choice:
    """An element that a field takes, and the type that it is read as."""

    ns: str
    name: str
    type: Any


@dataclass(frozen=True)
class _Slot:
    """How one field appears in XML.

    Attributes:
        field: The field.
        kind: What holds it.
        choices: The elements that hold it. A union of models has several.
        inside: The element around them.
        many: The class of the list, if it is one.
        optional: Whether it can be ``None``.
    """

    field: Field
    kind: _Kind
    choices: tuple[_Choice, ...] = ()
    inside: Optional[_Key] = None
    many: Any = None
    optional: bool = False


@dataclass
class _Map:
    """How a class appears in XML, inside a certain namespace.

    Attributes:
        model: Its fields.
        slots: How each one appears, in order.
        places: The slot and the choice for each element, by the element around it,
            which is ``None`` for the children themselves.
    """

    model: Model
    slots: list[_Slot]
    places: dict[Optional[_Key], dict[_Key, tuple[_Slot, _Choice]]] = field(
        default_factory=dict
    )


def _find(table: Mapping[_Key, Any], tag: str) -> Any:
    """Return what a table has for an element, whose namespace may not matter."""
    ns, _, name = tag[1:].rpartition("}") if tag[:1] == "{" else ("", "", tag)
    return table.get((ns, name)) or table.get(("*", name))


def _clash(one: _Key, other: _Key) -> bool:
    """Tell whether one element could have both names."""
    return one[1] == other[1] and (one[0] == other[0] or "*" in (one[0], other[0]))


def _xml_name(tp: Any) -> Optional[_Name]:
    """Return what `xml_model` says about a class or an alias such as ``Page[Pet]``."""
    return getattr(typing.get_origin(tp) or tp, "_wirecall_xml", None)


def _marker(tp: Any) -> Any:
    """Return the marker of a field, also from inside ``Optional``.

    Raises:
        TypeError: It has several.
    """
    found: list[Any] = []

    def look(tp: Any) -> None:
        while typing.get_origin(tp := unalias(tp)) is Annotated:
            found.extend(m for m in metadata(tp) if isinstance(m, _MARKERS))
            tp = typing.get_args(tp)[0]
        if is_union(tp):
            for part in typing.get_args(tp):
                look(part)

    look(tp)
    if len(found) > 1:
        raise TypeError("it has several markers for XML")
    return found[0] if found else None


def mapper_of(converter: ConverterProtocol) -> Mapper:
    """Return the mapper that belongs to a converter."""
    mapper = getattr(converter, "_wirecall_xml", None)
    # A copy of a converter also has the mapper of the original.
    if mapper is None or mapper.converter is not converter:
        mapper = Mapper(converter)
        try:
            converter._wirecall_xml = mapper  # type: ignore[attr-defined]
        except AttributeError:
            pass  # it has __slots__
    return typing.cast(Mapper, mapper)


class Mapper:
    """Reads and writes models as XML.

    Args:
        converter: Gives the names of fields and the hooks of values.
    """

    def __init__(self, converter: ConverterProtocol) -> None:
        self.converter = converter
        self._maps: dict[tuple[Any, str], _Map] = {}

    # -- the types ------------------------------------------------------------

    def _hook(self, tp: Any, reading: bool) -> Any:
        """Return the hook of the converter for a class, if it has one."""
        name = "_structure_hooks" if reading else "_unstructure_hooks"
        origin = typing.get_origin(tp) or tp
        return _is_hook_for(origin, getattr(self.converter, name, {}))

    def _is_text(self, tp: Any) -> bool:
        """Tell whether a type is written as text."""
        if self._hook(tp, True) or self._hook(tp, False):
            return True
        if typing.get_origin(tp) is Literal:
            return True
        return isinstance(tp, type) and issubclass(tp, SCALAR_TYPES)

    def _check_model(self, tp: Any) -> None:
        """Raise if a type is not a class with fields."""
        origin = typing.get_origin(tp) or tp
        name = type_name(tp)
        if isinstance(tp, TypeVar):
            raise TypeError(f"the type variable {tp} is not filled in")
        if is_union(tp):
            raise TypeError(
                f"{name} is a union, which XML can have only of classes with "
                f"different names, given by xml_model"
            )
        if origin in SEQUENCES:
            raise TypeError(
                f"{name} cannot be here; put the list in a field of a model"
            )
        if (
            not isinstance(origin, type)
            or origin in MAPPINGS
            or origin in (object, NoneType, Unset, JsonObject)
            or is_pydantic(origin)
            or typing.is_typeddict(origin)
            or hasattr(origin, "_fields")
            or hasattr(origin, "__attrs_attrs__")
            or origin.__module__ in ("builtins", "io", "collections.abc", "typing")
        ):
            raise TypeError(
                f"{name} cannot be XML; use a dataclass, a class with annotated "
                f"attributes, xml.etree.ElementTree.Element or a hook"
            )

    def _choices(self, options: list[Any], ns: str) -> tuple[_Choice, ...]:
        """Return the elements of a union of models, named by their classes."""
        found = []
        for option in options:
            name = _xml_name(option)
            if name is None or self._is_text(option):
                self._check_model(Union[tuple(options)])
                raise TypeError(f"{type_name(option)} needs a name from xml_model")
            found.append(_Choice(ns if name.ns is None else name.ns, name.name, option))
        for index, one in enumerate(found):
            for other in found[:index]:
                if _clash((one.ns, one.name), (other.ns, other.name)):
                    raise TypeError(
                        f"{type_name(other.type)} and {type_name(one.type)} have the "
                        f"same XML name"
                    )
        return tuple(found)

    def _slot(self, item: Field, marker: Any, ns: str) -> _Slot:
        """Work out how a field appears, in a class with a namespace."""
        options = [strip(m) for m in members(item.type)]
        optional = any(m in (None, NoneType) for m in options)
        options = [m for m in options if m not in (None, NoneType, Unset)]
        if not options:
            raise TypeError("a field cannot always be None")
        name = getattr(marker, "name", None) or self.converter.wire_name(item.name)
        whole = options[0] if len(options) == 1 else None
        if isinstance(marker, (XmlText, XmlAttribute)):
            if whole is None or not self._is_text(whole):
                raise TypeError("text and attributes need one simple type")
            if isinstance(marker, XmlText):
                choice = _Choice("", "", whole)
                return _Slot(item, "text", (choice,), optional=optional)
            _check_attribute(name)
            choice = _Choice(marker.ns, name, whole)
            return _Slot(item, "attribute", (choice,), optional=optional)
        many = None
        if whole in SEQUENCES or typing.get_origin(whole) in SEQUENCES:
            many = typing.get_origin(whole) or whole
            args = [a for a in typing.get_args(whole) if a is not Ellipsis]
            if len(args) != 1 or (many is tuple and len(typing.get_args(whole)) != 2):
                raise TypeError(f"{type_name(whole)} needs the type of its items")
            if _marker(args[0]) is not None:
                raise TypeError("the marker belongs around the list, not its items")
            options = [strip(m) for m in members(args[0])]
            if any(m in (None, NoneType, Unset) for m in options):
                raise TypeError("the items of an XML list cannot be None")
        if isinstance(marker, XmlRest):
            if many is None or options != [Element]:
                raise TypeError("XmlRest needs a list of xml.etree.ElementTree.Element")
            return _Slot(item, "rest", many=many)
        own = getattr(marker, "ns", None)
        own = ns if own is None else own
        inside = getattr(marker, "inside", None)
        around = (ns, inside) if inside else None
        if isinstance(marker, XmlFlag):
            if options != [bool] or many or optional:
                raise TypeError("XmlFlag needs a bool")
            _check_name(name)
            return _Slot(item, "flag", (_Choice(own, name, bool),))
        if len(options) > 1:
            if marker is not None and (marker.name or marker.ns is not None):
                raise TypeError("a union has the names of its classes, not another one")
            choices = self._choices(options, ns)
        else:
            _check_name(name)
            choices = (_Choice(own, name, options[0]),)
        return _Slot(item, "element", choices, around, many, optional)

    def _map(self, tp: Any, around: str) -> _Map:
        """Return how a class appears inside a namespace, worked out only once."""
        found = self._maps.get((tp, around))
        if found is not None:
            return found
        self._check_model(tp)
        model = build_model(tp, self.converter.wire_name)
        result = _Map(model, [])
        taken: dict[Any, str] = {}
        for item in model.fields:
            named = _xml_name(_declarer(model.cls, item.name)) or _xml_name(model.cls)
            ns = around if named is None or named.ns is None else named.ns
            try:
                slot = self._slot(item, _marker(item.type), ns)
                self._place(result, slot, taken)
            except TypeError as error:
                raise TypeError(f"{type_name(tp)}.{item.name}: {error}") from None
            result.slots.append(slot)
        self._maps[tp, around] = result
        return result

    @staticmethod
    def _place(result: _Map, slot: _Slot, taken: dict[Any, str]) -> None:
        """Enter a slot in the tables, and raise if another one is in its place."""

        def take(place: Any, key: _Key, owner: str) -> None:
            for (other_place, other), other_owner in taken.items():
                if place == other_place and _clash(key, other) and owner != other_owner:
                    raise TypeError(f"it takes the same XML as {other_owner}")
            taken[place, key] = owner

        name = slot.field.name
        if slot.kind in ("text", "rest"):
            take(slot.kind, ("", ""), name)
        for choice in slot.choices if slot.kind != "text" else ():
            key = choice.ns, choice.name
            if slot.kind == "attribute":
                take("attribute", key, name)
                continue
            take(slot.inside, key, name)
            if slot.inside:
                take(None, slot.inside, f"the element {_join(*slot.inside)!r}")
            result.places.setdefault(slot.inside, {})[key] = slot, choice

    # -- checks ---------------------------------------------------------------

    def check(self, tp: Any, *, reading: bool) -> None:
        """Check that a type can be the whole body.

        Raises:
            TypeError: It cannot be read, or sent.
        """
        seen: set[tuple[Any, str]] = set()
        for choice in self._roots(tp):
            self._check(choice, seen, reading)

    def _check(self, choice: _Choice, seen: set[Any], reading: bool) -> None:
        """Check an element, and everything inside."""
        tp, ns = choice.type, choice.ns
        if tp is Element:
            return
        if not reading and ns == "*":
            raise TypeError(
                f"{choice.name!r} has the namespace '*', so it can only be read"
            )
        if self._is_text(tp):
            hooked = self._hook(tp, not reading) and not self._hook(tp, reading)
            simple = isinstance(tp, type) and issubclass(tp, SCALAR_TYPES)
            if hooked and not simple:
                verb = "structure" if reading else "unstructure"
                raise TypeError(f"{type_name(tp)} needs a hook to {verb} it too")
            return
        if (tp, ns) in seen:
            return
        seen.add((tp, ns))
        found = self._map(tp, ns)
        name = type_name(tp)
        if reading and found.model.missing:
            raise TypeError(
                f"{name}.__init__ needs {found.model.missing[0]!r}, which is not a "
                f"field; give it a default"
            )
        for slot in found.slots:
            try:
                if not reading and slot.inside and slot.inside[0] == "*":
                    raise TypeError(
                        f"{slot.inside[1]!r} has the namespace '*', so it can only "
                        f"be read"
                    )
                for inner in slot.choices:
                    self._check(inner, seen, reading)
            except TypeError as error:
                raise TypeError(f"{name}.{slot.field.name}: {error}") from None

    def _roots(self, tp: Any) -> tuple[_Choice, ...]:
        """Return the elements that a whole body can have."""
        options = [strip(m) for m in members(tp)]
        options = [m for m in options if m not in (None, NoneType, Unset)]
        if not options:
            raise TypeError(f"{type_name(tp)} cannot be XML")
        if len(options) != 1:
            return self._choices(options, "")
        (only,) = options
        if only is Element:
            return (_Choice("*", "", Element),)
        if self._is_text(only):
            raise TypeError(
                f"{type_name(only)} has no element; use a class with a field that is "
                f"XmlText"
            )
        self._check_model(only)
        name = _xml_name(only)
        if name is None:
            cls = typing.get_origin(only) or only
            return (_Choice("", cls.__name__, only),)
        return (_Choice(name.ns or "", name.name, only),)

    # -- reading --------------------------------------------------------------

    def load(self, root: Element, tp: Any) -> Any:
        """Build an instance of a type from a document.

        Raises:
            StructureError: The document does not fit. It names the place.
        """
        choices = self._roots(tp)
        if choices[0].type is Element:
            return root
        table = {(choice.ns, choice.name): choice for choice in choices}
        choice = _find(table, root.tag)
        if choice is None:
            wanted = " or ".join(repr(_join(c.ns, c.name)) for c in choices)
            raise StructureError(f"expected the element {wanted}, got {root.tag!r}")
        if _is_nil(root):
            if allows_none(tp):
                return None
            raise StructureError("it is nil")
        return self._read_model(root, choice.type, choice.ns)

    def _read_model(self, element: Element, tp: Any, ns: str) -> Any:
        """Build an object from an element."""
        found = self._map(tp, ns)
        taken: dict[str, list[tuple[Element, _Choice]]] = {}
        rest: list[Element] = []
        for child in element:
            place = _find(found.places.get(None, {}), child.tag)
            if place is not None:
                taken.setdefault(place[0].field.name, []).append((child, place[1]))
                continue
            wrappers = {key: key for key in found.places if key is not None}
            wrapper = _find(wrappers, child.tag)
            if wrapper is None:
                rest.append(child)
                continue
            self._check_attributes(child)
            for slot in found.slots:
                if slot.inside == wrapper:
                    taken.setdefault(slot.field.name, [])
            for inner in child:
                place = _find(found.places[wrapper], inner.tag)
                if place is None:
                    self._reject(inner.tag)
                    continue
                taken.setdefault(place[0].field.name, []).append((inner, place[1]))
        if rest and not any(slot.kind == "rest" for slot in found.slots):
            self._reject(rest[0].tag)
        self._check_attributes(element, found.slots)
        values = {}
        for slot in found.slots:
            try:
                value = self._read_slot(slot, element, taken, rest)
            except StructureError as error:
                raise error.inside(f".{slot.field.name}") from error.__cause__
            if value is not UNSET:
                values[slot.field.name] = value
        return make_instance(found.model, values)

    def _reject(self, name: str) -> None:
        """Raise an error for something unknown, if the converter is set to."""
        if getattr(self.converter, "unknown", "ignore") == "error":
            raise StructureError(f"nothing takes {name!r}")

    def _check_attributes(self, element: Element, slots: Iterable[_Slot] = ()) -> None:
        """Look for attributes that no field takes."""
        known = {
            (slot.choices[0].ns, slot.choices[0].name): True
            for slot in slots
            if slot.kind == "attribute"
        }
        for name in element.keys():
            if not name.startswith((f"{{{_XSI}}}", f"{{{_XML}}}")):
                if not _find(known, name):
                    self._reject(name)

    def _read_slot(
        self,
        slot: _Slot,
        element: Element,
        taken: dict[str, list[tuple[Element, _Choice]]],
        rest: list[Element],
    ) -> Any:
        """Return the value of a field, or ``UNSET`` for its default."""
        if slot.kind == "rest":
            return self._collect(slot, rest)
        given = taken.get(slot.field.name)
        if slot.kind == "flag":
            for flag, _ in given or ():
                if (flag.text or "").strip():
                    raise StructureError("expected an empty element, got text")
                self._check_attributes(flag)
                if len(flag):
                    self._reject(flag[0].tag)
            return bool(given)
        if slot.kind == "attribute":
            choice = slot.choices[0]
            wanted = {(choice.ns, choice.name): True}
            for name, value in element.items():
                if _find(wanted, name):
                    return self._read_text(value, choice.type, slot.optional)
            return self._absent(slot)
        if slot.kind == "text":
            text = (element.text or "") + "".join(child.tail or "" for child in element)
            tp = slot.choices[0].type
            if not text.strip() and not slot.optional and not self._takes_blank(tp):
                return self._absent(slot)
            return self._read_text(text, tp, slot.optional)
        if slot.many is not None and given is not None:
            items = []
            for index, (child, choice) in enumerate(given):
                try:
                    items.append(self._read_value(child, choice, False))
                except StructureError as error:
                    raise error.inside(f"[{index}]") from error.__cause__
            return self._collect(slot, items)
        if not given:
            return self._absent(slot)
        if len(given) > 1:
            raise StructureError(f"there are {len(given)} elements for one value")
        return self._read_value(*given[0], slot.optional)

    def _collect(self, slot: _Slot, items: list[Any]) -> Any:
        """Put items into the kind of list that a field has."""
        if slot.many is tuple:
            return tuple(items)
        if slot.many in (set, frozenset):
            return slot.many(items)
        return set(items) if slot.many is cabc.Set else items

    def _absent(self, slot: _Slot) -> Any:
        """Return the value of a field that is not in the document."""
        if not slot.field.required or not slot.field.init:
            return UNSET
        if slot.many is not None:
            return self._collect(slot, [])
        if slot.optional:
            return None
        raise StructureError("missing")

    def _read_value(self, element: Element, choice: _Choice, optional: bool) -> Any:
        """Build the value of one element."""
        if choice.type is Element:
            return element
        if _is_nil(element):
            if optional:
                return None
            raise StructureError("it is nil")
        if not self._is_text(choice.type):
            return self._read_model(element, choice.type, choice.ns)
        if len(element):
            raise StructureError(
                f"expected {type_name(choice.type)}, got an element with others inside"
            )
        self._check_attributes(element)
        return self._read_text(element.text or "", choice.type, optional)

    def _read_text(self, text: str, tp: Any, optional: bool) -> Any:
        """Build a value from text."""
        plain = _is_plain(tp)
        if not text.strip() and optional and not self._takes_blank(tp):
            return None
        if self._hook(tp, True):
            return self.converter.structure(text, tp)
        known = _known_values(tp)
        if known:
            for value in known:
                if self._text_of(value) in (text, text.strip()):
                    return value
            wanted = ", ".join(repr(getattr(v, "value", v)) for v in known)
            raise StructureError(f"expected one of {wanted}, got {text[:40]!r}")
        if tp is str:
            return text
        bare = text.strip()
        if issubclass(tp, bool) and bare in ("0", "1"):
            return bare == "1"
        if issubclass(tp, datetime.datetime):
            return _read_datetime(bare, tp)
        if issubclass(tp, bytes):
            return _read_scalar("".join(text.split()), tp, True)
        return _read_scalar(text if plain else bare, tp, True)

    def _text_of(self, value: Any) -> Optional[str]:
        """Return how a value is written, or ``None`` if it cannot be."""
        try:
            return self._write_text(value)
        except (TypeError, ValueError):
            return None

    def _takes_blank(self, tp: Any) -> bool:
        """Tell whether empty text is a value of a type."""
        return _is_plain(tp) or any(self._text_of(v) == "" for v in _known_values(tp))

    # -- sending --------------------------------------------------------------

    def dump(self, value: Any, tp: Any) -> bytes:
        """Write a value as a document.

        Raises:
            TypeError: It does not have the type.
            ValueError: It has something that XML cannot hold.
        """
        choice = self._choose(value, self._roots(tp))
        if choice.type is Element:
            return write_xml(value)
        name = _xml_name(choice.type)
        if name is not None:  # that of a subclass may differ
            choice = _Choice(name.ns or "", name.name, choice.type)
        return write_xml(self._write_value(value, choice))

    @staticmethod
    def _choose(value: Any, choices: tuple[_Choice, ...]) -> _Choice:
        """Return the choice for a value, with the type to write it as."""
        for exact in (True, False):
            for choice in choices:
                cls = typing.get_origin(choice.type) or choice.type
                if exact and type(value) is cls:
                    return choice
                if not exact and isinstance(cls, type) and isinstance(value, cls):
                    if cls is not Element:
                        return _Choice(choice.ns, choice.name, type(value))
                    return choice
        wanted = " or ".join(type_name(choice.type) for choice in choices)
        raise TypeError(f"expected {wanted}, got {type(value).__name__}")

    def _write_value(self, value: Any, choice: _Choice) -> Element:
        """Return the element of a value."""
        if choice.type is Element:
            if not isinstance(value, Element):
                raise TypeError(f"expected Element, got {type(value).__name__}")
            value = copy.copy(value)
            value.tail = None
            return typing.cast(Element, value)
        element = Element(_join(choice.ns, choice.name))
        if self._is_text(choice.type):
            element.text = self._write_text(value)
            return element
        found = self._map(choice.type, choice.ns)
        wrappers: dict[_Key, Element] = {}
        for slot in found.slots:
            name = slot.field.name
            try:
                inner = getattr(value, name)
            except AttributeError:
                raise TypeError(
                    f"{type(value).__name__} object has no value for {name!r}"
                ) from None
            if inner is None and self._needs_nil(slot):
                place = slot.choices[0]
                nil = Element(_join(place.ns, place.name), {f"{{{_XSI}}}nil": "true"})
                self._target(slot, element, wrappers).append(nil)
                continue
            if inner is None or inner is UNSET:
                continue
            if slot.kind == "text":
                element.text = self._write_text(inner)
            elif slot.kind == "attribute":
                place = slot.choices[0]
                element.set(_join(place.ns, place.name), self._write_text(inner))
            elif slot.kind == "flag":
                if inner:
                    place = slot.choices[0]
                    element.append(Element(_join(place.ns, place.name)))
            else:
                self._write_items(slot, inner, self._target(slot, element, wrappers))
        return element

    @staticmethod
    def _target(
        slot: _Slot, element: Element, wrappers: dict[_Key, Element]
    ) -> Element:
        """Return the element that gets those of a field, making it once."""
        if slot.inside is None:
            return element
        if slot.inside not in wrappers:
            wrappers[slot.inside] = Element(_join(*slot.inside))
            element.append(wrappers[slot.inside])
        return wrappers[slot.inside]

    @staticmethod
    def _needs_nil(slot: _Slot) -> bool:
        """Tell whether leaving out ``None`` would be read as another default."""
        item = slot.field
        single = slot.kind == "element" and slot.many is None and slot.optional
        named = bool(slot.choices) and slot.choices[0].type is not Element
        return single and named and not item.required and not item.none_is_default

    def _write_items(self, slot: _Slot, value: Any, target: Element) -> None:
        """Add the elements of a field."""
        if slot.many is not None and isinstance(value, (str, bytes)):
            raise TypeError(f"{slot.field.name} needs a list, not {value!r}")
        for item in value if slot.many is not None else (value,):
            if slot.kind == "rest":
                target.append(self._write_value(item, _Choice("", "", Element)))
                continue
            choice = slot.choices[0]
            if choice.type is Element and isinstance(item, Element):
                tag = None if callable(item.tag) else _join(*_split(item.tag))
                if tag is None or not _find({(choice.ns, choice.name): True}, tag):
                    raise ValueError(
                        f"{slot.field.name} needs an element with the name "
                        f"{_join(choice.ns, choice.name)!r}, not {item.tag!r}"
                    )
            elif not self._is_text(choice.type) and choice.type is not Element:
                choice = self._choose(item, slot.choices)
            target.append(self._write_value(item, choice))

    def _write_text(self, value: Any) -> str:
        """Return the text of a value."""
        if not self._hook(type(value), False):
            if isinstance(value, enum.Enum):
                return self._write_text(value.value)
            if isinstance(value, (bytes, bytearray)):
                return base64.b64encode(value).decode("ascii")
        text = self.converter.to_param(value)
        if not isinstance(text, str):
            raise TypeError(f"cannot write {type(value).__name__} as one text")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"cannot send {value} as a number")
        return text


def _read_datetime(text: str, tp: type[datetime.datetime]) -> datetime.datetime:
    """Read a time as ISO 8601 writes it, or HTTP."""
    try:
        return tp.fromisoformat(text)
    except ValueError:
        pass
    try:
        found = email.utils.parsedate_to_datetime(text)
    except ValueError:
        raise StructureError(f"expected {tp.__name__}, got {text[:40]!r}") from None
    return tp.fromisoformat(found.isoformat())


# -- outside a call -----------------------------------------------------------


def dump_xml(value: Any, converter: Optional[ConverterProtocol] = None) -> bytes:
    """Write a model as an XML document.

    Args:
        value: An instance of a class with markers, or an ``Element``.
        converter: The converter whose names and hooks to use.

    Returns:
        The document in UTF-8, with a declaration.

    Raises:
        TypeError: Its class cannot be XML.
        ValueError: It has something that XML cannot hold.
    """
    mapper = mapper_of(converter or _default())
    tp = getattr(value, "__orig_class__", type(value))
    mapper.check(tp, reading=False)
    return mapper.dump(value, tp)


@overload
def load_xml(
    data: Union[bytes, str],
    tp: type[T],
    converter: Optional[ConverterProtocol] = None,
) -> T: ...
@overload
def load_xml(
    data: Union[bytes, str], tp: Any, converter: Optional[ConverterProtocol] = None
) -> Any: ...
def load_xml(
    data: Union[bytes, str], tp: Any, converter: Optional[ConverterProtocol] = None
) -> Any:
    """Read an XML document as a type.

    Args:
        data: The document.
        tp: A class with markers, or ``Element``.
        converter: The converter whose names, hooks and options to use.

    Raises:
        TypeError: The type cannot be read from XML.
        ValueError: The document is not XML, has a document type or does not fit.
    """
    mapper = mapper_of(converter or _default())
    mapper.check(tp, reading=True)
    try:
        return mapper.load(parse_xml(data), tp)
    except RecursionError as error:
        raise ValueError(f"it is nested too deep: {error}") from error


def _default() -> ConverterProtocol:
    """Return the converter of clients that do not set one."""
    from ._messages import _default_converter

    return _default_converter()
