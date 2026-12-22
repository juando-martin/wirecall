# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Running the shared ``async`` code without an event loop.

Sending and the reading of bodies are written once, as coroutines. They wait only
in a few operations, which a synchronous client implements with calls that block.
Such a coroutine never suspends, so `run` finishes it in one step.
"""

from __future__ import annotations

from collections.abc import Coroutine
from typing import TYPE_CHECKING, Any, ClassVar, Protocol, TypeVar

from ._clock import get_clock

if TYPE_CHECKING:
    from ._headers import Headers
    from ._messages import AsyncResponse, BaseResponse, Request, Response
    from ._transport import AsyncTransport, Transport

T = TypeVar("T")
ResponseT = TypeVar("ResponseT", bound="BaseResponse")
ResponseCo = TypeVar("ResponseCo", bound="BaseResponse", covariant=True)


def run(coroutine: Coroutine[Any, Any, T]) -> T:
    """Run a coroutine that never suspends, and return its result.

    It needs no event loop, and does not touch one that runs in this thread.

    Raises:
        RuntimeError: The coroutine tried to wait for an event loop.
    """
    try:
        coroutine.send(None)
    except StopIteration as stop:
        result: T = stop.value
        return result
    coroutine.close()
    raise RuntimeError("the synchronous core tried to wait for an event loop")


class Operations(Protocol[ResponseCo]):
    """What the sender waits for, besides the body of a response.

    Attributes:
        waits: Whether the operations wait for an event loop. Auth objects may then
            wait too, and get the body of an error already read, because a plain
            flow cannot read it.
    """

    waits: ClassVar[bool]

    async def send(self, request: Request) -> ResponseCo:
        """Send a request and return the response with its body unread."""
        ...

    async def sleep(self, seconds: float) -> None:
        """Wait for a number of seconds."""
        ...

    def answer(
        self, status: int, headers: Headers, content: bytes, request: Request
    ) -> ResponseCo:
        """Return a response that needs no connection."""
        ...


class BlockingOperations:
    """The operations of a synchronous client. They block and never suspend.

    Args:
        transport: The transport that sends.
    """

    waits: ClassVar[bool] = False

    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    async def send(self, request: Request) -> Response:
        """Send through the transport."""
        return self._transport.send(request)

    async def sleep(self, seconds: float) -> None:
        """Block this thread."""
        get_clock().sleep(seconds)

    def answer(
        self, status: int, headers: Headers, content: bytes, request: Request
    ) -> Response:
        """Return a response that needs no connection."""
        from ._messages import Response

        return Response(status, headers, content, request=request)


class AsyncOperations:
    """The operations of an asynchronous client, which wait for the event loop.

    Args:
        transport: The transport that sends.
    """

    waits: ClassVar[bool] = True

    def __init__(self, transport: AsyncTransport) -> None:
        self._transport = transport

    async def send(self, request: Request) -> AsyncResponse:
        """Send through the transport."""
        return await self._transport.send(request)

    async def sleep(self, seconds: float) -> None:
        """Let other tasks run meanwhile."""
        await get_clock().async_sleep(seconds)

    def answer(
        self, status: int, headers: Headers, content: bytes, request: Request
    ) -> AsyncResponse:
        """Return a response that needs no connection."""
        from ._messages import AsyncResponse

        return AsyncResponse(status, headers, content, request=request)
