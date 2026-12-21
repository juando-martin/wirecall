# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Turning a body into bytes, text or lines while it arrives."""

from __future__ import annotations

import codecs
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Optional, Protocol, TypeVar

T = TypeVar("T", covariant=True)


class Decoder(Protocol[T]):
    """Turns the pieces of a body into items, for any kind of client.

    Feed it the pieces in order, and then finish it.
    """

    def feed(self, piece: bytes) -> Iterator[T]:
        """Yield the items that a piece completes."""
        ...

    def finish(self) -> Iterator[T]:
        """Yield what is left at the end of the body."""
        ...


class LineTooLong(Exception):
    """A line is over the limit."""


class EndOfItems(Exception):
    """A decoder has seen the last item, although the body may go on."""


class BytePieces:
    """Passes the pieces on, cut to a maximum size.

    Args:
        size: The largest piece, or ``None`` for no maximum.
    """

    def __init__(self, size: Optional[int]) -> None:
        if size is not None and size < 0:
            raise ValueError("the chunk size cannot be negative")
        self._size = size

    def feed(self, piece: bytes) -> Iterator[bytes]:
        """Yield the piece, or the parts of a long one."""
        size = self._size or len(piece) or 1
        for start in range(0, len(piece), size):
            yield piece[start : start + size]

    def finish(self) -> Iterator[bytes]:
        """Yield nothing, because nothing is kept."""
        return iter(())


class TextPieces:
    """Decodes text as it arrives, and never splits a character.

    Args:
        charset: The name of the charset.
        size: The largest piece in bytes.
    """

    def __init__(self, charset: str, size: int) -> None:
        self._decoder = codecs.getincrementaldecoder(charset)(errors="replace")
        self._pieces = BytePieces(size)

    def feed(self, piece: bytes) -> Iterator[str]:
        """Yield the characters that are complete."""
        for part in self._pieces.feed(piece):
            if text := self._decoder.decode(part):
                yield text

    def finish(self) -> Iterator[str]:
        """Yield a mark for a character that was cut off."""
        if text := self._decoder.decode(b"", final=True):
            yield text


class LineSplitter:
    r"""Splits text into lines without their ``\n`` or ``\r\n``.

    Nothing else ends a line, because characters such as U+2028 may appear
    inside JSON strings. Both methods raise `LineTooLong` for a line over the limit.

    Args:
        charset: The name of the charset.
        limit: The longest line in bytes, or ``None``.
    """

    def __init__(self, charset: str, limit: Optional[int]) -> None:
        self._decoder: Optional[codecs.IncrementalDecoder] = None
        # The bytes of one code unit, in a wide charset.
        self._unit = 0
        if charset.startswith(("utf-16", "utf-32")):
            # The line feeds of a wide charset are not one byte, so it is split
            # as text, and lines are counted in the bytes that arrived.
            self._decoder = codecs.getincrementaldecoder(charset)(errors="replace")
            self._unit = 2 if charset.startswith("utf-16") else 4
        self._charset = charset
        self._limit = limit
        self._pending: list[bytes] = []
        self._pending_text: list[str] = []
        self._size = 0
        # Whether the pending line ends with \r, which may begin its ending.
        self._cr = False

    def feed(self, piece: bytes) -> Iterator[str]:
        """Yield the lines that a piece of any size completes."""
        if self._decoder is not None:
            yield from self._split_text(self._decoder.decode(piece))
        else:
            yield from self._split(piece)

    def finish(self) -> Iterator[str]:
        """Yield the last line, if it has no ending."""
        if self._decoder is not None:
            yield from self._split_text(self._decoder.decode(b"", final=True))
            if self._size:
                yield "".join(self._pending_text)
        elif self._size:
            yield self._text(b"".join(self._pending))

    def _width(self, text: str) -> int:
        """Return the bytes that a text took in a wide charset."""
        if self._unit == 4:
            return 4 * len(text)
        # Characters beyond U+FFFF take two units of UTF-16.
        return 2 * len(text) + 2 * sum(1 for c in text if ord(c) > 0xFFFF)

    def _split_text(self, piece: str) -> Iterator[str]:
        """Do what `_split` does, for the text of a wide charset."""
        cr = self._unit
        start = 0
        while (end := piece.find("\n", start)) != -1:
            part = piece[start:end]
            ends = part.endswith("\r") if part else self._cr
            self._check(self._size + self._width(part) - cr * ends)
            line = "".join([*self._pending_text, part]) if self._pending_text else part
            self._pending_text, self._size, self._cr = [], 0, False
            yield line.removesuffix("\r")
            start = end + 1
        if start < len(piece):
            rest = piece[start:]
            self._pending_text.append(rest)
            self._size += self._width(rest)
            self._cr = rest.endswith("\r")
        self._check(self._size - cr * self._cr)

    def _split(self, piece: bytes) -> Iterator[str]:
        """Yield the lines that end in a piece, and keep the rest.

        It looks for one line ending after the other, and checks the length of a
        line before it copies it, so that a huge piece costs no more than itself.
        """
        start = 0
        while (end := piece.find(b"\n", start)) != -1:
            # The \r of a \r\n ending does not count.
            ends = piece[end - 1] == 13 if end > start else self._cr
            self._check(self._size + end - start - ends)
            part = piece[start:end]
            line = b"".join([*self._pending, part]) if self._pending else part
            self._pending, self._size, self._cr = [], 0, False
            yield self._text(line.removesuffix(b"\r"))
            start = end + 1
        if start < len(piece):
            size = self._size + len(piece) - start
            self._cr = piece[-1] == 13
            self._check(size - self._cr)
            self._pending.append(piece[start:])
            self._size = size
        else:
            # An empty rest leaves the end of the pending line as it was.
            self._check(self._size - self._cr)

    def _check(self, length: int) -> None:
        """Raise if a line is too long."""
        if self._limit is not None and length > self._limit:
            raise LineTooLong(f"a line is over {self._limit} bytes")

    def _text(self, line: bytes) -> str:
        """Decode a whole line."""
        text = line.decode(self._charset, errors="replace")
        if self._charset == "utf-8-sig":
            # Only the start of the body can have a byte order mark.
            self._charset = "utf-8"
        return text


