# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""Turning a body into bytes, text or lines while it arrives."""

from __future__ import annotations

import codecs
from collections.abc import Iterator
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


class BytePieces:
    """Passes the pieces on, cut to a maximum size.

    Args:
        size: The largest piece, or ``None`` for no maximum.
    """

    def __init__(self, size: Optional[int]) -> None:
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
        if charset.startswith(("utf-16", "utf-32")):
            # The line feeds of a wide charset are not one byte.
            self._decoder = codecs.getincrementaldecoder(charset)(errors="replace")
            charset = "utf-8"
        self._charset = charset
        self._limit = limit
        self._pending: list[bytes] = []
        self._size = 0

    def feed(self, piece: bytes) -> Iterator[str]:
        """Yield the lines that a piece of any size completes."""
        if self._decoder is not None:
            piece = self._decoder.decode(piece).encode("utf-8")
        yield from self._split(piece)

    def finish(self) -> Iterator[str]:
        """Yield the last line, if it has no ending."""
        if self._decoder is not None:
            yield from self._split(self._decoder.decode(b"", final=True).encode())
        if self._size:
            yield self._text(b"".join(self._pending))

    def _split(self, piece: bytes) -> Iterator[str]:
        """Yield the lines that end in a piece, and keep the rest."""
        first, *others = piece.split(b"\n")
        self._pending.append(first)
        self._size += len(first)
        self._check(self._size)
        if others:
            yield self._text(b"".join(self._pending).removesuffix(b"\r"))
            for line in others[:-1]:
                self._check(len(line))
                yield self._text(line.removesuffix(b"\r"))
            self._pending = [others[-1]]
            self._size = len(others[-1])
            self._check(self._size)

    def _check(self, length: int) -> None:
        """Raise if a line is too long."""
        if self._limit is not None and length > self._limit:
            raise LineTooLong(f"a line is over {self._limit} bytes")

    def _text(self, line: bytes) -> str:
        """Decode a whole line."""
        return line.decode(self._charset, errors="replace")
