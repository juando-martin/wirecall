# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""How each result type is read from a response."""

from __future__ import annotations

import io
import typing
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Generic, Literal, Optional, Protocol, TypeVar, Union, cast

from ._converter import ConverterProtocol, StructureError
from ._errors import DecodeError, WirecallError
from ._headers import Headers
from ._lines import (
    BytePieces,
    Decoder,
    EndOfItems,
    EventSplitter,
    LineSplitter,
    RawEvent,
    TextPieces,
)
from ._markers import JsonBody
from ._messages import AsyncResponse, BaseResponse, Request, Response
from ._pages import AsyncPaginated, Paginated
from ._streams import (
    AsyncLines,
    AsyncStream,
    Event,
    Lines,
    Stream,
    byte_stream,
    text_stream,
)
from ._types import (
    NoneType,
    allows_none,
    is_list,
    is_simple,
    is_union,
    metadata,
    strip,
    type_name,
    unalias,
    without_none,
)

T = TypeVar("T")

DEFAULT_CHUNK = 8192
JSON_ACCEPT = "application/json, */*;q=0.1"
NDJSON_ACCEPT = "application/x-ndjson, */*;q=0.1"
EVENT_ACCEPT = "text/event-stream"


class _NoAnnotation:
    """Stands for a result type that was not given."""

    def __repr__(self) -> str:
        return "no annotation"


NO_ANNOTATION: Any = _NoAnnotation()


@dataclass(frozen=True)
class WithResponse(Generic[T]):
    """A result together with the status and headers of its response.

    Attributes:
        data: The body, read as ``T``.
        status_code: The HTTP status.
        headers: The header fields.
        url: The URL that answered, after any redirects.
    """

    data: T
    status_code: int
    headers: Headers
    url: str


@dataclass(frozen=True)
class ReadContext:
    """What a reader may need besides the response.

    Attributes:
        annotation: The result type.
        converter: The converter of the client.
        request: The request that was sent.
        client: The client, or ``None`` if the response was made by hand.
        chunk_size: The largest piece of a stream of bytes or text.
    """

    annotation: Any
    converter: ConverterProtocol
    request: Request
    client: Any = None
    chunk_size: int = DEFAULT_CHUNK

    def label(self) -> str:
        """Return the name of the endpoint, for error messages."""
        endpoint = self.request.endpoint
        return endpoint.name if endpoint else self.request.describe()


class Reader(Protocol):
    """Turns a response into the result of an endpoint.

    A type brings its own reader with a class method ``__reader__(cls, args)``.
    For other types, use ``Annotated[Feed, ReadWith(FeedReader())]``. This
    interface is provisional.

    Attributes:
        stream: Whether to leave the body unread. The result then owns the
            response and has to close it.
        accept: The default ``Accept`` header.
    """

    stream: bool
    accept: str

    def read(self, response: Response, context: ReadContext) -> Any:
        """Return the result. The status has been checked."""
        ...


@dataclass(frozen=True)
class ReadWith:
    """Chooses the reader of a result type that you do not control.

    Attributes:
        reader: The reader to use.
    """

    reader: Reader


class BaseReader:
    """Default attributes of the built-in readers."""

    stream = False
    accept = "*/*"

    def __init__(self, optional: bool = False) -> None:
        self.optional = optional

    def read(self, response: Response, context: ReadContext) -> Any:
        """Return the result."""
        raise NotImplementedError

    def check(self, converter: ConverterProtocol) -> None:
        """Raise `TypeError` if the result type cannot be read."""


class NoneReader(BaseReader):
    """Ignores the body."""

    stream = True

    def read(self, response: Response, context: ReadContext) -> None:
        """Release the connection."""
        response._drain()


class HeadersReader(BaseReader):
    """Returns the header fields and ignores the body."""

    stream = True

    def read(self, response: Response, context: ReadContext) -> Headers:
        """Release the connection and return the headers."""
        response._drain()
        return response.headers


class ResponseReader(BaseReader):
    """Returns the response itself."""

    def read(self, response: Response, context: ReadContext) -> Response:
        """Return the response."""
        return response


class BytesReader(BaseReader):
    """Returns the body."""

    def read(self, response: Response, context: ReadContext) -> Optional[bytes]:
        """Return the body, or ``None`` if it is empty and that is allowed."""
        return response.content or (None if self.optional else b"")


