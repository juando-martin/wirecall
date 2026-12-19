# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The transport over httpx2, and the encoders that it provides."""

from __future__ import annotations

import logging
import ssl
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Optional, Union
from urllib.parse import urlsplit

import httpx2

from .._content import Content, FileWindow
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
    from .._messages import Request, Response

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
    fields: Iterable[tuple[str, str]], files: Iterable[MultipartFile], boundary: str
) -> tuple[Optional[int], Iterator[bytes]]:
    """Encode a multipart body.

    Args:
        fields: Names and text values.
        files: Name, file name, content and media type of each file.
        boundary: The text that separates the parts.

    Returns:
        The size in bytes, or ``None`` if a file has no known size, and the
        pieces of the body.
    """
    data: dict[str, Any] = {}
    for name, value in fields:
        data.setdefault(name, []).append(value)
    parts: list[Any] = []
    for name, filename, content, media_type in files:
        source: Any = content
        if isinstance(content, FileWindow):
            source = (_SeekablePart if content.seekable else _Part)(content)
        parts.append((name, (filename, source, media_type)))
    request = httpx2.Request(
        "POST",
        "http://multipart/",
        data=data,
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
        reason = "no free connection in the pool; are there streams left open?"
    return target(f"{request.describe()}: {reason}")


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
            to the transport, so do not share it between users.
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
        self._owns_client = client is None
        self._cookies = cookies
        if client is not None:
            if verify is not True or proxy or limits or http2:
                raise TypeError("client= cannot be combined with connection settings")
            self._client: httpx2.Client = client
            return
        settings: dict[str, Any] = {"limits": limits} if limits is not None else {}
        self._client = httpx2.Client(
            verify=verify, proxy=proxy, http2=http2, **settings
        )

    def send(self, request: Request) -> Response:
        """Send a request and return the response with its body unread.

        Raises:
            ConnectError: Nothing was sent.
            TransportError: No response arrived.
        """
        from .._messages import Response, split_timeout

        connect, read = split_timeout(request.timeout)
        timeouts = {"connect": connect, "read": read, "write": read, "pool": connect}
        headers = request.headers.copy()
        if "Accept-Encoding" not in headers:
            accepted = self._client.headers.get("accept-encoding", "gzip, deflate")
            headers["Accept-Encoding"] = accepted
        content: Any = request.content
        if isinstance(content, Content):
            if content.length is not None:
                headers["Content-Length"] = str(content.length)
            content = iter(content)
        with _silence():
            try:
                raw = httpx2.Request(
                    request.method,
                    request.url,
                    headers=headers.pairs(),
                    content=content,
                    extensions={"timeout": timeouts},
                )
                # Request() upper-cases the method; HTTP methods are case-sensitive.
                raw.method = request.method
                if self._cookies:
                    self._client.cookies.set_cookie_header(raw)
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
        later = request._stream_read_timeout
        if not isinstance(later, Unset):
            # httpcore2 reads this value again when the body is first read. A
            # stream that outlives the deadline gets its own timeout back.
            response._lift_timeout = lambda: timeouts.update(read=later)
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


def has_userinfo(url: str) -> bool:
    """Tell whether a URL has a user name or a password."""
    return "@" in urlsplit(url).netloc
