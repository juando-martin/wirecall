# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Where each parameter goes in the request."""

from __future__ import annotations

import collections.abc as cabc
import dataclasses
import io
import re
import secrets
import typing
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import (
    IO,
    Annotated,
    Any,
    BinaryIO,
    ClassVar,
    Literal,
    Optional,
    TypeVar,
    Union,
)
from urllib.parse import quote

from ._content import BodyContent, Content, FileWindow, as_content, is_file, is_raw
from ._converter import ConverterProtocol
from ._headers import Headers
from ._sentinels import UNSET, Unset
from ._types import (
    is_simple,
    is_union,
    members,
    metadata,
    strip,
    type_name,
    without_none,
)
from .backends import encode_form, multipart_stream

T = TypeVar("T")


@dataclass(frozen=True)
class ParamInfo:
    """One parameter of an endpoint, as its marker sees it.

    Attributes:
        name: The Python name.
        type: The annotation without its marker.
        default: The default value, or ``inspect.Parameter.empty``.
        wire_name: The name that the API uses, if the marker gives no other.
    """

    name: str
    type: Any
    default: Any
    wire_name: str


@dataclass(frozen=True)
class FilePart:
    """A file to upload, with its name and media type.

    Attributes:
        content: The bytes, an open binary file, or a path.
        filename: The name to send. By default it is the name of the file.
        content_type: The media type. By default it is guessed from the name.
    """

    content: Union[bytes, IO[bytes], Path]
    filename: Optional[str] = None
    content_type: Optional[str] = None

    def name(self) -> str:
        """Return the file name to send."""
        if self.filename is not None:
            return self.filename
        source = self.content
        name = source.name if isinstance(source, Path) else getattr(source, "name", "")
        return Path(name).name if isinstance(name, str) and name else "upload"


Upload = Union[bytes, BinaryIO, Path, FilePart]
"""What a file parameter accepts, as in ``photo: File[Upload]``."""


#: Name, value and media type of a form field.
FormPart = tuple[str, str, Optional[str]]


class MultipartContent(Content):
    """A multipart body, encoded again each time it is sent.

    The boundary is chosen once, so every reading gives the same bytes. Paths
    are opened for each reading and closed afterwards.

    Args:
        fields: The text parts, with their media types.
        files: The file parts, with their names.
    """

    def __init__(
        self, fields: list[FormPart], files: list[tuple[str, FilePart]]
    ) -> None:
        self.boundary = secrets.token_hex(16)
        self._fields = fields
        self._files = [(name, part, self._window(part.content)) for name, part in files]
        self.replayable = all(
            window is None or window.seekable for _, _, window in self._files
        )
        opened: list[IO[bytes]] = []
        try:
            self.length = self._encode(opened)[0]
        finally:
            for file in opened:
                file.close()

    @staticmethod
    def _window(content: Any) -> Optional[FileWindow]:
        """Remember where an open file starts; paths and bytes need no window."""
        if isinstance(content, (bytes, bytearray, Path)):
            return None
        if not is_file(content):
            raise TypeError(f"cannot upload {type(content).__name__} as a file")
        return FileWindow(content)

    def _encode(self, opened: list[IO[bytes]]) -> tuple[Optional[int], Iterator[bytes]]:
        """Return the length, if known, and the encoded bytes."""
        files = []
        for name, part, window in self._files:
            source: Any = window
            if isinstance(part.content, Path):
                file = part.content.open("rb")
                opened.append(file)
                source = FileWindow(file)
            elif window is None:
                source = bytes(typing.cast(bytes, part.content))
            else:
                window.rewind()
            files.append((name, part.name(), source, part.content_type))
        return multipart_stream(self._fields, files, self.boundary)

    def _open(self) -> Iterator[bytes]:
        """Encode the parts, and close the files that were opened for it."""
        opened: list[IO[bytes]] = []
        try:
            yield from self._encode(opened)[1]
        finally:
            for file in opened:
                file.close()


