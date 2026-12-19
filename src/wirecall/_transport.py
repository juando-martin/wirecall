# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""What the library needs from an HTTP backend."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ._messages import AsyncResponse, Request, Response


@runtime_checkable
class Transport(Protocol):
    """Sends one request and returns one response.

    A transport does not check the status, retry or follow redirects. It returns
    as soon as the headers have arrived, with the body left unread, and hands
    over the decompressed body as it arrives. It raises only exceptions of this
    library, also while the body is read.
    """

    def send(self, request: Request) -> Response:
        """Send a request as it is given and return the unread response.

        Raises:
            ConnectError: Nothing was sent.
            TransportError: No response arrived.
        """
        ...

    def close(self) -> None:
        """Close all connections."""
        ...

    def __enter__(self) -> Transport: ...

    def __exit__(self, *exc: object) -> None: ...


@runtime_checkable
class AsyncTransport(Protocol):
    """Sends one request and returns one response, for asynchronous clients.

    It follows the same rules as a `Transport`. If its task is cancelled, it must
    close the connection, or leave it in a state in which it can be used again.
    """

    async def send(self, request: Request) -> AsyncResponse:
        """Send a request as it is given and return the unread response.

        Raises:
            ConnectError: Nothing was sent.
            TransportError: No response arrived.
        """
        ...

    async def close(self) -> None:
        """Close all connections."""
        ...

    async def __aenter__(self) -> AsyncTransport: ...

    async def __aexit__(self, *exc: object) -> None: ...
