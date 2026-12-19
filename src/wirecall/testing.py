# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Tools for testing clients without a network, or against a hostile server."""

from __future__ import annotations

import contextlib
import json as jsonlib
import socket
import ssl
import threading
from collections.abc import AsyncIterator, Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Optional, Self, Union
from urllib.parse import urlsplit

from ._clock import Clock, set_clock
from ._content import AsyncContent, BodyContent, Content
from ._headers import Headers, HeaderSource
from ._messages import AsyncResponse, Request, Response
from ._same_api import assert_same_api

Piece = Union[bytes, Exception]


@dataclass
class MockResponse:
    """A canned response.

    Attributes:
        status: The HTTP status.
        json: Data to send as JSON.
        content: The raw body. A list of pieces arrives one by one, and an
            exception among them is raised at that point.
        headers: The header fields.
    """

    status: int = 200
    json: Any = None
    content: Union[bytes, str, Sequence[Piece]] = b""
    headers: HeaderSource = field(default_factory=dict)


Answer = Union[MockResponse, Exception, Callable[[Request], MockResponse]]


class BaseMockTransport:
    """What `MockTransport` and `AsyncMockTransport` share."""

    def __init__(self) -> None:
        self.requests: list[Request] = []
        self.closed = False
        self._routes: list[tuple[str, str, list[Answer]]] = []
        self._lock = threading.Lock()

    def on(
        self,
        method: str,
        url: str,
        answer: Union[Answer, Sequence[Answer], None] = None,
        *,
        status: int = 200,
        json: Any = None,
        content: Union[bytes, str, Sequence[Piece]] = b"",
        headers: Optional[HeaderSource] = None,
    ) -> Self:
        """Set the response for a method and a URL.

        A later call for the same route replaces the earlier one.

        Args:
            method: The HTTP method.
            url: A path, or an absolute URL to match the origin too. The query
                is compared only if it is given.
            answer: A `MockResponse`, an exception to raise, a function of the
                request, or a list of them to give in turn. The last one of a
                list is repeated. Without it, the other arguments are used.
            status: The HTTP status.
            json: Data to send as JSON.
            content: The raw body, or a list of pieces that arrive one by one.
            headers: The header fields.

        Returns:
            The transport, to add more routes.
        """
        if answer is None:
            answer = MockResponse(status, json, content, headers or {})
        answers = list(answer) if isinstance(answer, Sequence) else [answer]
        if not answers:
            raise ValueError("the list of answers is empty")
        self._routes = [r for r in self._routes if r[:2] != (method, url)]
        self._routes.append((method, url, answers))
        return self

    def _answer(self, request: Request, body: BodyContent) -> MockResponse:
        """Record a request, and return its answer or raise it."""
        recorded = request.copy()
        recorded.content = b"".join(body) if isinstance(body, Content) else body
        with self._lock:
            self.requests.append(recorded)
            answer = self._find(request)
        if callable(answer):
            answer = answer(recorded)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def _find(self, request: Request) -> Answer:
        """Return the next answer of the route that fits a request."""
        for method, url, answers in self._routes:
            if method == request.method and _matches(url, request.url):
                return answers.pop(0) if len(answers) > 1 else answers[0]
        routes = "\n".join(f"  {m} {u}" for m, u, _ in self._routes) or "  (none)"
        raise AssertionError(f"no route for {request.describe()}; routes:\n{routes}")