@dataclass(frozen=True)
class RawEvent:
    """A server-sent event whose data is still text."""

    data: str
    event: str
    id: Optional[str]
    retry: Optional[int]


_ENDING = re.compile(rb"\r\n|\n|\r")


class EventSplitter:
    r"""Splits a body into server-sent events, by the rules of the HTML standard.

    Lines end with ``\n``, ``\r\n`` or ``\r``, and the text is always UTF-8. `feed`
    raises `LineTooLong` for a line or the data of an event over the limit.

    Args:
        limit: The longest line, and the longest data of an event, in bytes.
    """

    def __init__(self, limit: Optional[int]) -> None:
        self._limit = limit
        self._pending: list[bytes] = []
        self._size = 0
        self._first = True
        # A line feed that comes next belongs to the ending of the last line.
        self._after_return = False
        self._data: list[str] = []
        self._data_size = 0
        self._type = ""
        self._id: Optional[str] = None
        self._retry: Optional[int] = None
        #: The id of the last block that has ended, also one without data.
        self.last_id: Optional[str] = None

    def feed(self, piece: bytes) -> Iterator[RawEvent]:
        """Yield the events that a piece completes."""
        start = 0
        if self._after_return and piece:
            start = piece.startswith(b"\n")
            self._after_return = False
        for match in _ENDING.finditer(piece, start):
            self._keep(piece, start, match.start())
            start = match.end()
            line = b"".join(self._pending)
            self._pending, self._size = [], 0
            self._after_return = start == len(piece) and match[0] == b"\r"
            if self._first:
                line, self._first = line.removeprefix(codecs.BOM_UTF8), False
            if line:
                self._field(line)
            elif (event := self._finished()) is not None:
                yield event
        self._keep(piece, start, len(piece))

    def finish(self) -> Iterator[RawEvent]:
        """Yield nothing: an event without its empty line may have been cut off."""
        return iter(())

    def _keep(self, piece: bytes, start: int, end: int) -> None:
        """Add a part of a piece to the line that has not ended yet.

        The length is checked before the part is copied.
        """
        if end > start:
            self._size += end - start
            if self._limit is not None and self._size > self._limit:
                raise LineTooLong(f"a line is over {self._limit} bytes")
            self._pending.append(piece[start:end])

    def _field(self, line: bytes) -> None:
        """Handle a line that is not empty."""
        name, _, value = line.partition(b":")
        value = value.removeprefix(b" ")
        if name == b"data":
            self._data_size += len(value) + 1
            if self._limit is not None and self._data_size - 1 > self._limit:
                raise LineTooLong(f"the data of an event is over {self._limit} bytes")
            self._data.append(value.decode("utf-8", errors="replace"))
        elif name == b"event":
            self._type = value.decode("utf-8", errors="replace")
        elif name == b"id" and b"\0" not in value:
            self._id = value.decode("utf-8", errors="replace") or None
        elif name == b"retry" and value.isdigit() and len(value) < 19:
            self._retry = int(value)

    def _finished(self) -> Optional[RawEvent]:
        """Return the event that an empty line ends, if it has data."""
        # The standard takes the id of every block that ends, as browsers do.
        self.last_id = self._id
        event = None
        if self._data:
            data = "\n".join(self._data)
            event = RawEvent(data, self._type or "message", self._id, self._retry)
        self._data, self._data_size, self._type = [], 0, ""
        return event
