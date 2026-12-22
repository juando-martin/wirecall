# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""The transport over httpx2, and the encoders that it provides."""

from __future__ import annotations

import logging
import ssl
from collections.abc import AsyncIterator, Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Optional, Union
from urllib.parse import urlsplit

import httpx2

from .._content import AsyncContent, Content, FileWindow
from .._errors import (
    ConnectError,
    ConnectTimeout,
    DecodeError,
    PoolTimeout,
    RequestTimeout,
    TransportError,
    WirecallError,
)
from .._sentinels import Unset

if TYPE_CHECKING:
    from .._messages import AsyncResponse, Request, Response

_quiet: ContextVar[bool] = ContextVar("wirecall_quiet", default=False)


def _not_ours(record: logging.LogRecord) -> bool:
    """Drop the records made while a transport of this library is working."""
    return not _quiet.get()


# httpx2 logs full URLs and httpcore2 logs response headers, secrets included.
# Filters do not apply to child loggers, so each one needs its own.
for _name in (
    "httpx2",
    "httpcore2.connection",
    "httpcore2.http11",
    "httpcore2.http2",
    "httpcore2.proxy",
    "httpcore2.socks",
):
    logging.getLogger(_name).addFilter(_not_ours)


@contextmanager
def _silence() -> Iterator[None]:
    """Silence the loggers of the backend in this thread."""
    token = _quiet.set(True)
    try:
        yield
    finally:
        _quiet.reset(token)


def normalize_url(url: str) -> str:
    """Return the URL exactly as httpx2 would send it, without a fragment.

    Raises:
        ValueError: The URL is not an absolute HTTP URL, or has user info.
    """
    try:
        parsed = httpx2.URL(url)
    except httpx2.InvalidURL as error:
        raise ValueError(f"invalid URL: {error}") from None
    if parsed.scheme not in ("http", "https") or not parsed.host:
        raise ValueError("the URL must be absolute and use http or https")
    if parsed.userinfo:
        raise ValueError("the URL must not contain a user name or password; use auth")
    return str(parsed.copy_with(fragment=None))


def encode_form(fields: Iterable[tuple[str, str]]) -> bytes:
    """Encode fields as ``application/x-www-form-urlencoded``."""
    data: dict[str, Any] = {}
    for name, value in fields:
        data.setdefault(name, []).append(value)
    return httpx2.Request("POST", "http://form/", data=data).read()


class _Part:
    """The file interface that the multipart encoder of httpx2 needs."""

    def __init__(self, window: FileWindow) -> None:
        self._window = window
        self._length = window.length()
        self._position = 0

    def read(self, size: int = -1) -> bytes:
        """Read from the part and keep track of the position."""
        data = self._window.read(size)
        self._position += len(data)
        return data


class _SeekablePart(_Part):
    """A part whose size is known; offset 0 is the start of the window."""

    def seek(self, offset: int, whence: int = 0) -> int:
        """Move within the part. httpx2 uses only its start and end."""
        if whence == 2:
            self._position = (self._length or 0) + offset
        else:
            self._position = offset
            self._window.rewind()
        return self._position

    def tell(self) -> int:
        """Return the position within the part."""
        return self._position


MultipartFile = tuple[str, str, Union[bytes, FileWindow], Optional[str]]