@dataclass
class RequestBuilder:
    """Collects the parts of a request while the markers are applied.

    Attributes:
        converter: The converter of the client.
        param: The parameter that is being applied.
        path_values: Encoded values of the path placeholders.
        query: Names and values, not encoded.
        headers: Header fields set by parameters.
        partial: Whether models are sent without the fields that have no value.
        multipart: Whether forms are ``multipart/form-data`` also without a file.
        fixed: Keys that are put into a JSON body, whatever the parameters say.
    """

    converter: ConverterProtocol
    param: ParamInfo = field(init=False)
    path_values: dict[str, str] = field(default_factory=dict)
    query: list[tuple[str, str]] = field(default_factory=list)
    headers: Headers = field(default_factory=Headers)
    partial: bool = False
    multipart: bool = False
    fixed: Mapping[str, Any] = field(default_factory=dict)
    _secret_query: set[str] = field(default_factory=set)
    _secret_headers: set[str] = field(default_factory=set)
    _embedded: Optional[dict[str, Any]] = None
    _form: list[FormPart] = field(default_factory=list)
    _files: list[tuple[str, FilePart]] = field(default_factory=list)
    _kind: str = ""
    _content: BodyContent = None
    _content_type: Optional[str] = None
    _typed: bool = False

    def add_query(self, name: str, value: str, *, secret: bool = False) -> None:
        """Add a query parameter.

        Args:
            name: The name, not encoded.
            value: The value, not encoded.
            secret: Whether to hide the value in logs and errors.
        """
        self.query.append((name, value))
        if secret:
            self._secret_query.add(name)

    def set_header(self, name: str, value: str, *, secret: bool = False) -> None:
        """Set a header field.

        Args:
            name: The name of the field.
            value: The value, without line breaks.
            secret: Whether to hide the value in logs and errors.
        """
        self.headers[name] = value
        if secret:
            self._secret_headers.add(name.lower())

    def _claim(self, kind: str) -> None:
        """Reserve the body for one kind of content."""
        if self._kind and (self._kind != kind or kind in ("json", "raw")):
            raise TypeError("a request cannot have more than one body")
        self._kind = kind

    def set_json(self, value: Any) -> None:
        """Set the whole body to a value encoded as JSON."""
        self._claim("json")
        data = self.converter.unstructure(value, partial=self.partial)
        if self.fixed:
            if not isinstance(data, dict):
                raise TypeError("the option json needs a body that is a JSON object")
            data = {**data, **self._fixed_keys()}
        self._content = self.converter.dump_json(data)
        self._content_type = "application/json"

    def set_raw(self, value: Any, content_type: Optional[str] = None) -> None:
        """Set the whole body to bytes, a file, a path or an iterable of bytes.

        Args:
            value: The body.
            content_type: Its media type.
        """
        self._claim("raw")
        self._content = as_content(value)
        self._typed = content_type is not None
        self._content_type = content_type or "application/octet-stream"

    def embed(self, name: str, value: Any) -> None:
        """Add one key to a JSON body that is made of several parameters."""
        self._claim("embedded")
        if self._embedded is None:
            self._embedded = {}
        self._embedded[name] = self.converter.unstructure(value, partial=self.partial)

    def _fixed_keys(self) -> dict[str, Any]:
        """Return the fixed keys as JSON data."""
        return {
            name: self.converter.unstructure(value)
            for name, value in self.fixed.items()
        }

    def add_form(
        self, name: str, value: str, content_type: Optional[str] = None
    ) -> None:
        """Add a form field.

        Args:
            name: The name.
            value: The value, not encoded.
            content_type: Its media type, which only a multipart body can carry.
        """
        self._claim("form")
        self._form.append((name, value, content_type))

    def add_file(self, name: str, part: FilePart) -> None:
        """Add a file, which makes the body ``multipart/form-data``."""
        self._claim("form")
        self._files.append((name, part))

    @property
    def _is_multipart(self) -> bool:
        """Whether the body is ``multipart/form-data``."""
        return bool(self._files or (self.multipart and self._form))

    @property
    def own_type(self) -> str:
        """How firmly the body sets its media type against other headers.

        ``"always"`` for multipart, whose type has the boundary, ``"over
        defaults"`` for forms and declared types, and ``"if missing"``.
        """
        if self._is_multipart:
            return "always"
        return "over defaults" if self._form or self._typed else "if missing"

    def body(self) -> tuple[BodyContent, Optional[str]]:
        """Return the finished body and its media type."""
        if self.fixed and self._kind not in ("json", "embedded"):
            if self._kind:
                raise TypeError("the option json cannot change a form or a raw body")
            self._kind, self._embedded = "embedded", {}
        if self._is_multipart:
            multipart = MultipartContent(self._form, self._files)
            return multipart, f"multipart/form-data; boundary={multipart.boundary}"
        if self._form:
            return encode_form(
                [(n, v) for n, v, _ in self._form]
            ), "application/x-www-form-urlencoded"
        if self._embedded is not None:
            whole = {**self._embedded, **self._fixed_keys()}
            data = self.converter.dump_json(whole)
            return data, "application/json"
        return self._content, self._content_type


