# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Results that are read while they arrive."""

from __future__ import annotations

import io
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass
from typing import Any, Generic, Optional, TypeVar

from ._lines import Decoder
from ._messages import AsyncItems, AsyncResponse, Response

T = TypeVar("T", covariant=True)


@dataclass(frozen=True)
class Event(Generic[T]):
    """A server-sent event, as the item of a `Stream` or an `AsyncStream`.

    ``Event[str]`` has the text of the event, and ``Event[Json[str]]`` a JSON string.
    For any other type, the text is read as JSON. Then the data ``[DONE]`` ends the
    stream, as many services do.

    Attributes:
        data: The data.
        event: The type of the event.
        id: The last id that the server has given, with this event or before it;
            ``None`` also after an empty one, which takes it back. Some servers accept
            it in the header ``Last-Event-ID`` to go on from there.
        retry: How many milliseconds the server wants you to wait before you connect
            again, if it has said so.
    """

    data: T
    event: str = "message"
    id: Optional[str] = None
    retry: Optional[int] = None


class Stream(Iterator[T], Generic[T]):
    """Items that are read from the connection as they arrive.

    It holds the connection until it is exhausted, closed, or left by a
    ``with`` block. Use it in one thread at a time.

    Args:
        response: The response that it reads, which it then owns.
        items: The items made from the body of the response.
    """

    # Set here too, for subclasses that do not call __init__().
    _closed = False
    _failed = False
    _events: Any = None

    def __init__(self, response: Response, items: Iterator[T]) -> None:
        self._response = response
        self._items = items

    @property
    def response(self) -> Response:
        """The response that it reads, with its status and headers."""
        return self._response

    @property
    def last_event_id(self) -> Optional[str]:
        """The last id that a stream of server-sent events has given.

        It also counts the id of a block without data, which yields no event. Send it
        as ``Last-Event-ID`` to go on after the stream breaks. ``None`` for other
        streams, and until the server gives an id.
        """
        return getattr(self._events, "last_id", None)

    def __iter__(self) -> Stream[T]:
        return self

    def __next__(self) -> T:
        if self._failed:
            # It must not look like the end of the body.
            raise self._response._interrupted()
        if self._closed:
            raise StopIteration
        try:
            return next(self._items)
        except StopIteration:
            self.close()
            raise
        except BaseException:
            try:
                self.close()
            finally:
                self._failed = True
            raise

    def close(self) -> None:
        """Close the connection. Further iteration stops at once."""
        self._closed, self._failed = True, False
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


_UNSENT = (
    "the request has not been sent; open it with `async with`, as in "
    "`async with api.events() as events:`"
)
_USED = "this call was opened before; call the endpoint again"

Opener = Callable[[], Awaitable[AsyncResponse]]


class AsyncStream(AsyncIterator[T], Generic[T]):
    """Items that are read from the connection as they arrive, with ``async for``.

    The request is sent on entering an ``async with`` block, and the connection is
    closed on leaving it. Without the block, iterating raises an error. A stream can
    be entered once, and belongs to one task.

    `AsyncClient` makes the objects of this class.

    Args:
        opener: Sends the request and returns the open response.
        decoder: Makes the decoder of a response.
    """

    def __init__(
        self, opener: Opener, decoder: Callable[[AsyncResponse], Decoder[T]]
    ) -> None:
        self._opener: Optional[Opener] = opener
        self._decoder = decoder
        self._response: Optional[AsyncResponse] = None
        self._items: Optional[AsyncItems[T]] = None
        self._made: Any = None
        self._closed = False

    @property
    def response(self) -> AsyncResponse:
        """The response that it reads, with its status and headers.

        Raises:
            RuntimeError: The stream has not been entered.
        """
        if self._response is None:
            raise RuntimeError(_UNSENT)
        return self._response

    @property
    def last_event_id(self) -> Optional[str]:
        """The last id that a stream of server-sent events has given.

        It also counts the id of a block without data, which yields no event. Send it
        as ``Last-Event-ID`` to go on after the stream breaks. ``None`` for other
        streams, and until the server gives an id.
        """
        return getattr(self._made, "last_id", None)

    def __aiter__(self) -> AsyncStream[T]:
        return self

    async def __anext__(self) -> T:
        if self._closed:
            raise StopAsyncIteration
        if self._items is None:
            raise RuntimeError(_UNSENT)
        return await anext(self._items)

    async def close(self) -> None:
        """Close the connection. Further iteration stops at once."""
        self._closed, self._opener = True, None
        if self._response is not None:
            await self._response.close()

    async def __aenter__(self) -> AsyncStream[T]:
        opener, self._opener = self._opener, None
        if opener is None:
            raise RuntimeError(_USED)
        response = await opener()
        try:
            self._made = self._decoder(response)
            self._items = AsyncItems(response, self._made)
        except BaseException:
            await response.close()
            raise
        self._response = response
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()


class AsyncLines(AsyncStream[str]):
    r"""The lines of a text body, without their endings, with ``async for``.

    A line is available as soon as it is complete. Lines end with ``\n`` or
    ``\r\n`` only.
    """

    async def __aenter__(self) -> AsyncLines:
        await super().__aenter__()
        return self


class PendingResponse(AsyncResponse):
    """A response whose request is sent on entering an ``async with`` block.

    Until then, every attribute of a response raises an error.

    Args:
        opener: Sends the request and returns the open response.
    """

    def __init__(self, opener: Opener) -> None:
        # Not AsyncResponse.__init__: the missing attributes reach __getattr__.
        self._opener: Optional[Opener] = opener

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        raise RuntimeError(_UNSENT)

    def __repr__(self) -> str:
        sent = "_content" in self.__dict__
        return super().__repr__() if sent else "<Response, not sent yet>"

    async def close(self) -> None:
        """Release the connection. Before the request is sent, cancel it."""
        self._opener = None
        if "_content" in self.__dict__:
            await super().close()

    async def __aenter__(self) -> AsyncResponse:
        opener, self._opener = self._opener, None
        if opener is None:
            raise RuntimeError(_USED)
        # Become the response that arrived.
        self.__dict__.update((await opener()).__dict__)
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
