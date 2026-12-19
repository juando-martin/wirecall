# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""Results that are read while they arrive."""

from __future__ import annotations

import codecs
import io
from collections.abc import Iterator
from typing import Any, Generic, TypeVar

from ._messages import Response

T = TypeVar("T", covariant=True)


class Stream(Iterator[T], Generic[T]):
    """Items that are read from the connection as they arrive.

    It holds the connection until it is exhausted, closed, or left by a
    ``with`` block. Use it in one thread at a time.

    Args:
        response: The response that it reads, which it then owns.
        items: The items made from the body of the response.
    """

    def __init__(self, response: Response, items: Iterator[T]) -> None:
        self._response = response
        self._items = items

    def __iter__(self) -> Stream[T]:
        return self

    def __next__(self) -> T:
        try:
            return next(self._items)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        """Close the connection. Further iteration stops at once."""
        close = getattr(self._items, "close", None)
        if close is not None:
            close()
        self._response.close()

    def __enter__(self) -> Stream[T]:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __del__(self) -> None:
        # Last resort for a stream that nobody closed.
        response = getattr(self, "_response", None)
        if response is not None:
            response.close()


class Lines(Stream[str]):
    r"""The lines of a text body, without their endings.

    A line is available as soon as it is complete. Lines end with ``\n`` or
    ``\r\n`` only.
    """

    def __enter__(self) -> Lines:
        return self


class _Body(io.RawIOBase):
    """Presents the body of a response as a raw file."""

    def __init__(self, response: Response) -> None:
        super().__init__()
        self._response = response
        self._pieces = response.iter_bytes()
        self._rest = b""

    def readable(self) -> bool:
        """Tell ``io`` that this file can be read."""
        return True

    def readinto(self, buffer: Any) -> int:
        """Fill a buffer with what has arrived, without waiting for more."""
        while not self._rest:
            try:
                self._rest = next(self._pieces)
            except StopIteration:
                return 0
        size = min(len(buffer), len(self._rest))
        buffer[:size] = self._rest[:size]
        self._rest = self._rest[size:]
        return size

    def close(self) -> None:
        """Close the response too."""
        if not self.closed:
            self._response.close()
        super().close()


ByteStream = io.BufferedReader
"""Result type for a binary file over the decompressed body."""

TextStream = io.TextIOWrapper
"""Result type for a text file over the body, with its charset decoded."""


def byte_stream(response: Response) -> io.BufferedReader:
    """Return a binary file that owns a response."""
    return io.BufferedReader(_Body(response))


def text_stream(response: Response) -> io.TextIOWrapper:
    r"""Return a text file that owns a response; only ``\n`` ends a line."""
    return io.TextIOWrapper(
        byte_stream(response),
        encoding=response.charset,
        errors="replace",
        newline="\n",
    )


def text_chunks(response: Response, chunk_size: int) -> Iterator[str]:
    """Yield decoded text as it arrives, never splitting a character."""
    decoder = codecs.getincrementaldecoder(response.charset)(errors="replace")
    for piece in response.iter_bytes(chunk_size):
        if text := decoder.decode(piece):
            yield text
    if text := decoder.decode(b"", final=True):
        yield text