class ParamMarker:
    """Puts one parameter into the request.

    Subclass it to add a new kind of parameter, and use an instance in
    ``Annotated``. This interface is provisional.
    """

    def check(self, param: ParamInfo, converter: ConverterProtocol) -> None:
        """Check the parameter when the client class is created.

        Raises:
            TypeError: The marker does not work with this parameter.
        """

    def apply(self, request: RequestBuilder, value: Any) -> None:
        """Write a value to the request, on each call.

        Args:
            request: The request so far; ``request.param`` is the parameter.
            value: The argument of the call, or its default.
        """
        raise NotImplementedError


def _check_text(param: ParamInfo, converter: ConverterProtocol, place: str) -> None:
    """Reject types that have no text form."""
    can_param = getattr(converter, "can_param", is_simple)
    if not can_param(param.type):
        raise TypeError(
            f"the parameter {param.name!r} of type {type_name(param.type)} cannot go "
            f"into the {place}; use Body[...], a style such as 'deep', or an "
            f"unstructure hook"
        )


def _texts(request: RequestBuilder, value: Any) -> list[str]:
    """Return the text of each value, or nothing if it is left out."""
    text = request.converter.to_param(value)
    if text is None:
        return []
    return text if isinstance(text, list) else [text]


QueryStyle = Literal["repeat", "csv", "pipe", "space", "deep", "flat", "json", "mixed"]
"""How a query parameter or a form field sends lists and objects."""

_JOINERS = {"csv": ",", "pipe": "|", "space": " "}
_NESTED = ("deep", "flat", "json", "mixed")


def _check_style(style: str) -> None:
    """Raise if a style does not exist."""
    styles = typing.get_args(QueryStyle)
    if style not in styles:
        raise ValueError(f"style must be one of {', '.join(map(repr, styles))}")


def _check_styled(
    param: ParamInfo, converter: ConverterProtocol, place: str, style: str
) -> None:
    """Reject types that a style cannot send."""
    if style not in _NESTED:
        return _check_text(param, converter, place)
    check = getattr(converter, "check_send", None)
    if check is not None:
        check(param.type)


_FIELD_STYLES = ("repeat", "csv", "pipe", "space")


@dataclass(frozen=True)
class QueryField:
    """A field of a query model that carries a `QueryParam`.

    Attributes:
        attribute: The Python name of the field.
        key: The key that the converter writes for it.
        name: The name to send.
        style: How to send a list.
        secret: Whether to hide the value.
    """

    attribute: str
    key: str
    name: str
    style: str
    secret: bool


def is_query_model(tp: Any) -> bool:
    """Tell whether a type is a model whose fields can each be a parameter.

    A pydantic ``RootModel`` is one value, not fields, so it is not one.
    """
    import dataclasses

    from ._fields import is_pydantic

    kinds = [strip(m) for m in members(without_none(tp))]
    kinds = [m for m in kinds if m is not Unset]
    if len(kinds) != 1:
        return False
    cls = typing.get_origin(kinds[0]) or kinds[0]
    if not isinstance(cls, type):
        return False
    if is_pydantic(cls):
        return not getattr(cls, "__pydantic_root_model__", False)
    return (
        dataclasses.is_dataclass(cls)
        or hasattr(cls, "__attrs_attrs__")
        or typing.is_typeddict(cls)
    )


def _model_of(tp: Any) -> Any:
    """Return the model in an optional type."""
    kinds = [strip(m) for m in members(without_none(tp))]
    return next(m for m in kinds if m is not Unset)


def _extras(hint: Any) -> list[Any]:
    """Return the ``Annotated`` extras of a hint, also inside unions and wrappers.

    ``Optional[Annotated[str, QueryParam()]]`` and
    ``NotRequired[Annotated[str, QueryParam()]]`` carry them deeper than the outside.
    """
    from ._fields import bare_key_type

    found: list[Any] = []
    stack = [hint]
    while stack:
        tp = stack.pop()
        found.extend(metadata(tp))
        bare = bare_key_type(tp)
        if bare is not tp:
            stack.append(bare)
            continue
        inner = strip(tp)
        if inner is not tp:
            stack.append(inner)
            continue
        if is_union(tp):
            stack.extend(typing.get_args(tp))
    return found