def media_type_of(response: BaseResponse) -> str:
    """Return the media type of a response in small letters, or an empty text."""
    return response.headers.get("content-type", "").split(";")[0].strip().lower()


def is_json(response: Response) -> bool:
    """Tell whether the media type of a response is JSON."""
    media_type = media_type_of(response)
    return media_type == "application/json" or media_type.endswith("+json")


class StrReader(BaseReader):
    """Returns the body as text."""

    def read(self, response: Response, context: ReadContext) -> Optional[str]:
        """Return the text; a JSON string is returned without its quotes."""
        if not response.content:
            return None if self.optional else ""
        if is_json(response):
            try:
                value = response.json()
            except DecodeError:
                return response.text
            if isinstance(value, str):
                return value
        return response.text


class AutoReader(BaseReader):
    """Chooses by media type, for endpoints without a result type."""

    def read(self, response: Response, context: ReadContext) -> Any:
        """Return JSON data, text, bytes, or ``None`` for an empty body."""
        if response.request.method == "HEAD":
            return response.headers
        if not response.content:
            return None
        if is_json(response):
            return response.json()
        if response.headers.get("content-type", "").lower().startswith("text/"):
            return response.text
        return response.content


class JsonReader(BaseReader):
    """Reads JSON with the converter."""

    accept = JSON_ACCEPT

    def __init__(self, tp: Any, optional: bool) -> None:
        super().__init__(optional)
        self.type = tp
        bare = strip(without_none(tp))
        self.plain_text = is_simple(bare) and not is_list(bare)

    def check(self, converter: ConverterProtocol) -> None:
        """Ask the converter whether it can read the type."""
        if _has_event(self.type):
            raise TypeError(
                "Event can only be the item of a stream, as in Stream[Event[Model]]"
            )
        check = getattr(converter, "check", None)
        if check is not None:
            check(self.type)

    def read(self, response: Response, context: ReadContext) -> Any:
        """Return the value that the JSON body stands for."""
        body = response.content
        if not body.strip():
            if self.optional:
                return None
            raise DecodeError(
                f"{context.label()}: expected {type_name(self.type)}, "
                f"but the body is empty",
                response,
            )
        return decode(body, self.type, response, context, plain_text=self.plain_text)


def decode(
    body: bytes,
    tp: Any,
    response: BaseResponse,
    context: ReadContext,
    *,
    plain_text: bool = False,
    where: str = "",
) -> Any:
    """Decode JSON as a type, and describe any failure.

    Args:
        body: The JSON text.
        tp: The wanted type.
        response: The response, for the exception.
        context: The converter and the name of the endpoint.
        plain_text: Whether to accept text that is not JSON as a value.
        where: The place in the body, for the message.

    Raises:
        DecodeError: The text is not JSON or does not fit the type.
    """
    prefix = f"{context.label()}: {where}"
    converter = context.converter
    try:
        data = converter.load_json(body, tp)
    except (ValueError, RecursionError) as error:
        # A body nested deeper than Python can follow is not usable JSON either.
        if not plain_text or isinstance(error, RecursionError):
            raise DecodeError(
                f"{prefix}the body is not JSON: {error}", response
            ) from error
        data = body.decode(response.charset, errors="replace").strip()
    try:
        return converter.structure(data, tp)
    except StructureError as error:
        name = type_name(without_none(tp))
        raise DecodeError(
            f"{prefix}{name}{error.path}: {error.reason}", response
        ) from error
    except WirecallError:
        raise
    except Exception as error:
        raise DecodeError(
            f"{prefix}{type_name(tp)}: {type(error).__name__}: {error}", response
        ) from error


class WithResponseReader(BaseReader):
    """Reads the body with another reader and adds the headers."""

    def __init__(self, inner: Reader) -> None:
        super().__init__()
        self.inner = inner
        self.stream = inner.stream
        self.accept = inner.accept

    def check(self, converter: ConverterProtocol) -> None:
        """Check the inner type."""
        check_reader(self.inner, converter)

    def read(self, response: Response, context: ReadContext) -> WithResponse[Any]:
        """Return the result and its headers."""
        return self.wrap(self.inner.read(response, context), response)

    @staticmethod
    def wrap(data: Any, response: BaseResponse) -> WithResponse[Any]:
        """Put data and the headers of a response together."""
        return WithResponse(data, response.status_code, response.headers, response.url)


def piece_decoder(
    text: bool, response: BaseResponse, context: ReadContext
) -> Decoder[Any]:
    """Return what cuts a body into pieces of bytes or text."""
    if text:
        return TextPieces(response.charset, context.chunk_size)
    return BytePieces(context.chunk_size)


