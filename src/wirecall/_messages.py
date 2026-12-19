# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""Requests and responses, independent of the HTTP backend."""

from __future__ import annotations

import codecs
import email.utils
import json
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional, TypeVar, Union, overload
from urllib.parse import quote, unquote_plus, urljoin, urlsplit

from ._clock import Deadline, get_clock
from ._content import BodyContent, Content, as_content
from ._errors import (
    BodyNotReplayable,
    DeadlineExceeded,
    DecodeError,
    HTTPError,
    RequestTimeout,
    ResponseTooLarge,
    TransportError,
    default_error,
)
from ._headers import Headers, HeaderSource, redact_headers, redact_url
from ._lines import iter_lines
from ._sentinels import UNSET, Unset
from .backends import normalize_url

if TYPE_CHECKING:
    from ._converter import ConverterProtocol
    from ._endpoint import Endpoint

T = TypeVar("T")

Timeout = Union[float, tuple[Optional[float], Optional[float]], None]
"""Seconds for every wait, or a ``(connect, read)`` pair; ``None`` is forever."""

ERROR_BODY_LIMIT = 1024 * 1024
DRAIN_LIMIT = 64 * 1024
DEFAULT_LINE_LIMIT = 10 * 1024 * 1024


@dataclass(frozen=True)
class Limits:
    """Sizes that apply to a response."""

    max_response_size: Optional[int] = None
    max_line_length: Optional[int] = DEFAULT_LINE_LIMIT
    error_body_chars: int = 0


def split_timeout(timeout: Timeout) -> tuple[Optional[float], Optional[float]]:
    """Return the connect and read parts of a timeout."""
    if isinstance(timeout, tuple):
        connect, read = timeout
        return connect, read
    return timeout, timeout


def origin_of(url: str) -> tuple[str, str, Optional[int]]:
    """Return the scheme, host and port of a URL."""
    parts = urlsplit(url)
    if not parts.netloc.isascii():
        # Requests carry the encoded form of an international host name.
        host = parts.netloc.rpartition("@")[2]
        parts = urlsplit(normalize_url(f"{parts.scheme}://{host}"))
    scheme = parts.scheme.lower()
    port = parts.port or {"http": 80, "https": 443}.get(scheme)
    return scheme, (parts.hostname or "").lower(), port