def _pydantic_key(name: str, info: Any) -> str:
    """Return the key that pydantic writes for a field, with ``by_alias``."""
    return info.serialization_alias or info.alias or name


def _raw_fields(
    model: Any, converter: ConverterProtocol
) -> list[tuple[str, str, list[Any]]]:
    """Return the Python name, the key and the extras of each field of a model.

    Raises:
        TypeError: The model cannot be described without a hook.
    """
    from ._fields import build_model, is_pydantic

    cls = typing.get_origin(model) or model
    if is_pydantic(cls):
        return [
            (
                name,
                _pydantic_key(name, info),
                [*info.metadata, *_extras(info.annotation)],
            )
            for name, info in cls.model_fields.items()
        ]
    if typing.is_typeddict(cls):
        hints = typing.get_type_hints(cls, include_extras=True)
        return [(key, key, _extras(hint)) for key, hint in hints.items()]
    wire_name = getattr(converter, "wire_name", lambda name: name)
    return [
        (item.name, item.key, _extras(item.type))
        for item in build_model(model, wire_name).fields
    ]


def _declares_markers(cls: type) -> bool:
    """Tell from the annotations alone whether a field carries a marker."""
    try:
        hints = typing.get_type_hints(cls, include_extras=True)
    except Exception:
        return False
    fields = getattr(cls, "model_fields", {})
    extras = [extra for hint in hints.values() for extra in _extras(hint)]
    extras += [extra for info in fields.values() for extra in info.metadata]
    return any(isinstance(extra, ParamMarker) for extra in extras)


def query_fields(tp: Any, converter: ConverterProtocol) -> dict[str, QueryField]:
    """Return the fields of a query model that carry a `QueryParam`, by key.

    A model that the converter writes with a hook of the author, or that cannot
    be described without one, has none.

    Raises:
        TypeError: A field has a marker of another place or a nested style, or
            a model with such a hook has markers, which the hook may lose.
    """
    model = _model_of(tp)
    cls = typing.get_origin(model) or model
    if _has_own_hook(converter, cls):
        if _declares_markers(cls):
            raise TypeError(
                f"{cls.__name__} has an unstructure hook of its own, which may "
                f"rename or drop the fields that carry a QueryParam; remove the "
                f"markers or the hook"
            )
        return {}
    try:
        found = _raw_fields(model, converter)
    except TypeError:
        if _declares_markers(cls):
            raise
        return {}
    fields: dict[str, QueryField] = {}
    for attribute, key, extras in found:
        for extra in extras:
            if isinstance(extra, QueryParam):
                style = extra.style or "repeat"
                if style not in _FIELD_STYLES:
                    raise TypeError(
                        f"the field {attribute!r} of {cls.__name__} has the style "
                        f"{style!r}; a field of a query model takes "
                        f"{', '.join(map(repr, _FIELD_STYLES))}"
                    )
                fields[key] = QueryField(
                    attribute, key, extra.name or key, style, extra.secret
                )
            elif isinstance(extra, ParamMarker):
                raise TypeError(
                    f"the field {attribute!r} of {cls.__name__} has a "
                    f"{type(extra).__name__}; a query model takes only QueryParam"
                )
    return fields


def query_keys(tp: Any, converter: ConverterProtocol) -> list[str]:
    """Return the names that a flat query model sends, or none if unknown."""
    model = _model_of(tp)
    cls = typing.get_origin(model) or model
    if _has_own_hook(converter, cls):
        return []
    try:
        found = _raw_fields(model, converter)
    except TypeError:
        return []
    fields = query_fields(tp, converter)
    return [fields[key].name if key in fields else key for _, key, _ in found]


def _is_empty(value: Any) -> bool:
    """Tell whether a value of a field sends nothing."""
    if value is None or value is UNSET:
        return True
    return isinstance(value, (list, tuple, set, frozenset, dict)) and not value


def _field_value(value: Any, field: QueryField) -> Any:
    """Return the value of a field of a model, or of a key of a ``TypedDict``."""
    if isinstance(value, Mapping):
        return value.get(field.attribute)
    return getattr(value, field.attribute, None)