class JsonLines:
    """Converts each line when it is asked for, and skips blank ones.

    Args:
        tp: The type of the items.
        response: The response that they come from.
        context: The converter and the name of the endpoint.
    """

    def __init__(self, tp: Any, response: BaseResponse, context: ReadContext) -> None:
        self._type = tp
        self._response = response
        self._context = context
        self._splitter: LineSplitter = response._line_splitter()
        self._number = 0

    def feed(self, piece: bytes) -> Iterator[Any]:
        """Yield the values of the lines that a piece completes."""
        return self._convert(self._splitter.feed(piece))

    def finish(self) -> Iterator[Any]:
        """Yield the value of a last line without an ending."""
        return self._convert(self._splitter.finish())

    def _convert(self, lines: Iterator[str]) -> Iterator[Any]:
        """Yield the values of some lines."""
        for line in lines:
            self._number += 1
            if line.strip():
                where = f"line {self._number}: "
                raw = line.encode("utf-8")
                yield decode(
                    raw, self._type, self._response, self._context, where=where
                )


def is_event(tp: Any) -> bool:
    """Tell whether the items of a stream are server-sent events."""
    bare = strip(tp)
    return (typing.get_origin(bare) or bare) is Event


def _has_event(tp: Any) -> bool:
    """Tell whether a type is an event, or has one among its arguments."""
    if is_event(tp):
        return True
    args = typing.get_args(strip(tp))
    return typing.get_origin(strip(tp)) is not Literal and any(map(_has_event, args))


class Events:
    """Converts server-sent events.

    Args:
        tp: The type of the items, such as ``Event[Chunk]``.
        response: The response that they come from.
        context: The converter and the name of the endpoint.

    Raises:
        DecodeError: The response has another media type.
    """

    def __init__(self, tp: Any, response: BaseResponse, context: ReadContext) -> None:
        media_type = media_type_of(response)
        if media_type not in ("", EVENT_ACCEPT) and response.status_code != 204:
            raise DecodeError(
                f"{context.label()}: expected {EVENT_ACCEPT}, but the answer is "
                f"{media_type}",
                response,
            )
        (self._type,) = typing.get_args(strip(tp))
        self._text = _is_text(self._type)
        self._response = response
        self._context = context
        self._splitter = EventSplitter(response._limits.max_line_length)
        self._number = 0

    @property
    def last_id(self) -> Optional[str]:
        """The id of the last block of the stream, also one without data."""
        return self._splitter.last_id

    def feed(self, piece: bytes) -> Iterator[Event[Any]]:
        """Yield the events that a piece completes."""
        return self._convert(self._splitter.feed(piece))

    def finish(self) -> Iterator[Event[Any]]:
        """Yield nothing, because an event without its end may have been cut off."""
        return iter(())

    def _convert(self, events: Iterator[RawEvent]) -> Iterator[Event[Any]]:
        """Yield the events with their data read."""
        for raw in events:
            self._number += 1
            data: Any = raw.data
            if not self._text:
                if data.strip() == "[DONE]":
                    raise EndOfItems
                if data.strip() or not allows_none(self._type):
                    where = f"event {self._number}: "
                    body = data.encode("utf-8")
                    data = decode(
                        body, self._type, self._response, self._context, where=where
                    )
                else:
                    data = None
            yield Event(data, raw.event, raw.id, raw.retry)


def _is_text(tp: Any) -> bool:
    """Tell whether the data of an event stays as it is."""
    return strip(tp) is str and not _wants_json(tp)


def check_event(tp: Any, converter: ConverterProtocol) -> None:
    """Check that the data of an event can be read.

    Raises:
        TypeError: It has no type, or one that cannot be read.
    """
    args = typing.get_args(strip(tp))
    if not args:
        raise TypeError("Event needs the type of its data, such as Event[str]")
    if strip(args[0]) is bytes and not _wants_json(args[0]):
        raise TypeError("the data of an event is text; use Event[str]")
    if not _is_text(args[0]):
        JsonReader(args[0], False).check(converter)


