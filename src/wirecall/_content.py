# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""Request bodies that are not plain bytes.

A body may have to be read more than once: to sign it, to retry it, or to follow
a redirect. Each class here knows whether it can, and gives a fresh iteration
every time it is asked for one.
"""

from __future__ import annotations

import inspect
import io
import os
from collections.abc import AsyncIterable, AsyncIterator, Iterable, Iterator
from pathlib import Path
from typing import IO, Any, Optional, Union

from ._errors import BodyNotReplayable

CHUNK = 65_536


class Content:
    """A body that is produced while it is sent.

    Iterate over it to get its bytes. The second iteration raises
    `BodyNotReplayable` if the body can only be read once.

    Attributes:
        replayable: Whether it can be read more than once.
        length: Its size in bytes, or ``None`` if unknown.
    """

    replayable: bool = True
    length: Optional[int] = None
    _started = False

    def __iter__(self) -> Iterator[bytes]:
        self._start()
        return self._open()

    def _start(self) -> None:
        """Note that the body is read, or raise if it cannot be read again."""
        if self._started and not self.replayable:
            raise BodyNotReplayable(
                "the request body can be read only once, and it was already used; "
                "pass bytes, a pathlib.Path or a seekable file to allow resending"
            )
        self._started = True

    def _open(self) -> Iterator[bytes]:
        """Start a new pass over the bytes."""
        raise NotImplementedError


class PathContent(Content):
    """The contents of a file, which is opened for each reading."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.length = path.stat().st_size

    def _open(self) -> Iterator[bytes]:
        """Open the file again and read it in pieces."""
        with self.path.open("rb") as file:
            while piece := file.read(CHUNK):
                yield piece


class FileWindow:
    """A file that starts at the offset it had when it was wrapped.

    Encoders rewind files to offset 0. Through this wrapper, that is the place
    where the caller left the file. The caller still closes the file.
    """

    def __init__(self, file: IO[bytes]) -> None:
        if inspect.iscoroutinefunction(getattr(file, "read", None)):
            raise TypeError("async files cannot be uploaded; pass the path instead")
        if isinstance(file, io.TextIOBase):
            raise TypeError("files must be opened in binary mode")
        self.file = file
        self.name = getattr(file, "name", None)
        try:
            self.seekable = bool(file.seekable())
        except AttributeError:
            self.seekable = False
        self.start = file.tell() if self.seekable else 0

    def length(self) -> Optional[int]:
        """Return the bytes from the start of the window to the end."""
        if not self.seekable:
            return None
        here = self.file.tell()
        end = self.file.seek(0, os.SEEK_END)
        self.file.seek(here)
        return max(0, end - self.start)

    def rewind(self) -> None:
        """Go back to the start of the window, if the file allows it."""
        if self.seekable:
            self.file.seek(self.start)

    def read(self, size: int = -1) -> bytes:
        """Read from the file."""
        return self.file.read(size)


class FileContent(Content):
    """An open binary file. It is not closed."""

    def __init__(self, file: IO[bytes]) -> None:
        self.window = FileWindow(file)
        self.replayable = self.window.seekable
        self.length = self.window.length()

    def _open(self) -> Iterator[bytes]:
        """Return to the starting offset and read in pieces."""
        self.window.rewind()
        while piece := self.window.read(CHUNK):
            yield piece


class IterableContent(Content):
    """Bytes from an iterable; an iterator can be read only once."""

    def __init__(self, source: Iterable[bytes]) -> None:
        self.source = source
        self.replayable = not isinstance(source, Iterator)

    def _open(self) -> Iterator[bytes]:
        """Use the author's iterable, which may work only once."""
        return iter(self.source)


class AsyncContent(Content):
    """Bytes from an async iterable, which only asynchronous clients can send.

    An iterator can be read only once, and so can an open file.
    """

    def __init__(self, source: AsyncIterable[bytes]) -> None:
        self.source = source
        self.replayable = not hasattr(source, "__anext__") and not is_file(source)

    def __iter__(self) -> Iterator[bytes]:
        raise TypeError("this request body can be read only with `async for`")

    def __aiter__(self) -> AsyncIterator[bytes]:
        self._start()
        return aiter(self.source)


BodyContent = Union[bytes, Content, None]


def is_async(value: Any) -> bool:
    """Tell whether a value can be read only with ``async for``."""
    # Ask the type: async files pass unknown attributes on to the real file.
    kind = type(value)
    return hasattr(kind, "__aiter__") and not hasattr(kind, "__iter__")


def is_file(value: Any) -> bool:
    """Tell whether a value can be read like a file."""
    return callable(getattr(value, "read", None))


def is_raw(value: Any) -> bool:
    """Tell whether a value is sent as it is rather than as JSON."""
    return (
        isinstance(value, (bytes, bytearray, memoryview, Path, Content, Iterator))
        or is_file(value)
        or is_async(value)
        or hasattr(value, "__next__")
    )


def as_content(value: Any) -> BodyContent:
    """Wrap any kind of raw body.

    Raises:
        TypeError: The value cannot be sent as bytes.
    """
    if value is None or isinstance(value, (bytes, Content)):
        return value
    if isinstance(value, (bytearray, memoryview)):
        return bytes(value)
    if isinstance(value, str):
        return value.encode("utf-8")
    if isinstance(value, Path):
        return PathContent(value)
    if is_async(value):
        return AsyncContent(value)
    if is_file(value):
        return FileContent(value)
    if isinstance(value, Iterable) and not isinstance(value, dict):
        return IterableContent(value)
    raise TypeError(f"cannot send {type(value).__name__} as a raw body")