class Request:
    """A request that is ready to be sent.

    Generator endpoints and `Auth` objects may change it before they yield it.

    Args:
        method: The HTTP method, sent as written.
        url: The absolute URL. It is normalized when it is set, so that it is
            exactly the URL that will be sent.
        headers: The header fields.
        content: The body: bytes, a binary file, a `pathlib.Path`, or an
            iterable of bytes.
        timeout: Seconds for each wait, or a ``(connect, read)`` pair.

    Attributes:
        method: The HTTP method.
        headers: The header fields, which can be changed in place.
        timeout: The limit for each wait.
        endpoint: The endpoint that made the request, or ``None`` if it comes
            from `Client.request`.
    """

    def __init__(
        self,
        method: str,
        url: str,
        *,
        headers: HeaderSource = (),
        content: Any = None,
        timeout: Timeout = None,
    ) -> None:
        self.method = method
        self.url = url
        self.headers = Headers(headers)
        self.content = content
        self.timeout: Timeout = timeout
        self.endpoint: Optional[Endpoint] = None
        self._deadline: Optional[Deadline] = None
        self._converter: Optional[ConverterProtocol] = None
        self._secret_headers: frozenset[str] = frozenset()
        self._secret_query: frozenset[str] = frozenset()
        # Set by the client; see _send.py.
        self._settings: Any = None
        self._owner: Any = None
        self._trusted_headers: frozenset[str] = frozenset()
        self._stream_read_timeout: Union[float, Unset, None] = UNSET

    @property
    def url(self) -> str:
        """The absolute URL, with its query."""
        return self._url

    @url.setter
    def url(self, value: str) -> None:
        self._url = normalize_url(value)

    @property
    def content(self) -> BodyContent:
        """The body, as ``bytes``, ``None``, or an object that yields ``bytes``.

        Any raw body can be assigned; see the class arguments.
        """
        return self._content

    @content.setter
    def content(self, value: Any) -> None:
        self._content = as_content(value)

    @property
    def replayable(self) -> bool:
        """Whether the body can be read more than once."""
        return not isinstance(self._content, Content) or self._content.replayable

    @property
    def deadline(self) -> Optional[float]:
        """Seconds allowed for the whole call, or ``None`` for no limit."""
        return self._deadline.seconds if self._deadline else None

    def iter_content(self) -> Iterator[bytes]:
        """Yield the body in pieces, for example to sign it.

        Raises:
            BodyNotReplayable: The body could not be sent after reading it.
        """
        if not self.replayable:
            raise BodyNotReplayable(
                "this request body can be read only once, so it cannot be signed"
            )
        if isinstance(self._content, Content):
            yield from self._content
        elif self._content is not None:
            yield self._content

    def set_query(self, name: str, value: Optional[str]) -> None:
        """Set a query parameter, replacing the ones with the same name.

        Args:
            name: The name of the parameter, not encoded.
            value: The value, not encoded; ``None`` removes the parameter.
        """
        parts = urlsplit(self._url)
        items = [
            item
            for item in parts.query.split("&")
            if item and unquote_plus(item.partition("=")[0]) != name
        ]
        if value is not None:
            items.append(f"{quote(name, safe='')}={quote(value, safe='')}")
        self.url = parts._replace(query="&".join(items)).geturl()

    def set_json(self, obj: Any) -> None:
        """Replace the body with an object encoded as JSON.

        Args:
            obj: A model, or any data that the converter of the client can send.
        """
        converter = self._converter or _default_converter()
        data = converter.unstructure(obj, partial=self.method == "PATCH")
        self.content = converter.dump_json(data)
        self.headers["Content-Type"] = "application/json"

    def copy(self) -> Request:
        """Return a copy with its own headers. The body is shared."""
        new = object.__new__(Request)
        new.__dict__.update(self.__dict__)
        new.headers = self.headers.copy()
        return new

    def describe(self) -> str:
        """Return the method and the URL, with secrets hidden."""
        return f"{self.method} {redact_url(self._url, self._secret_query)}"

    def __repr__(self) -> str:
        headers = redact_headers(self.headers, self._secret_headers)
        return f"<Request {self.describe()} headers={headers!r}>"