class MockTransport(BaseMockTransport):
    """A transport that replays canned responses and records the requests.

    A request that matches no route fails the test with an `AssertionError`.

    Attributes:
        requests: The requests so far, after authentication. Their content has
            been read into ``bytes``.
        closed: Whether the transport was closed.
    """

    def send(self, request: Request) -> Response:
        """Return the canned response for a request."""
        status, headers, pieces = _parts(
            self._answer(request, request.content), request
        )
        return Response(status, headers, _play(pieces), request=request)

    def close(self) -> None:
        """Remember that the transport was closed."""
        self.closed = True

    def __enter__(self) -> MockTransport:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class AsyncMockTransport(BaseMockTransport):
    """A transport for asynchronous clients that replays canned responses.

    It works like `MockTransport`. Each call lets other tasks run once, as a real
    connection would.

    Attributes:
        requests: The requests so far, after authentication. Their content has
            been read into ``bytes``.
        closed: Whether the transport was closed.
    """

    async def send(self, request: Request) -> AsyncResponse:
        """Return the canned response for a request."""
        await _take_turns()
        body = request.content
        if isinstance(body, AsyncContent):
            body = b"".join([piece async for piece in body])
        status, headers, pieces = _parts(self._answer(request, body), request)
        return AsyncResponse(status, headers, _async_play(pieces), request=request)

    async def close(self) -> None:
        """Remember that the transport was closed."""
        self.closed = True

    async def __aenter__(self) -> AsyncMockTransport:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()


def _matches(pattern: str, url: str) -> bool:
    """Tell whether a route fits a URL."""
    wanted, given = urlsplit(pattern), urlsplit(url)
    if wanted.netloc and wanted[:2] != given[:2]:
        return False
    if wanted.query and wanted.query != given.query:
        return False
    return (wanted.path or "/") == (given.path or "/")


def _parts(answer: MockResponse, request: Request) -> tuple[int, Headers, list[Piece]]:
    """Return the status, the headers and the body of a canned answer."""
    headers = Headers(answer.headers)
    content = answer.content
    if answer.json is not None:
        content = jsonlib.dumps(answer.json).encode()
        headers.setdefault("Content-Type", "application/json")
    if isinstance(content, str):
        content = content.encode()
    pieces: list[Piece] = [content] if isinstance(content, bytes) else list(content)
    if request.method == "HEAD":
        pieces = []
    return answer.status, headers, pieces


def _play(pieces: Iterable[Piece]) -> Iterator[bytes]:
    """Hand over the pieces one by one, and raise the exceptions."""
    for piece in pieces:
        if isinstance(piece, Exception):
            raise piece
        yield piece


async def _async_play(pieces: Iterable[Piece]) -> AsyncIterator[bytes]:
    """Hand over the pieces one by one, and let other tasks run in between."""
    for piece in _play(pieces):
        await _take_turns()
        yield piece


async def _take_turns() -> None:
    """Let other tasks run once."""
    import anyio

    await anyio.sleep(0)


class FakeClock(Clock):
    """A clock that moves only when someone waits or it is told to.

    Attributes:
        sleeps: How long each wait was, in seconds.
    """

    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self.sleeps: list[float] = []
        self._now = start

    def monotonic(self) -> float:
        """Return the fake time."""
        return self._now

    def time(self) -> float:
        """Return the fake time, in seconds since the epoch."""
        return self._now

    def sleep(self, seconds: float) -> None:
        """Record a wait and move the time."""
        self.sleeps.append(seconds)
        self._now += seconds

    async def async_sleep(self, seconds: float) -> None:
        """Record a wait, move the time, and let other tasks run once."""
        self.sleep(seconds)
        await _take_turns()

    def advance(self, seconds: float) -> None:
        """Move the time without recording a wait."""
        self._now += seconds


@contextlib.contextmanager
def fake_clock() -> Iterator[FakeClock]:
    """Replace the clock of the library, so that retries do not wait.

    It affects retries, ``Retry-After``, `Response.wait` and deadlines in every
    thread. It does not affect socket timeouts or your own ``time.sleep()``.
    """
    clock = FakeClock()
    previous = set_clock(clock)
    try:
        yield clock
    finally:
        set_clock(previous)


Handler = Callable[[socket.socket], object]