def _is_default(value: Any, field: QueryField, given: Any) -> bool:
    """Tell whether a field of a model has its default value."""
    cls = type(value)
    default: Any = UNSET
    if dataclasses.is_dataclass(cls):
        for item in dataclasses.fields(cls):
            if item.name == field.attribute:
                if item.default_factory is not dataclasses.MISSING:
                    default = item.default_factory()
                elif item.default is not dataclasses.MISSING:
                    default = item.default
    elif hasattr(cls, "__attrs_attrs__"):
        for item in cls.__attrs_attrs__:
            if item.name == field.attribute:
                factory = getattr(item.default, "factory", None)
                if factory is None:
                    default = item.default
                elif not item.default.takes_self:
                    default = factory()
    elif (info := getattr(cls, "model_fields", {}).get(field.attribute)) is not None:
        default = info.get_default(call_default_factory=True)
    return default is not UNSET and bool(given == default)


def _has_own_hook(converter: ConverterProtocol, cls: Any) -> bool:
    """Tell whether the converter writes a class with a hook of the author."""
    hooks = getattr(converter, "_unstructure_hooks", None)
    if hooks is None:
        return False
    from ._converter import _is_hook_for

    return _is_hook_for(cls, hooks) is not None


def _styled(
    request: RequestBuilder,
    name: str,
    value: Any,
    style: str,
    nulls: bool = True,
    written: Optional[set[str]] = None,
) -> list[tuple[str, str]]:
    """Return the names and texts that a value gives in a style.

    A null in a flat object is an empty text, or nothing without ``nulls``. The keys
    of the object go into ``written``, also those that send nothing.
    """
    if style not in _NESTED:
        texts = _texts(request, value)
        if texts and style in _JOINERS:
            texts = [_JOINERS[style].join(texts)]
        return [(name, text) for text in texts]
    if value is None or value is UNSET:
        return []
    converter = request.converter
    data = converter.unstructure(value)
    if style == "json":
        return [(name, converter.dump_json(data).decode("utf-8"))]
    if style == "deep":
        return list(_deep(converter, name, data))
    if style == "mixed":
        items = data if isinstance(data, list) else [data]
        if any(isinstance(item, (dict, list)) for item in items):
            return [(name, converter.dump_json(data).decode("utf-8"))]
        return [(name, _leaf(converter, item)) for item in items if item is not None]
    if not isinstance(data, dict):
        raise TypeError(
            f"the parameter {request.param.name!r} has the style 'flat', so it must "
            f"be an object"
        )
    pairs = []
    if written is not None:
        written.update(data)
    for key, item in data.items():
        if item is None and not nulls:
            continue
        for one in item if isinstance(item, list) else [item]:
            if isinstance(one, (dict, list)):
                raise TypeError(
                    f"the parameter {request.param.name!r} has the style 'flat', so "
                    f"{key!r} cannot have nested values; use 'deep' or 'json'"
                )
            pairs.append((key, _leaf(converter, one)))
    return pairs


def _leaf(converter: ConverterProtocol, data: Any) -> str:
    """Return the text of one value inside an object; null is an empty text."""
    text = converter.to_param(data)
    return text if isinstance(text, str) else ""


def _deep(
    converter: ConverterProtocol, name: str, data: Any
) -> Iterator[tuple[str, str]]:
    """Yield ``a[b]`` for objects, ``a[]`` for lists, ``a[0][b]`` for both."""
    if isinstance(data, dict):
        for key, item in data.items():
            yield from _deep(converter, f"{name}[{key}]", item)
    elif isinstance(data, list):
        for index, item in enumerate(data):
            # Servers do not agree on indexes for plain values, but all take [].
            nested = isinstance(item, (dict, list))
            step = f"{name}[{index}]" if nested else f"{name}[]"
            yield from _deep(converter, step, item)
    else:
        yield name, _leaf(converter, data)


def check_segments(path: str) -> None:
    r"""Reject ``.`` and ``..`` segments, split at ``/`` and ``\``.

    Raises:
        ValueError: The path has one, so it could reach another endpoint.
    """
    if any(part in (".", "..") for part in re.split(r"[/\\]", path)):
        raise ValueError(f"the path value {path!r} contains a '.' or '..' segment")