def multipart_stream(
    fields: Iterable[tuple[str, str, Optional[str]]],
    files: Iterable[MultipartFile],
    boundary: str,
) -> tuple[Optional[int], Iterator[bytes]]:
    """Encode a multipart body.

    Args:
        fields: Name, text and media type, if it has one, of each field.
        files: Name, file name, content and media type of each file.
        boundary: The text that separates the parts.

    Returns:
        The size in bytes, or ``None`` if a file has no known size, and the
        pieces of the body.
    """
    # Fields are parts without a file name, so that they can have a media type, and
    # a form without any file is possible.
    parts: list[Any] = [
        (name, (None, value.encode("utf-8"), media_type))
        for name, value, media_type in fields
    ]
    for name, filename, content, media_type in files:
        source: Any = content
        if isinstance(content, FileWindow):
            source = (_SeekablePart if content.seekable else _Part)(content)
        parts.append((name, (filename, source, media_type)))
    request = httpx2.Request(
        "POST",
        "http://multipart/",
        files=parts,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    length = request.headers.get("content-length")
    stream: Any = request.stream
    return (int(length) if length else None), iter(stream)


def _translate(error: Exception, request: Request) -> WirecallError:
    """Return the exception of this library for one of httpx2."""
    kinds: list[tuple[type[Exception], type[WirecallError]]] = [
        (httpx2.ConnectTimeout, ConnectTimeout),
        (httpx2.PoolTimeout, PoolTimeout),
        (httpx2.TimeoutException, RequestTimeout),
        (httpx2.ConnectError, ConnectError),
        (httpx2.ProxyError, ConnectError),
        (httpx2.DecodingError, DecodeError),
    ]
    matches = [target for source, target in kinds if isinstance(error, source)]
    target = matches[0] if matches else TransportError
    reason = str(error) or type(error).__name__
    if target is PoolTimeout:
        reason = (
            "no free connection in the pool; there are streams left open, or more "
            "calls at once than connections"
        )
    return target(f"{request.describe()}: {reason}")


def _plain_content(content: Content) -> Any:
    """Return what `httpx2.Client` can send."""
    return iter(content)


def _convert(
    client: Union[httpx2.Client, httpx2.AsyncClient],
    request: Request,
    pool: Optional[float],
    cookies: bool,
    wrap: Callable[[Content], Any],
) -> tuple[httpx2.Request, dict[str, Optional[float]]]:
    """Return the request of httpx2, and its timeouts, which can be changed.

    Args:
        client: The client that will send it.
        request: The request of this library.
        pool: Seconds to wait for a free connection.
        cookies: Whether to add the cookies of the client.
        wrap: Makes an iterable for a body that is not plain bytes.
    """
    from .._messages import split_timeout

    connect, read = split_timeout(request.timeout)
    timeouts = {"connect": connect, "read": read, "write": read, "pool": pool}
    headers = request.headers.copy()
    if "Accept-Encoding" not in headers:
        accepted = client.headers.get("accept-encoding", "gzip, deflate")
        headers["Accept-Encoding"] = accepted
    content: Any = request.content
    if isinstance(content, Content):
        if content.length is not None:
            headers["Content-Length"] = str(content.length)
        content = wrap(content)
    raw = httpx2.Request(
        request.method,
        request.url,
        headers=headers.pairs(),
        content=content,
        extensions={"timeout": timeouts},
    )
    # Request() upper-cases the method; HTTP methods are case-sensitive.
    raw.method = request.method
    if cookies:
        client.cookies.set_cookie_header(raw)
    return raw, timeouts


def _lift(
    request: Request, timeouts: dict[str, Optional[float]]
) -> Optional[Callable[[], None]]:
    """Return a function that gives a stream its own read timeout back.

    The deadline had shortened it, but a stream may outlive the deadline.
    httpcore2 reads the value again when the body is first read.
    """
    later = request._stream_read_timeout
    if isinstance(later, Unset):
        return None
    return lambda: timeouts.update(read=later)


def _shorten(timeouts: dict[str, Optional[float]]) -> Callable[[float], None]:
    """Return a function that limits the wait for the body to the time left.

    The time that the headers took is gone then. Like the function of `_lift`, it
    works until the body is first read.
    """

    def shorten(left: float) -> None:
        read = timeouts["read"]
        timeouts["read"] = left if read is None else min(read, left)

    return shorten


def _client_settings(
    verify: Union[bool, ssl.SSLContext],
    proxy: Optional[str],
    limits: Any,
    http2: bool,
    client: Any,
) -> dict[str, Any]:
    """Return the arguments for a new httpx2 client."""
    if client is not None:
        if verify is not True or proxy or limits or http2:
            raise TypeError("client= cannot be combined with connection settings")
        return {}
    settings = {"limits": limits} if limits is not None else {}
    return {"verify": verify, "proxy": proxy, "http2": http2, **settings}


class HttpxTransport:
    """The default transport, built on httpx2.

    It can be shared between threads and between clients. It is a context
    manager that closes its connections. It honours the proxy settings of the
    environment but does not read ``.netrc``.

    Args:
        verify: Whether to check server certificates, or an `ssl.SSLContext` to
            set a private certificate authority or a client certificate.
        proxy: The URL of a proxy to use for every request.
        limits: The sizes of the connection pool, as ``httpx2.Limits``.
        http2: Whether to offer HTTP/2, which needs the ``h2`` package.
        cookies: Whether to keep cookies and send them back. The cookies belong
            to the transport, so do not share it between users. A client with a
            `Cache` then needs its ``key``.
        client: An ``httpx2.Client`` to use instead. You close it, and the
            other arguments must not be given.
    """

    def __init__(
        self,
        *,
        verify: Union[bool, ssl.SSLContext] = True,
        proxy: Optional[str] = None,
        limits: Any = None,
        http2: bool = False,
        cookies: bool = False,
        client: Any = None,
    ) -> None:
        settings = _client_settings(verify, proxy, limits, http2, client)
        self._owns_client = client is None
        self._cookies = cookies
        self.keeps_cookies = cookies
        self._client: httpx2.Client = client or httpx2.Client(**settings)

    def send(self, request: Request) -> Response:
        """Send a request and return the response with its body unread.

        Raises:
            ConnectError: Nothing was sent.
            TransportError: No response arrived.
        """
        from .._messages import Response, split_timeout

        connect, _ = split_timeout(request.timeout)
        with _silence():
            try:
                raw, timeouts = _convert(
                    self._client, request, connect, self._cookies, _plain_content
                )
                answer = self._client.send(
                    raw, stream=True, auth=None, follow_redirects=False
                )
            except (httpx2.HTTPError, httpx2.InvalidURL) as error:
                raise _translate(error, request) from error
        response = Response(
            answer.status_code,
            answer.headers.multi_items(),
            self._body(answer, request),
            request=request,
            close=lambda: self._release(answer),
        )
        response._lift_timeout = _lift(request, timeouts)
        response._shorten_timeout = _shorten(timeouts)
        return response

    def _body(self, answer: httpx2.Response, request: Request) -> Iterator[bytes]:
        """Yield the decompressed body as it arrives."""
        pieces = answer.iter_bytes()
        while True:
            with _silence():
                try:
                    piece = next(pieces)
                except StopIteration:
                    return
                except httpx2.HTTPError as error:
                    raise _translate(error, request) from error
            yield piece

    def _release(self, answer: httpx2.Response) -> None:
        """Close a response without letting an error of the socket escape."""
        with _silence():
            try:
                answer.close()
            except httpx2.HTTPError:
                pass

    def close(self) -> None:
        """Close all connections, unless the httpx2 client is yours."""
        if self._owns_client:
            with _silence():
                self._client.close()

    def __enter__(self) -> HttpxTransport:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class _Upload:
    """Reads a body in a worker thread, because files block.

    It is not a generator, so nothing is left to close if sending stops early.
    """

    def __init__(self, content: Content) -> None:
        self._pieces = iter(content)

    def __aiter__(self) -> _Upload:
        return self

    async def __anext__(self) -> bytes:
        import anyio.to_thread

        # StopIteration cannot leave a worker thread, so None marks the end.
        # After a cancellation nobody needs the piece, so do not wait for it.
        piece = await anyio.to_thread.run_sync(
            next, self._pieces, None, abandon_on_cancel=True
        )
        if piece is None:
            raise StopAsyncIteration
        return piece


def _async_content(content: Content) -> Any:
    """Return what `httpx2.AsyncClient` can send."""
    return aiter(content) if isinstance(content, AsyncContent) else _Upload(content)


class AsyncHttpxTransport:
    """The default transport of asynchronous clients, built on httpx2.

    It can be shared between clients and tasks of one event loop. It is an
    asynchronous context manager that closes its connections. It honours the proxy
    settings of the environment but does not read ``.netrc``.

    Args:
        verify: Whether to check server certificates, or an `ssl.SSLContext` to
            set a private certificate authority or a client certificate.
        proxy: The URL of a proxy to use for every request.
        limits: The sizes of the connection pool, as ``httpx2.Limits``. By default
            it has 100 connections.
        http2: Whether to offer HTTP/2, which needs the ``h2`` package.
        cookies: Whether to keep cookies and send them back. The cookies belong
            to the transport, so do not share it between users. A client with a
            `Cache` then needs its ``key``.
        pool_timeout: Seconds to wait for a free connection when all are in use.
            The deadline of a call can shorten it. ``None`` sets no other limit.
        client: An ``httpx2.AsyncClient`` to use instead. You close it, and the
            connection settings must not be given.
    """

    def __init__(
        self,
        *,
        verify: Union[bool, ssl.SSLContext] = True,
        proxy: Optional[str] = None,
        limits: Any = None,
        http2: bool = False,
        cookies: bool = False,
        pool_timeout: Optional[float] = 60.0,
        client: Any = None,
    ) -> None:
        settings = _client_settings(verify, proxy, limits, http2, client)
        self._owns_client = client is None
        self._cookies = cookies
        self.keeps_cookies = cookies
        self._pool_timeout = pool_timeout
        self._client: httpx2.AsyncClient = client or httpx2.AsyncClient(**settings)

    async def send(self, request: Request) -> AsyncResponse:
        """Send a request and return the response with its body unread.

        Raises:
            ConnectError: Nothing was sent.
            TransportError: No response arrived.
        """
        from .._messages import AsyncResponse

        pool, deadline = self._pool_timeout, request._deadline
        if deadline is not None:
            left = deadline.remaining()
            pool = left if pool is None else min(pool, left)
        with _silence():
            try:
                raw, timeouts = _convert(
                    self._client, request, pool, self._cookies, _async_content
                )
                answer = await self._client.send(
                    raw, stream=True, auth=None, follow_redirects=False
                )
            except (httpx2.HTTPError, httpx2.InvalidURL) as error:
                raise _translate(error, request) from error
        response = AsyncResponse(
            answer.status_code,
            answer.headers.multi_items(),
            self._body(answer, request),
            request=request,
            close=lambda: self._release(answer),
        )
        response._lift_timeout = _lift(request, timeouts)
        response._shorten_timeout = _shorten(timeouts)
        return response

    async def _body(
        self, answer: httpx2.Response, request: Request
    ) -> AsyncIterator[bytes]:
        """Yield the decompressed body as it arrives."""
        pieces: Any = answer.aiter_bytes()
        try:
            while True:
                # The logs must not stay silenced while this waits at `yield`.
                with _silence():
                    try:
                        piece = await anext(pieces, None)
                    except httpx2.HTTPError as error:
                        raise _translate(error, request) from error
                if piece is None:
                    return
                yield piece
        finally:
            with _silence():
                await pieces.aclose()

    async def _release(self, answer: httpx2.Response) -> None:
        """Close a response without letting an error of the socket escape."""
        with _silence():
            try:
                await answer.aclose()
            except httpx2.HTTPError:
                pass

    async def close(self) -> None:
        """Close all connections, unless the httpx2 client is yours."""
        if self._owns_client:
            with _silence():
                await self._client.aclose()

    async def __aenter__(self) -> AsyncHttpxTransport:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()


def has_userinfo(url: str) -> bool:
    """Tell whether a URL has a user name or a password."""
    return "@" in urlsplit(url).netloc