class PagesReader(BaseReader):
    """Describes a paginated result, which sends its requests by itself.

    Args:
        tp: The result type, such as ``Paginated[Customer]``.
    """

    accept = JSON_ACCEPT

    def __init__(self, tp: Any) -> None:
        super().__init__()
        args = typing.get_args(strip(tp))
        self.item = args[0] if args else Any

    def check(self, converter: ConverterProtocol) -> None:
        """Ask the converter whether it can read the items."""
        JsonReader(list[self.item], False).check(converter)  # type: ignore[name-defined]


class StreamReader(BaseReader):
    """Base of the readers whose result owns the response."""

    stream = True

    def read(self, response: Response, context: ReadContext) -> Any:
        """Give the response to the result, and end the deadline."""
        response._hand_over()
        return self.open(response, context)

    def open(self, response: Response, context: ReadContext) -> Any:
        """Return the object that owns the response."""
        raise NotImplementedError


class LinesReader(StreamReader):
    """Returns `Lines`."""

    def open(self, response: Response, context: ReadContext) -> Lines:
        """Return the lines of the body."""
        return Lines(response, response.iter_lines())


class ChunkReader(StreamReader):
    """Returns a stream of bytes or text."""

    def __init__(self, text: bool) -> None:
        super().__init__()
        self.text = text

    def open(self, response: Response, context: ReadContext) -> Stream[Any]:
        """Return the pieces of the body."""
        decoder = piece_decoder(self.text, response, context)
        return Stream(response, response._decoded(decoder))


class NdjsonReader(StreamReader):
    """Returns a stream with one value per line."""

    accept = NDJSON_ACCEPT

    def __init__(self, tp: Any) -> None:
        super().__init__()
        self.type = tp

    def check(self, converter: ConverterProtocol) -> None:
        """Ask the converter whether it can read the items."""
        JsonReader(self.type, False).check(converter)

    def open(self, response: Response, context: ReadContext) -> Stream[Any]:
        """Return the values of the lines that are not empty."""
        decoder = JsonLines(self.type, response, context)
        return Stream(response, response._decoded(decoder))


class EventReader(StreamReader):
    """Returns a stream of server-sent events."""

    accept = EVENT_ACCEPT

    def __init__(self, tp: Any) -> None:
        super().__init__()
        self.type = tp

    def check(self, converter: ConverterProtocol) -> None:
        """Ask the converter whether it can read the data."""
        check_event(self.type, converter)

    def read(self, response: Response, context: ReadContext) -> Stream[Any]:
        """Check the media type, then give the response to the stream."""
        decoder = Events(self.type, response, context)
        response._hand_over()
        stream = Stream(response, response._decoded(decoder))
        stream._events = decoder
        return stream


class AsyncStreamReader(BaseReader):
    """Describes an `AsyncStream`, which opens its response by itself.

    Args:
        cls: The class of the result.
        item: The type of the items.
    """

    stream = True

    def __init__(self, cls: type[AsyncStream[Any]], item: Any) -> None:
        super().__init__()
        self.cls = cls
        self.item = item
        raw = strip(item) in (bytes, str) and not _wants_json(item)
        self.pieces = cls is AsyncLines or raw
        self.events = cls is not AsyncLines and is_event(item)
        if self.events:
            self.accept = EVENT_ACCEPT
        elif not self.pieces:
            self.accept = NDJSON_ACCEPT

    def check(self, converter: ConverterProtocol) -> None:
        """Ask the converter whether it can read the items."""
        if self.events:
            check_event(self.item, converter)
        elif not self.pieces:
            JsonReader(self.item, False).check(converter)

    def decoder(self, response: BaseResponse, context: ReadContext) -> Decoder[Any]:
        """Return what makes the items of a response."""
        if self.cls is AsyncLines:
            return response._line_splitter()
        if self.pieces:
            return piece_decoder(strip(self.item) is str, response, context)
        if self.events:
            return Events(self.item, response, context)
        return JsonLines(self.item, response, context)


class FileReader(StreamReader):
    """Returns a file object over the body."""

    def __init__(self, text: bool) -> None:
        super().__init__()
        self.text = text

    def open(self, response: Response, context: ReadContext) -> Any:
        """Return a binary or text file."""
        return text_stream(response) if self.text else byte_stream(response)


def custom_reader(tp: Any) -> Optional[Reader]:
    """Return the reader that a type or its annotation brings, also in ``Optional``."""
    part = tp
    found = _own_reader(part, tp)
    while found is None and is_union(strip(part)):
        # Not `without_none`, which loses the markers around a union inside.
        parts = [
            item
            for item in typing.get_args(strip(part))
            if strip(item) not in (None, NoneType)
        ]
        if len(parts) != 1:
            break
        part = parts[0]
        found = _own_reader(part, tp)
    return found