class Response:
    """A response of the server.

    It is a context manager that closes itself. The body of a streamed response
    is read when it is first needed.

    Args:
        status_code: The HTTP status.
        headers: The header fields.
        content: The decoded body, whole or in pieces.
        request: The request that was sent.
        close: Called once when the connection is no longer needed.

    Attributes:
        status_code: The HTTP status.
        headers: The header fields.
        request: The request as it was sent, after authentication.
    """

    def __init__(
        self,
        status_code: int,
        headers: HeaderSource = (),
        content: Union[bytes, Iterable[bytes]] = b"",
        *,
        request: Optional[Request] = None,
        close: Optional[Callable[[], None]] = None,
    ) -> None:
        self.status_code = status_code
        self.headers = Headers(headers)
        self.request = request or Request("GET", "http://unknown/")
        self._content: Optional[bytes] = None
        self._raw: Iterator[bytes] = iter(())
        if isinstance(content, bytes):
            self._content = content
        else:
            self._raw = iter(content)
        self._close = close
        self._closed = False
        self._finished = self._content is not None
        self._kept = False
        self._deadline = self.request._deadline
        self._limits = Limits()
        self._parser: Optional[Callable[[Response, Any], Any]] = None
        self._error_factory: Callable[[Response], HTTPError] = default_error
        self._checks_redirects = True
        # Set by a transport that had to shorten the read timeout.
        self._lift_timeout: Optional[Callable[[], None]] = None

    @property
    def url(self) -> str:
        """The URL that answered, after any redirects."""
        return self.request.url

    def describe(self) -> str:
        """Return the method and the URL, with secrets hidden."""
        return self.request.describe()

    # -- body -----------------------------------------------------------------

    def _pieces(self) -> Iterator[bytes]:
        """Yield the rest of the body as it arrives, within the deadline."""
        if self._content is not None:
            if self._content:
                yield self._content
            return
        if self._closed and not self._finished:
            raise TransportError(
                f"{self.describe()}: the response was closed before its body was read"
            )
        try:
            while True:
                if self._deadline is not None and self._deadline.expired():
                    raise DeadlineExceeded(
                        f"{self.describe()}: the deadline of "
                        f"{self._deadline.seconds:g} s passed while reading the body"
                    )
                try:
                    piece = next(self._raw)
                except StopIteration:
                    break
                except RequestTimeout as error:
                    if self._deadline is not None and self._deadline.expired():
                        raise DeadlineExceeded(str(error)) from error
                    raise
                if piece:
                    yield piece
        except GeneratorExit:
            raise
        except BaseException:
            self.close()
            raise
        self._finished = True
        self.close()

    def read(self) -> bytes:
        """Read the rest of the body into memory and return it.

        Raises:
            ResponseTooLarge: The body is over ``max_response_size``.
            TransportError: The body was cut off.
        """
        if self._content is None:
            limit = self._limits.max_response_size
            data = bytearray()
            for piece in self._pieces():
                data += piece
                if limit is not None and len(data) > limit:
                    self.close()
                    raise ResponseTooLarge(
                        f"{self.describe()}: the body is over {limit} bytes", self
                    )
            self._content = bytes(data)
        return self._content

    def _read_start(self, limit: int) -> bytes:
        """Read up to ``limit`` bytes, drop the rest and release the connection."""
        if self._content is None:
            data = bytearray()
            for piece in self._pieces():
                data += piece
                if len(data) >= limit:
                    break
            self._content = bytes(data[:limit])
            self._finished = True
            self.close()
        return self._content

    def _read_error(self) -> None:
        """Read the start of an error body, or nothing if it is broken.

        The status is known, and it matters more than the body.
        """
        try:
            self._read_start(ERROR_BODY_LIMIT)
        except (TransportError, DecodeError):
            self._content = b""

    def _hand_over(self) -> None:
        """Give the open response to the caller, and end the deadline."""
        self._kept = True
        self._deadline = None
        if self._lift_timeout is not None:
            self._lift_timeout()

    def _drain(self) -> None:
        """Read a short rest so that the connection can be reused; then close."""
        size = 0
        try:
            if self._content is None and not self._closed:
                for piece in self._pieces():
                    size += len(piece)
                    if size > DRAIN_LIMIT:
                        break
        except (TransportError, DecodeError):
            pass
        finally:
            self.close()

    @property
    def content(self) -> bytes:
        """The body after decompression, read into memory if it was not yet."""
        return self.read()

    @property
    def charset(self) -> str:
        """The charset of the Content-Type header, or UTF-8."""
        for item in self.headers.get("content-type", "").split(";")[1:]:
            name, _, value = item.partition("=")
            if name.strip().lower() == "charset":
                try:
                    charset = codecs.lookup(value.strip().strip("\"'")).name
                    # Some codecs, such as hex, do not make text.
                    b"x".decode(charset, errors="replace")
                    return charset
                except (LookupError, ValueError):
                    break
        return "utf-8"

    @property
    def text(self) -> str:
        """The body as text. Bytes that cannot be decoded become U+FFFD."""
        return self.content.decode(self.charset, errors="replace")

    def json(self) -> Any:
        """Return the decoded JSON body.

        Raises:
            DecodeError: The body is not JSON.
        """
        try:
            return json.loads(self.content)
        except ValueError as error:
            raise DecodeError(
                f"{self.describe()}: the body is not JSON: {error}", self
            ) from error

    def iter_bytes(self, chunk_size: Optional[int] = None) -> Iterator[bytes]:
        """Yield the body as it arrives, without waiting to fill a chunk.

        Args:
            chunk_size: The largest piece to yield; ``None`` for no maximum.
        """
        for piece in self._pieces():
            if chunk_size is None or len(piece) <= chunk_size:
                yield piece
            else:
                for start in range(0, len(piece), chunk_size):
                    yield piece[start : start + chunk_size]

    def iter_lines(self) -> Iterator[str]:
        r"""Yield each line as soon as it is complete, without its ending.

        Lines end with ``\n`` or ``\r\n`` only.

        Raises:
            ResponseTooLarge: A line is over ``max_line_length``.
        """
        limit = self._limits.max_line_length
        try:
            yield from iter_lines(self._pieces(), self.charset, limit)
        except OverflowError as error:
            self.close()
            raise ResponseTooLarge(f"{self.describe()}: {error}", self) from None

    # -- result ---------------------------------------------------------------

    @overload
    def parse(self, tp: type[T], *, check: bool = True) -> T: ...
    @overload
    def parse(self, tp: Any, *, check: bool = True) -> Any: ...
    def parse(self, tp: Any, *, check: bool = True) -> Any:
        """Check the status, then read the body as a type.

        Args:
            tp: Anything that can be the result type of an endpoint.
            check: Whether to raise for an error status or an unfollowed
                redirect. Pass ``False`` to read an error body.

        Returns:
            The value, of type ``tp``.

        Raises:
            HTTPError: The status is an error.
            DecodeError: The body does not fit the type.
        """
        if check:
            self._check_status(redirects=True)
        if self._parser is None:
            from ._readers import default_parser

            self._parser = default_parser
        return self._parser(self, tp)

    def _check_status(self, *, redirects: bool) -> None:
        """Raise for 4xx and 5xx, and for 3xx if ``redirects`` is true."""
        if self.status_code >= 400 or (redirects and 300 <= self.status_code < 400):
            self._read_error()
            raise self._error_factory(self)

    def raise_for_status(self) -> None:
        """Raise an `HTTPError` for 4xx, 5xx and unfollowed redirects."""
        self._check_status(redirects=True)

    def retry_after(self, default: float = 0.0) -> float:
        """Return the seconds to wait according to ``Retry-After``.

        Args:
            default: The result if the header is missing or not valid.

        Returns:
            Zero or more seconds. A date in the past gives zero.
        """
        value = self.headers.get("retry-after", "").strip()
        if value.isascii() and value.isdigit():
            return float(value)
        try:
            when = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            return max(0.0, default)
        return max(0.0, when.timestamp() - get_clock().time())

    def wait(self, default: float = 1.0) -> None:
        """Sleep for as long as the server asked in ``Retry-After``.

        Args:
            default: Seconds to sleep if the response has no such header.

        Raises:
            DeadlineExceeded: The wait is longer than the time left. Raised at
                once, without sleeping.
        """
        seconds = self.retry_after(default)
        deadline = self.request._deadline
        if deadline is not None and seconds >= deadline.remaining():
            raise DeadlineExceeded(
                f"{self.describe()}: waiting {seconds:g} s would pass the deadline "
                f"of {deadline.seconds:g} s"
            )
        get_clock().sleep(seconds)

    def resolve(self, link: str) -> str:
        """Return a link of this response as an absolute URL.

        Args:
            link: An absolute or relative URL, such as one to the next page.
        """
        return urljoin(self.url, link)

    # -- life cycle -----------------------------------------------------------

    def close(self) -> None:
        """Release the connection. The rest of the body is lost."""
        if not self._closed:
            self._closed = True
            if self._close is not None:
                self._close()

    def __enter__(self) -> Response:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"<Response {self.status_code} {self.describe()}>"


def _default_converter() -> ConverterProtocol:
    """Return a plain converter, for messages made without a client."""
    from ._converter import Converter

    return Converter()