@dataclass(frozen=True)
class PathParam(ParamMarker):
    """Options of a parameter that fills a placeholder of the path.

    A parameter is matched with its placeholder by name, so this is needed only
    for the options.

    Attributes:
        name: The placeholder, if it is not the name of the parameter.
        multi: Whether the value may have several segments. Its slashes are
            kept, and each segment is encoded by itself.
    """

    name: Optional[str] = None
    multi: bool = False

    def check(self, param: ParamInfo, converter: ConverterProtocol) -> None:
        """Reject lists, models and other types without a single text."""
        _check_text(param, converter, "path")
        from ._types import is_list

        if any(is_list(member) for member in members(param.type)):
            raise TypeError(f"the path parameter {param.name!r} cannot be a list")

    def apply(self, request: RequestBuilder, value: Any) -> None:
        """Encode the value for its placeholder."""
        name = request.param.name
        text = request.converter.to_param(value)
        if not isinstance(text, str):
            raise ValueError(f"the path parameter {name!r} must have a single value")
        if not text:
            raise ValueError(f"the path parameter {name!r} is empty")
        check_segments(text)
        if self.multi:
            segments = text.split("/")
            if not all(segments[:-1]) or segments == [""]:
                raise ValueError(
                    f"the path parameter {name!r} has an empty segment: {text!r}"
                )
            encoded = "/".join(quote(segment, safe="") for segment in segments)
        else:
            encoded = quote(text, safe="")
        request.path_values[self.name or name] = encoded


@dataclass(frozen=True)
class QueryParam(ParamMarker):
    """Sends a parameter in the query string.

    Attributes:
        name: The name that the API uses.
        style: How to send a list or an object. ``"repeat"`` repeats the name for
            each item of a list. ``"csv"``, ``"pipe"`` and ``"space"`` join them with
            a comma, a ``|`` or a space. ``"deep"`` sends objects as
            ``name[key]=value``, at any depth, and lists as ``name[]=value``.
            ``"flat"`` sends each key of an object as a parameter of its own.
            ``"json"`` sends the value as JSON, and ``"mixed"`` does so only for
            objects and for lists that contain some. ``None``, the default, is
            ``"flat"`` for a model (a dataclass, an attrs class, a pydantic model
            or a ``TypedDict``) and ``"repeat"`` for anything else.
        secret: Whether to hide the value in logs and errors.

    The fields of a model sent ``"flat"`` may carry a ``QueryParam`` of their own,
    in ``Annotated``, with a name, a list style and ``secret``.
    """

    name: Optional[str] = None
    style: Optional[QueryStyle] = None
    secret: bool = False

    def __post_init__(self) -> None:
        if self.style is not None:
            _check_style(self.style)

    def style_for(self, tp: Any, converter: ConverterProtocol) -> str:
        """Return the style that a parameter of a type is sent in.

        A model that the converter writes as one value, with a hook, is one value.
        """
        if self.style is not None:
            return self.style
        if not is_query_model(tp) or _has_own_hook(converter, _model_of(tp)):
            return "repeat"
        return "flat"

    def check(self, param: ParamInfo, converter: ConverterProtocol) -> None:
        """Reject types that cannot be sent in this style, and wrong field markers."""
        style = self.style_for(param.type, converter)
        _check_styled(param, converter, "query", style)
        if is_query_model(param.type):
            fields = query_fields(param.type, converter)
            if fields and style != "flat":
                raise TypeError(
                    f"the parameter {param.name!r} has the style {style!r}, but "
                    f"fields of its model carry a QueryParam, which only 'flat' "
                    f"uses; mark the whole parameter secret=True instead"
                )

    def query_names(self, param: ParamInfo, converter: ConverterProtocol) -> list[str]:
        """Return the names that the parameter may send, if they are known."""
        style = self.style_for(param.type, converter)
        if style == "deep":
            # It sends name[key], whose keys are not known here.
            return []
        if style != "flat":
            return [self.name or param.wire_name]
        if not is_query_model(param.type):
            return []
        return query_keys(param.type, converter)

    def apply(self, request: RequestBuilder, value: Any) -> None:
        """Add the value, or nothing for ``None`` and an empty list."""
        name = self.name or request.param.wire_name
        style = self.style_for(request.param.type, request.converter)
        if style == "flat" and is_query_model(request.param.type):
            fields = query_fields(request.param.type, request.converter)
            if fields:
                self._apply_fields(request, name, value, fields)
                return
        nulls = not is_query_model(request.param.type)
        for key, text in _styled(request, name, value, style, nulls):
            request.add_query(key, text, secret=self.secret)

    def _apply_fields(
        self,
        request: RequestBuilder,
        name: str,
        value: Any,
        fields: dict[str, QueryField],
    ) -> None:
        """Send a flat model whose fields carry markers."""
        written: set[str] = set()
        pairs = _styled(request, name, value, "flat", False, written)
        model = _model_of(request.param.type)
        known = {key for _, key, _ in _raw_fields(model, request.converter)}
        for marked in fields.values():
            if marked.key in written:
                continue
            given = _field_value(value, marked)
            # Some converters leave out what is the default. A key that no field
            # has may be the field under another name, which must not show a secret.
            sure = written <= known or not marked.secret
            left_out = sure and _is_default(value, marked, given)
            if not _is_empty(given) and not left_out:
                # The converter wrote the field under another key: its marker,
                # maybe secret=True, would be lost.
                raise TypeError(
                    f"the field {marked.attribute!r} of the parameter "
                    f"{request.param.name!r} was not written under the key "
                    f"{marked.key!r}, so its QueryParam cannot apply"
                )
        texts: dict[str, list[str]] = {}
        for key, text in pairs:
            texts.setdefault(key, []).append(text)
        for key, items in texts.items():
            found = fields.get(key)
            if found is None:
                for text in items:
                    request.add_query(key, text, secret=self.secret)
                continue
            if found.style in _JOINERS:
                items = [_JOINERS[found.style].join(items)]
            for text in items:
                request.add_query(found.name, text, secret=self.secret or found.secret)