class ScriptServer:
    """A server on 127.0.0.1 whose every byte is decided by the test.

    It reads each request in full, and then calls a handler with the socket. The
    handler writes the raw response and may stall, send half of it, or return
    early to hang up.

    Use it as a context manager. An exception in a handler is raised at the end
    of the block.

    Args:
        *handlers: One for each connection, in order. The last one is repeated.
        ssl_context: Makes it an HTTPS server.

    Attributes:
        requests: The raw bytes of each request.
    """

    def __init__(
        self, *handlers: Handler, ssl_context: Optional[ssl.SSLContext] = None
    ) -> None:
        if not handlers:
            raise ValueError("a ScriptServer needs at least one handler")
        self.requests: list[bytes] = []
        self._handlers = list(handlers)
        self._context = ssl_context
        self._errors: list[BaseException] = []
        self._stopping = threading.Event()
        self._workers: list[threading.Thread] = []
        self._socket = socket.create_server(("127.0.0.1", 0))
        self._socket.settimeout(0.05)
        self._thread = threading.Thread(target=self._accept, daemon=True)

    @property
    def url(self) -> str:
        """The base URL of the server."""
        scheme = "https" if self._context else "http"
        host = "localhost" if self._context else "127.0.0.1"
        return f"{scheme}://{host}:{self._socket.getsockname()[1]}"

    def __enter__(self) -> ScriptServer:
        self._thread.start()
        return self

    def __exit__(self, kind: Any, error: object, trace: object) -> None:
        self._stopping.set()
        self._thread.join(5)
        for worker in self._workers:
            worker.join(5)
        self._socket.close()
        if kind is None and self._errors:
            raise self._errors[0]

    def _accept(self) -> None:
        """Accept connections until the server stops."""
        while not self._stopping.is_set():
            try:
                connection, _ = self._socket.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            handler = self._handlers[0]
            if len(self._handlers) > 1:
                del self._handlers[0]
            worker = threading.Thread(
                target=self._serve, args=(connection, handler), daemon=True
            )
            self._workers.append(worker)
            worker.start()

    def _serve(self, connection: socket.socket, handler: Handler) -> None:
        """Read one request and let the handler answer it."""
        connection.settimeout(5)
        try:
            if self._context is not None:
                connection = self._context.wrap_socket(connection, server_side=True)
        except OSError:
            # The client did not accept the certificate, or sent none.
            connection.close()
            return
        with connection:
            try:
                request = read_request(connection)
            except OSError:
                return
            if not request:
                return
            self.requests.append(request)
            try:
                handler(connection)
            except (BrokenPipeError, ConnectionResetError):
                # The client may hang up at any time.
                return
            except BaseException as error:
                self._errors.append(error)


def read_request(connection: socket.socket) -> bytes:
    """Read one HTTP/1.1 request from a socket, with its body.

    Returns:
        The raw bytes, which end early if the client hangs up.
    """
    data = b""
    while b"\r\n\r\n" not in data:
        piece = connection.recv(65536)
        if not piece:
            return data
        data += piece
    head, _, body = data.partition(b"\r\n\r\n")
    lines = [line.partition(b":") for line in head.lower().split(b"\r\n")[1:]]
    fields = {name.strip(): value.strip() for name, _, value in lines}
    if fields.get(b"transfer-encoding") == b"chunked":
        while not body.endswith(b"0\r\n\r\n"):
            piece = connection.recv(65536)
            if not piece:
                break
            body += piece
    elif b"content-length" in fields:
        size = int(fields[b"content-length"])
        while len(body) < size:
            piece = connection.recv(65536)
            if not piece:
                break
            body += piece
    return head + b"\r\n\r\n" + body


def reply(
    body: bytes = b"", status: str = "200 OK", headers: Iterable[str] = ()
) -> Handler:
    """Return a handler that sends a complete response and hangs up.

    Args:
        body: The raw body.
        status: The status code and reason.
        headers: Header lines, such as ``"Content-Type: application/json"``.
    """
    lines = [
        f"HTTP/1.1 {status}",
        f"Content-Length: {len(body)}",
        "Connection: close",
        *headers,
    ]
    data = "\r\n".join(lines).encode() + b"\r\n\r\n" + body

    def handler(connection: socket.socket) -> None:
        connection.sendall(data)

    return handler


__all__ = [
    "AsyncMockTransport",
    "FakeClock",
    "MockResponse",
    "MockTransport",
    "ScriptServer",
    "fake_clock",
    "read_request",
    "reply",
    "assert_same_api",
]