def _own_reader(tp: Any, whole: Any) -> Optional[Reader]:
    """Return the reader of one type, which is part of a ``whole`` one."""
    for item in metadata(unalias(tp)):
        if isinstance(item, ReadWith):
            return item.reader
        if hasattr(item, "_wirecall_reader"):
            return typing.cast(Reader, item._wirecall_reader(whole))
    bare = strip(tp)
    make = getattr(typing.get_origin(bare) or bare, "__reader__", None)
    if make is not None:
        return typing.cast(Reader, make(typing.get_args(bare)))
    return None


def _wants_json(tp: Any) -> bool:
    """Tell whether a type has the marker for JSON."""
    return any(isinstance(item, JsonBody) for item in metadata(unalias(tp)))


def build_reader(tp: Any) -> Reader:
    """Choose the reader of a result type.

    Raises:
        TypeError: The type is never valid as a result.
    """
    if tp is NO_ANNOTATION:
        return AutoReader()
    custom = custom_reader(tp)
    if custom is not None:
        return custom
    optional = allows_none(tp)
    if _wants_json(tp) or _wants_json(without_none(tp)):
        return JsonReader(tp, optional)
    bare = strip(without_none(tp))
    origin = typing.get_origin(bare) or bare
    args = typing.get_args(bare)
    if bare in (None, NoneType):
        return NoneReader()
    simple: dict[Any, type[BaseReader]] = {
        Response: ResponseReader,
        AsyncResponse: ResponseReader,
        Headers: HeadersReader,
        bytes: BytesReader,
        str: StrReader,
        Lines: LinesReader,
    }
    if bare in simple:
        return simple[bare](optional)
    if bare in (io.BufferedReader, io.TextIOWrapper):
        return FileReader(text=bare is io.TextIOWrapper)
    if origin is WithResponse:
        return WithResponseReader(build_reader(args[0] if args else NO_ANNOTATION))
    if origin is Stream:
        if not args:
            raise TypeError("Stream needs an item type, such as Stream[bytes]")
        if strip(args[0]) in (bytes, str) and not _wants_json(args[0]):
            return ChunkReader(text=strip(args[0]) is str)
        if is_event(args[0]):
            return EventReader(args[0])
        return NdjsonReader(args[0])
    if bare is AsyncLines:
        return AsyncStreamReader(AsyncLines, str)
    if origin is AsyncStream:
        if not args:
            raise TypeError(
                "AsyncStream needs an item type, such as AsyncStream[bytes]"
            )
        return AsyncStreamReader(AsyncStream, args[0])
    if origin in (Paginated, AsyncPaginated):
        raise TypeError(
            f"{origin.__name__} can only be the whole result of an endpoint with the "
            f"option pagination"
        )
    if origin in _ITERATORS:
        wanted = "AsyncStream[...] or AsyncLines"
        if origin not in _ASYNC_ITERATORS:
            wanted = "Stream[...] or Lines"
        raise TypeError(
            f"{type_name(tp)} cannot be a result type, because it cannot be closed; "
            f"use {wanted}"
        )
    return JsonReader(tp, optional)


_ASYNC_ITERATORS: tuple[Any, ...] = (
    typing.get_origin(typing.AsyncIterator[Any]),
    typing.get_origin(typing.AsyncIterable[Any]),
    typing.get_origin(typing.AsyncGenerator[Any, Any]),
)
_ITERATORS: tuple[Any, ...] = (
    typing.get_origin(typing.Iterator[Any]),
    typing.get_origin(typing.Generator[Any, Any, Any]),
    *_ASYNC_ITERATORS,
)


def check_reader(reader: Reader, converter: ConverterProtocol) -> None:
    """Check that a reader can do its work with a converter.

    Raises:
        TypeError: The result type cannot be converted.
    """
    check = getattr(reader, "check", None)
    if check is not None:
        check(converter)


_ASYNC_TWINS: dict[Any, str] = {
    Response: "AsyncResponse",
    Stream: "AsyncStream",
    Lines: "AsyncLines",
    io.BufferedReader: "AsyncStream[bytes]",
    io.TextIOWrapper: "AsyncStream[str]",
}
_SYNC_TWINS: dict[Any, str] = {
    AsyncResponse: "Response",
    AsyncStream: "Stream",
    AsyncLines: "Lines",
}