@dataclass(frozen=True)
class HeaderParam(ParamMarker):
    """Sends a parameter as a header.

    Attributes:
        name: The name of the header. By default ``x_api_key`` is sent as
            ``X-Api-Key``.
        secret: Whether to hide the value in logs and errors.
    """

    name: Optional[str] = None
    secret: bool = False

    def header_name(self, param: str) -> str:
        """Return the name of the header for a parameter."""
        return self.name or param.strip("_").replace("_", "-").title()

    def check(self, param: ParamInfo, converter: ConverterProtocol) -> None:
        """Reject types without a text form."""
        _check_text(param, converter, "headers")

    def apply(self, request: RequestBuilder, value: Any) -> None:
        """Set the header, with the items of a list joined by commas."""
        texts = _texts(request, value)
        if texts:
            name = self.header_name(request.param.name)
            request.set_header(name, ",".join(texts), secret=self.secret)


@dataclass(frozen=True)
class BodyParam(ParamMarker):
    """Sends a parameter as the body.

    Bytes, files, paths and iterators of bytes are sent as they are, and so are async
    iterables in an `AsyncClient`. Anything else is sent as JSON.

    Attributes:
        name: The key in the JSON object, if the parameter is embedded.
        embed: Whether the body is an object with one key per parameter. It is
            always so with two or more body parameters.
        content_type: The media type of a raw body. With it, a ``str`` is sent
            as it is too.
    """

    name: Optional[str] = None
    embed: bool = False
    content_type: Optional[str] = None

    #: Whether it has a format of its own, so that no keys of JSON can join it.
    _wirecall_whole: ClassVar[bool] = False

    def check(self, param: ParamInfo, converter: ConverterProtocol) -> None:
        """Check that the type can be sent."""
        if self.embed and self.content_type:
            raise TypeError(
                f"the body parameter {param.name!r} cannot be embedded and raw"
            )
        if is_raw_type(param.type) and not self.embed:
            return
        check = getattr(converter, "check_send", None) or getattr(
            converter, "check", None
        )
        if check is not None:
            check(param.type)

    def apply(self, request: RequestBuilder, value: Any) -> None:
        """Set the body, or add one key to it."""
        param = request.param
        if self.embed:
            if value is UNSET or (value is None and self._omits_none(request)):
                request._claim("embedded")
                request._embedded = request._embedded or {}
                return
            request.embed(self.name or param.wire_name, value)
        elif value is None or value is UNSET:
            return
        elif is_raw(value) or is_raw_type(param.type):
            request.set_raw(value, self.content_type)
        elif self.content_type is not None and isinstance(value, str):
            request.set_raw(value, self.content_type)
        else:
            request.set_json(value)
            if self.content_type is not None:
                request._content_type, request._typed = self.content_type, True

    @staticmethod
    def _omits_none(request: RequestBuilder) -> bool:
        """Tell whether None leaves this parameter out of the body."""
        from ._types import allows_unset

        param = request.param
        omit = getattr(request.converter, "omit_none", True)
        return bool(omit) and param.default is None and not allows_unset(param.type)