def check_form(tp: Any, reader: Reader, is_async: bool, *, opens: bool = False) -> None:
    """Check that a result type belongs to the kind of client and of endpoint.

    Args:
        tp: The result type.
        reader: Its reader.
        is_async: Whether the client is asynchronous.
        opens: Whether ``async with`` sends the request: the endpoint is a plain
            ``def`` of an asynchronous client.

    Raises:
        TypeError: It belongs somewhere else.
    """
    kind = result_kind(data_type(tp))
    if not is_async:
        if kind in _SYNC_TWINS:
            raise TypeError(
                f"{kind.__name__} needs an asynchronous client; use {_SYNC_TWINS[kind]}"
            )
        return
    if kind in _ASYNC_TWINS:
        raise TypeError(
            f"{kind.__name__} needs a synchronous client; use {_ASYNC_TWINS[kind]}"
        )
    while isinstance(reader, WithResponseReader):
        reader = reader.inner
    streams = kind in (AsyncStream, AsyncLines)
    if (streams or opens) and result_kind(tp) is WithResponse:
        raise TypeError(
            "WithResponse cannot hold what `async with` opens; use the attribute "
            "`response` of an AsyncStream"
        )
    if opens:
        if not streams and kind is not AsyncResponse:
            raise TypeError(
                "an endpoint of an asynchronous client needs `async def`, unless it "
                "returns an AsyncStream"
            )
        if not isinstance(reader, (AsyncStreamReader, ResponseReader)):
            raise TypeError(
                "a custom reader cannot be used with `async with`; read the items of "
                "an AsyncStream, or an AsyncResponse, yourself"
            )
        if allows_none(tp):
            raise TypeError(
                "the result of `async with` cannot be None; catch NotFound around "
                "the block instead"
            )
    elif streams:
        raise TypeError(
            f"{kind.__name__} is opened by `async with`, so the endpoint needs a "
            f"plain `def`; without an endpoint, use AsyncClient.stream()"
        )
    elif not isinstance(reader, BaseReader) and reader.stream:
        raise TypeError(
            "a custom reader with stream = True needs a synchronous client; use "
            "AsyncStream, or AsyncResponse with stream=True"
        )


def read_with(reader: Reader, response: BaseResponse, context: ReadContext) -> Any:
    """Read a response, and leave it open if the result now owns it.

    In an asynchronous client the body has been read, so readers can use it as
    they use a `Response`.
    """
    inner: Any = reader
    while isinstance(inner, WithResponseReader):
        inner = inner.inner
    if inner.stream and not isinstance(inner, BaseReader):
        # A streaming reader from outside the library.
        response._hand_over()
        # Until it succeeds, the caller has to close the response.
        response._kept = False
        result = reader.read(cast(Response, response), context)
        response._kept = True
        return result
    with response._reading():
        return reader.read(cast(Response, response), context)


def result_kind(tp: Any) -> Any:
    """Return the bare class of a result type, without ``None`` around it."""
    if tp is NO_ANNOTATION:
        return tp
    bare = strip(without_none(tp))
    return typing.get_origin(bare) or bare


def data_type(tp: Any) -> Any:
    """Return the type that holds the body: the argument of `WithResponse`."""
    if result_kind(tp) is WithResponse:
        args = typing.get_args(strip(without_none(tp)))
        return args[0] if args else NO_ANNOTATION
    return tp


class Parser:
    """Reads responses as any type, for `Response.parse`.

    Args:
        converter: The converter of the client.
        client: The client.
        chunk_size: The largest piece of a stream.
    """

    def __init__(
        self,
        converter: ConverterProtocol,
        client: Any = None,
        chunk_size: int = DEFAULT_CHUNK,
    ) -> None:
        self.converter = converter
        self.client = client
        self.chunk_size = chunk_size

    def context(self, response: BaseResponse, tp: Any) -> ReadContext:
        """Return the context for reading a response."""
        return ReadContext(
            tp, self.converter, response.request, self.client, self.chunk_size
        )

    def __call__(self, response: BaseResponse, tp: Any) -> Any:
        reader = build_reader(tp)
        check_form(tp, reader, isinstance(response, AsyncResponse))
        return read_with(reader, response, self.context(response, tp))


def default_parser(response: BaseResponse, tp: Any) -> Any:
    """Read a response that does not belong to a client."""
    from ._messages import _default_converter

    return Parser(_default_converter())(response, tp)


ResultType = Union[type[T], Any]