@dataclass(frozen=True)
class JsonBody(BodyParam):
    """Sends and reads JSON also for the types that are raw otherwise.

    These are ``str`` and ``bytes``, which JSON holds as base64. It works for a
    parameter, for a result and for the items of a stream.

    Attributes:
        content_type: The media type to send, if it is not ``application/json``.
    """

    def check(self, param: ParamInfo, converter: ConverterProtocol) -> None:
        """Check that the type can be sent."""
        if self.embed and self.content_type:
            raise TypeError(
                f"the body parameter {param.name!r} is embedded, so it cannot have a "
                f"media type of its own"
            )
        check = getattr(converter, "check_send", None)
        if check is not None:
            check(param.type)

    def apply(self, request: RequestBuilder, value: Any) -> None:
        """Set the body, or add one key to it."""
        if self.embed:
            super().apply(request, value)
        elif value is not None and value is not UNSET:
            request.set_json(value)
            if self.content_type is not None:
                request._content_type, request._typed = self.content_type, True


@dataclass(frozen=True)
class FormParam(ParamMarker):
    """Sends a parameter as a form field.

    Attributes:
        name: The name that the API uses.
        style: How to send a list or an object; see `QueryParam`.
        content_type: The media type of the field, such as ``"application/json"``,
            for servers that want to know it. Only a multipart body can carry it.
    """

    name: Optional[str] = None
    style: QueryStyle = "repeat"
    content_type: Optional[str] = None

    def __post_init__(self) -> None:
        _check_style(self.style)

    def check(self, param: ParamInfo, converter: ConverterProtocol) -> None:
        """Reject types that cannot be sent in this style."""
        _check_styled(param, converter, "form", self.style)

    def apply(self, request: RequestBuilder, value: Any) -> None:
        """Add a field for each value."""
        name = self.name or request.param.wire_name
        for key, text in _styled(request, name, value, self.style):
            request.add_form(key, text, self.content_type)


@dataclass(frozen=True)
class FileParam(ParamMarker):
    """Sends a parameter as a file, in a ``multipart/form-data`` body.

    The value is ``bytes``, an open binary file, a `pathlib.Path`, a `FilePart`,
    or a list of them.

    Attributes:
        name: The name that the API uses.
    """

    name: Optional[str] = None

    def apply(self, request: RequestBuilder, value: Any) -> None:
        """Add the file, or each file of a list."""
        if value is None or value is UNSET:
            return
        for item in value if isinstance(value, (list, tuple)) else [value]:
            part = item if isinstance(item, FilePart) else FilePart(item)
            request.add_file(self.name or request.param.wire_name, part)


_RAW_ORIGINS = (
    cabc.Iterator,
    cabc.Generator,
    cabc.AsyncIterable,
    cabc.AsyncIterator,
    cabc.AsyncGenerator,
)
_RAW_TYPES = (bytes, bytearray, memoryview, Path, io.IOBase, Content)


def is_raw_type(tp: Any) -> bool:
    """Tell whether a type is sent as it is, not as JSON."""
    tp = strip(without_none(tp))
    parts = members(tp)
    if len(parts) > 1:
        return all(is_raw_type(part) for part in parts)
    origin = typing.get_origin(tp) or tp
    if origin in _RAW_ORIGINS or origin in (IO, BinaryIO):
        return True
    if origin is cabc.Iterable:
        return typing.get_args(tp) == (bytes,)
    return isinstance(origin, type) and issubclass(origin, _RAW_TYPES)


Query = Annotated[T, QueryParam()]
"""Sends a parameter in the query string, as in ``ids: Query[List[int]]``."""

Header = Annotated[T, HeaderParam()]
"""Sends a parameter as a header, as in ``x_trace_id: Header[str]``."""

Body = Annotated[T, BodyParam()]
"""Sends a parameter as the body, as in ``names: Body[List[str]]``."""

Json = Annotated[T, JsonBody()]
"""Sends or reads a ``str`` or ``bytes`` as JSON, as in ``-> Json[bytes]``."""

Form = Annotated[T, FormParam()]
"""Sends a parameter as a form field, as in ``name: Form[str]``."""

File = Annotated[T, FileParam()]
"""Uploads a parameter as a file, as in ``photo: File[Path]``."""
