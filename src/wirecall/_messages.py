# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Requests and responses, independent of the HTTP backend."""

from __future__ import annotations

import codecs
import email.utils
import json
import logging
from collections.abc import (
    AsyncIterable,
    AsyncIterator,
    Awaitable,
    Callable,
    Generator,
    Iterable,
    Iterator,
)
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional, TypeVar, Union, cast, overload
from urllib.parse import quote, unquote_plus, urljoin, urlsplit

from ._clock import Clock, Deadline, get_clock
from ._content import BodyContent, Content, as_content
from ._core import run
from ._errors import (
    UNREAD,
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
from ._lines import BytePieces, Decoder, EndOfItems, LineSplitter, LineTooLong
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
        # A redirect or a later page, which example responses do not answer.
        self._follow_up = False
        self._deadline: Optional[Deadline] = None
        self._converter: Optional[ConverterProtocol] = None
        self._secret_headers: frozenset[str] = frozenset()
        self._secret_query: frozenset[str] = frozenset()
        # Set by the client; see _send.py.
        self._settings: Any = None
        self._owner: Any = None
        self._trusted_headers: frozenset[str] = frozenset()
        self._stream_read_timeout: Union[float, Unset, None] = UNSET
        self._automatic_key: Optional[str] = None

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


class BodyReader:
    """Reads the body of a response, for any kind of client.

    The coroutines hold all the rules on limits, deadlines and broken bodies. They
    wait only in ``_next_raw`` and ``_release``, which each kind of response defines.
    """

    _content: Optional[bytes]
    _cut: bool
    _problem: Any
    _closed: bool
    _finished: bool
    _deadline: Optional[Deadline]
    _limits: Limits
    _shorten_timeout: Optional[Callable[[float], None]]
    # Called once, when no more of the body will be read.
    _on_end: Optional[Callable[[], None]] = None

    def _ended(self) -> None:
        """Mark it closed, and tell who wants to know."""
        self._closed = True
        if self._on_end is not None:
            self._on_end()

    def describe(self) -> str:
        """Return the method and the URL, with secrets hidden."""
        raise NotImplementedError

    async def _next_raw(self) -> Optional[bytes]:
        """Return what arrives next, or ``None`` at the end of the body."""
        raise NotImplementedError

    async def _release(self) -> None:
        """Release the connection."""
        raise NotImplementedError

    def _check_open(self) -> None:
        """Raise if the body can no longer be read."""
        if self._closed and not self._finished:
            raise TransportError(
                f"{self.describe()}: the response was closed before its body was read"
            )

    async def _fetch_piece(self) -> Optional[bytes]:
        """Return the next piece within the deadline, or ``None`` at the end.

        The response is closed at the end of the body and after any failure.
        """
        try:
            while True:
                if self._deadline is not None and self._deadline.expired():
                    raise DeadlineExceeded(
                        f"{self.describe()}: the deadline of "
                        f"{self._deadline.seconds:g} s passed while reading the body"
                    )
                if self._deadline is not None and self._shorten_timeout is not None:
                    self._shorten_timeout(self._deadline.remaining())
                try:
                    piece = await self._next_raw()
                except RequestTimeout as error:
                    if self._deadline is not None and self._deadline.expired():
                        raise DeadlineExceeded(str(error)) from error
                    raise
                if piece is None:
                    break
                if piece:
                    return piece
        except BaseException:
            await self._shut()
            raise
        self._finished = True
        await self._shut()
        return None

    async def _fetch(self) -> bytes:
        """Read the rest of the body into memory and return it."""
        if self._content is None:
            self._check_open()
            limit = self._limits.max_response_size
            data = bytearray()
            while (piece := await self._fetch_piece()) is not None:
                # Checked before it is added, so that one huge piece is not copied.
                if limit is not None and len(data) + len(piece) > limit:
                    await self._shut()
                    raise ResponseTooLarge(
                        f"{self.describe()}: the body is over {limit} bytes",
                        cast("BaseResponse", self),
                    )
                data += piece
            self._content = bytes(data)
        return self._content

    async def _fetch_error(self) -> None:
        """Read the start of an error body, or nothing if it is broken.

        The status is known, and it matters more than the body. The rest is
        dropped and the connection released.
        """
        if self._content is not None:
            return
        data = bytearray()
        try:
            self._check_open()
            while (piece := await self._fetch_piece()) is not None:
                # Only what is kept is copied.
                room = ERROR_BODY_LIMIT - len(data)
                data += piece[:room]
                if len(data) >= ERROR_BODY_LIMIT:
                    # Whether more would come is not known; waiting to see could
                    # hang, so the body counts as cut.
                    self._cut = True
                    break
            self._content = bytes(data)
            self._finished = True
            await self._shut()
        except (TransportError, DecodeError):
            self._content = b""

    async def _discard(self) -> None:
        """Read a short rest so that the connection can be reused; then close."""
        size = 0
        try:
            if self._content is None and not self._closed:
                while (piece := await self._fetch_piece()) is not None:
                    size += len(piece)
                    if size > DRAIN_LIMIT:
                        break
        except (TransportError, DecodeError):
            pass
        finally:
            await self._shut()

    async def _shut(self) -> None:
        """Release the connection, once."""
        if not self._closed:
            try:
                self._ended()
            finally:
                await self._release()


class BaseResponse(BodyReader):
    """What the responses of synchronous and asynchronous clients share.

    Exceptions and `AsyncAuth` objects get one. Its body has been read, unless
    something else is said. Using one that has not been read raises an error.

    Attributes:
        status_code: The HTTP status.
        headers: The header fields.
        request: The request as it was sent, after authentication.
        from_cache: Whether the body was kept from an earlier answer; see `Cache`.
    """

    def __init__(
        self, status_code: int, headers: HeaderSource, request: Optional[Request]
    ) -> None:
        self.status_code = status_code
        self.headers = Headers(headers)
        self.request = request or Request("GET", "http://unknown/")
        self.from_cache = False
        self._content = None
        self._closed = False
        self._finished = False
        self._kept = False
        self._cut = False
        self._problem: Any = UNREAD
        self._deadline = self.request._deadline
        self._limits = Limits()
        self._parser: Optional[Callable[[BaseResponse, Any], Any]] = None
        self._error_factory: Callable[[Any], HTTPError] = default_error
        self._error_model: Callable[[int], Any] = lambda status: None
        # Set by a transport that had to shorten the read timeout.
        self._lift_timeout: Optional[Callable[[], None]] = None
        self._shorten_timeout = None
        # Forgets the kept body of this response; see `_reading`.
        self._on_unusable: Optional[Callable[[], None]] = None

    @property
    def url(self) -> str:
        """The URL that answered, after any redirects."""
        return self.request.url

    def _interrupted(self) -> RuntimeError:
        """Return the error for reading on after a stream has failed.

        It is not a `TransportError`, or a loop that catches those and reads on would
        never end.
        """
        return RuntimeError(
            f"{self.describe()}: the stream failed before its end and cannot go on; "
            f"open a new one"
        )

    def describe(self) -> str:
        """Return the method and the URL, with secrets hidden."""
        return self.request.describe()

    # -- body -----------------------------------------------------------------

    @contextmanager
    def _reading(self) -> Iterator[None]:
        """Forget the kept body if it cannot be read as what it should be.

        It may be the page of a proxy, and the next call may get a good one.
        """
        try:
            yield
        except Exception:
            if self._on_unusable is not None:
                self._on_unusable()
            raise

    def _load(self) -> bytes:
        """Return the body, which must have been read."""
        if self._content is None:
            self._check_open()
            raise RuntimeError(
                f"{self.describe()}: the body has not been read; use "
                f"`await response.read()` first (an auth class needs async_flow() "
                f"for that)"
            )
        return self._content

    def _read_error(self) -> None:
        """Make sure that the body of an error is in memory."""
        self._load()

    def _drain(self) -> None:
        """Release the connection, which reading the body has done already."""
        if not self._closed:
            self._load()

    def _hand_over(self) -> None:
        """Give the open response to the caller, and end the deadline."""
        self._kept = True
        self._deadline = None
        if self._lift_timeout is not None:
            self._lift_timeout()

    @property
    def content(self) -> bytes:
        """The body after decompression."""
        return self._load()

    @property
    def charset(self) -> str:
        """The charset of the Content-Type header, or UTF-8."""
        return self._declared_charset() or "utf-8"

    def _declared_charset(self) -> Optional[str]:
        """Return the charset of the Content-Type header, if it has a usable one."""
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
        return None

    @property
    def text(self) -> str:
        """The body as text. Bytes that cannot be decoded become U+FFFD."""
        return self.content.decode(self.charset, errors="replace")

    def json(self) -> Any:
        """Return the decoded JSON body.

        Raises:
            DecodeError: The body is not JSON.
        """
        with self._reading():
            try:
                return json.loads(self.content)
            except (ValueError, RecursionError) as error:
                # A body nested deeper than Python can follow is not usable either.
                raise DecodeError(
                    f"{self.describe()}: the body is not JSON: {error}", self
                ) from error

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

    def _error_body(self) -> Any:
        """Read the body with the model for errors, or return ``None``."""
        model = self._error_model(self.status_code)
        if model is None:
            return None
        try:
            return self.parse(model, check=False)
        except Exception:
            # A reader from outside may raise what it likes about a strange body.
            return None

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
        return retry_after_of(self.headers, default)

    def _wait_time(self, default: float) -> float:
        """Return how long to wait, or raise if the deadline comes first."""
        seconds = self.retry_after(default)
        deadline = self.request._deadline
        if deadline is not None and seconds >= deadline.remaining():
            raise DeadlineExceeded(
                f"{self.describe()}: waiting {seconds:g} s would pass the deadline "
                f"of {deadline.seconds:g} s"
            )
        return seconds

    def resolve(self, link: str) -> str:
        """Return a link of this response as an absolute URL.

        Args:
            link: An absolute or relative URL, such as one to the next page.
        """
        return urljoin(self.url, link)

    def _line_splitter(self) -> LineSplitter:
        """Return a splitter with the charset and the limit of this response."""
        return LineSplitter(self.charset, self._limits.max_line_length)

    def _line_too_long(self, error: LineTooLong) -> ResponseTooLarge:
        """Return the exception for a line over the limit."""
        return ResponseTooLarge(f"{self.describe()}: {error}", self)

    def __repr__(self) -> str:
        return f"<Response {self.status_code} {self.describe()}>"


def retry_after_of(
    headers: Headers, default: float = 0.0, clock: Optional[Clock] = None
) -> float:
    """Return the seconds to wait according to the ``Retry-After`` of some headers.

    Args:
        headers: The header fields of a response.
        default: The result if the header is missing or not valid.
        clock: The clock that tells the time for a date, if not the current one.

    Returns:
        Zero or more seconds. A date in the past gives zero.
    """
    value = headers.get("retry-after", "").strip()
    if value.isascii() and value.isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return max(0.0, default)
    return max(0.0, when.timestamp() - (clock or get_clock()).time())


class Response(BaseResponse):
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
        super().__init__(status_code, headers, request)
        self._raw: Iterator[bytes] = iter(())
        if isinstance(content, bytes):
            self._content = content
            self._finished = True
        else:
            self._raw = iter(content)
        self._close = close

    async def _next_raw(self) -> Optional[bytes]:
        """Block until the next piece arrives."""
        return next(self._raw, None)

    async def _release(self) -> None:
        """Tell the transport that the connection is free."""
        if self._close is not None:
            self._close()

    def _pieces(self) -> Iterator[bytes]:
        """Yield the rest of the body as it arrives, within the deadline."""
        if self._content is not None:
            if self._content:
                yield self._content
            return
        self._check_open()
        while (piece := run(self._fetch_piece())) is not None:
            yield piece

    def _decoded(self, decoder: Decoder[T]) -> Iterator[T]:
        """Return the items that a decoder makes of the rest of the body."""
        return Items(self, self._decode(decoder))

    def _decode(self, decoder: Decoder[T]) -> Generator[T, None, None]:
        """Yield the items for `_decoded`."""
        try:
            for piece in self._pieces():
                yield from decoder.feed(piece)
            yield from decoder.finish()
        except EndOfItems:
            # The server may keep the connection open.
            self.close()
        except LineTooLong as error:
            self.close()
            raise self._line_too_long(error) from None

    def read(self) -> bytes:
        """Read the rest of the body into memory and return it.

        Raises:
            ResponseTooLarge: The body is over ``max_response_size``.
            TransportError: The body was cut off.
        """
        return run(self._fetch())

    def _load(self) -> bytes:
        """Return the body, and read it if it was not yet."""
        return self.read()

    def _read_error(self) -> None:
        """Read the start of an error body, or nothing if it is broken."""
        run(self._fetch_error())

    def _drain(self) -> None:
        """Read a short rest so that the connection can be reused; then close."""
        run(self._discard())

    def iter_bytes(self, chunk_size: Optional[int] = None) -> Iterator[bytes]:
        """Yield the body as it arrives, without waiting to fill a chunk.

        Args:
            chunk_size: The largest piece to yield; ``None`` for no maximum.
        """
        return self._decoded(BytePieces(chunk_size))

    def iter_lines(self) -> Iterator[str]:
        r"""Yield each line as soon as it is complete, without its ending.

        Lines end with ``\n`` or ``\r\n`` only.

        Raises:
            ResponseTooLarge: A line is over ``max_line_length``.
        """
        return self._decoded(self._line_splitter())

    def wait(self, default: float = 1.0) -> None:
        """Sleep for as long as the server asked in ``Retry-After``.

        Args:
            default: Seconds to sleep if the response has no such header.

        Raises:
            DeadlineExceeded: The wait is longer than the time left. Raised at
                once, without sleeping.
        """
        get_clock().sleep(self._wait_time(default))

    # -- life cycle -----------------------------------------------------------

    def close(self) -> None:
        """Release the connection. The rest of the body is lost."""
        run(self._shut())

    def __enter__(self) -> Response:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


_logger = logging.getLogger("wirecall")

#: Seconds that a cancelled task waits for the release of its connection.
RELEASE_TIMEOUT = 5.0


#: The releases that the current context runs, which must not wait for themselves.
_releases_running: ContextVar[frozenset[_Release]] = ContextVar(
    "wirecall_releases_running", default=frozenset()
)


def _being_cancelled() -> bool:
    """Tell whether the task is being cancelled by asyncio.

    asyncio delivers a cancellation once: a task that caught it and then waits
    would not be told again.
    """
    import asyncio

    try:
        task = asyncio.current_task()
    except RuntimeError:
        return False
    return task is not None and task.cancelling() > 0


class _Release:
    """The release of the connection of an async response.

    The close of the transport runs in a task of its own, so that nothing stops it
    halfway. Its error goes once to the caller that started it, or to the log when
    that caller no longer waits.

    Attributes:
        done: Set when the close has ended.
        alone: Whether the caller that started it stopped waiting.
        settled: Set when the close has ended or that caller stopped waiting, so
            that other callers stop waiting too.
    """

    def __init__(self, response: AsyncResponse) -> None:
        import anyio

        self.response = response
        self.done = anyio.Event()
        self.settled = anyio.Event()
        self.alone = False
        self._error: Optional[Exception] = None

    def start(self, close: Optional[Callable[[], Awaitable[None]]]) -> None:
        """Start the close, if there is one."""
        if close is None:
            self._end()
            return
        from ._auth import _start_task

        async def run(_: object) -> None:
            try:
                await close()
            except Exception as error:
                self._error = error
                if self.alone:
                    self._log_error()
            except BaseException:
                # The task of the close was cancelled, as when the loop ends.
                _logger.warning(
                    "%s: releasing the connection was cancelled",
                    self.response.describe(),
                )
                raise
            finally:
                self._end()

        try:
            _start_task(run, None)
        except BaseException:
            # No close will run, so nobody must wait for one.
            self._end()
            raise

    def _end(self) -> None:
        """Note that the close has ended."""
        self.done.set()
        self.settled.set()

    def take_error(self) -> Optional[Exception]:
        """Return the error of the close, once."""
        error, self._error = self._error, None
        return error

    def give_up(self) -> None:
        """Note that the caller that started the close stops waiting for it."""
        if self.alone:
            return
        self.alone = True
        self.settled.set()
        if self.done.is_set():
            self._log_error()
        else:
            _logger.warning(
                "%s: releasing the connection takes more than %g s or was "
                "cancelled; it goes on alone",
                self.response.describe(),
                RELEASE_TIMEOUT,
            )

    def _log_error(self) -> None:
        """Put the error of the close in the log, if nobody has taken it."""
        if (error := self.take_error()) is not None:
            _logger.warning(
                # Its text may hold the URL with its secrets.
                "%s: releasing the connection failed (%s)",
                self.response.describe(),
                type(error).__name__,
            )


class AsyncResponse(BaseResponse):
    """A response of the server, in an asynchronous client.

    It is an asynchronous context manager that closes itself. The results of
    endpoints have been read. The body of a streamed response must be read with
    ``await response.read()`` before ``content``, ``text``, ``json()`` or
    ``parse()`` can use it.

    Args:
        status_code: The HTTP status.
        headers: The header fields.
        content: The decoded body, whole or in pieces.
        request: The request that was sent.
        close: Awaited once when the connection is no longer needed.

    Attributes:
        status_code: The HTTP status.
        headers: The header fields.
        request: The request as it was sent, after authentication.
    """

    def __init__(
        self,
        status_code: int,
        headers: HeaderSource = (),
        content: Union[bytes, AsyncIterable[bytes]] = b"",
        *,
        request: Optional[Request] = None,
        close: Optional[Callable[[], Awaitable[None]]] = None,
    ) -> None:
        super().__init__(status_code, headers, request)
        self._raw: Optional[AsyncIterator[bytes]] = None
        self._releasing: Optional[_Release] = None
        if isinstance(content, bytes):
            self._content = content
            self._finished = True
        else:
            self._raw = aiter(content)
        self._close = close

    async def _next_raw(self) -> Optional[bytes]:
        """Wait until the next piece arrives."""
        return None if self._raw is None else await anext(self._raw, None)

    async def _shut(self) -> None:
        """Release the connection once, also in a task that is being cancelled.

        The source of the body is closed here, in the task that read it, because an
        async generator may hold cancel scopes or context variables of that task.
        The ``close`` of the transport runs in a task of its own (see `_Release`).
        The caller waits for it; a cancelled caller waits for up to
        `RELEASE_TIMEOUT`, and then goes on without it. Another call waits for the
        same release, unless the first gave up on it.
        """
        import anyio

        cancelled = anyio.get_cancelled_exc_class()
        if (release := self._releasing) is not None:
            inside = release in _releases_running.get()
            if not release.settled.is_set() and not inside:
                await self._wait_other(release)
            return
        self._ended()
        release = self._releasing = _Release(self)
        raw_error: Optional[BaseException] = None
        # A close of the response from inside its own release must not wait for it.
        # The task of the close of the transport takes the mark with its context.
        mark = _releases_running.set(_releases_running.get() | {release})
        try:
            try:
                # Python would close a dropped generator too, but late. It is closed
                # without a cancel scope around it, which would get in the way of its
                # own.
                close_raw = getattr(self._raw, "aclose", None)
                if close_raw is not None:
                    await close_raw()
            except BaseException as failure:
                raw_error = failure
            release.start(self._close)
        finally:
            _releases_running.reset(mark)
        being_cancelled = isinstance(raw_error, cancelled) or _being_cancelled()
        error = await self._wait_release(release, cancelled=being_cancelled)
        if raw_error is not None:
            if error is not None:
                _logger.warning(
                    "%s: releasing the connection failed (%s)",
                    self.describe(),
                    type(error).__name__,
                )
            if being_cancelled and isinstance(raw_error, Exception):
                # An error must not take the place of the cancellation.
                _logger.warning(
                    "%s: closing the body failed (%s)",
                    self.describe(),
                    type(raw_error).__name__,
                )
                return
            raise raw_error
        if error is not None:
            raise error

    async def _wait_release(
        self, release: _Release, *, cancelled: bool
    ) -> Optional[Exception]:
        """Wait for a release this call started, and return its error.

        A cancelled caller waits for a while, shielded, and its cancellation goes on
        afterwards; then an error of the close goes to the log.
        """
        import anyio

        if not cancelled:
            try:
                await release.done.wait()
            except anyio.get_cancelled_exc_class():
                await self._wait_shielded(release.done, release)
                raise
            return release.take_error()
        await self._wait_shielded(release.done, release)
        return None

    async def _wait_other(self, release: _Release) -> None:
        """Wait for a release another call started, until it settles."""
        import anyio

        if _being_cancelled():
            await self._wait_shielded(release.settled)
            return
        try:
            await release.settled.wait()
        except anyio.get_cancelled_exc_class():
            await self._wait_shielded(release.settled)
            raise

    async def _wait_shielded(
        self, event: Any, release: Optional[_Release] = None
    ) -> None:
        """Wait in a cancelled task, for up to `RELEASE_TIMEOUT`.

        The caller that started the release gives it up afterwards.
        """
        import anyio

        try:
            with anyio.move_on_after(RELEASE_TIMEOUT, shield=True):
                await event.wait()
        finally:
            if release is not None:
                release.give_up()

    async def read(self) -> bytes:
        """Read the rest of the body into memory and return it.

        Raises:
            ResponseTooLarge: The body is over ``max_response_size``.
            TransportError: The body was cut off.
        """
        return await self._fetch()

    def iter_bytes(self, chunk_size: Optional[int] = None) -> AsyncIterator[bytes]:
        """Yield the body as it arrives, without waiting to fill a chunk.

        Args:
            chunk_size: The largest piece to yield; ``None`` for no maximum.
        """
        return AsyncItems(self, BytePieces(chunk_size))

    def iter_lines(self) -> AsyncIterator[str]:
        r"""Yield each line as soon as it is complete, without its ending.

        Lines end with ``\n`` or ``\r\n`` only.

        Raises:
            ResponseTooLarge: A line is over ``max_line_length``.
        """
        return AsyncItems(self, self._line_splitter())

    async def wait(self, default: float = 1.0) -> None:
        """Sleep for as long as the server asked in ``Retry-After``.

        Args:
            default: Seconds to sleep if the response has no such header.

        Raises:
            DeadlineExceeded: The wait is longer than the time left. Raised at
                once, without sleeping.
        """
        await get_clock().async_sleep(self._wait_time(default))

    async def close(self) -> None:
        """Release the connection. The rest of the body is lost."""
        await self._shut()

    async def __aenter__(self) -> AsyncResponse:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()


class Items(Iterator[T]):
    """The items of a body, as they arrive, for synchronous clients.

    A generator alone is not enough. After an error it only stops, and a body that
    was cut off would look complete.

    Args:
        response: The response that the items come from.
        items: Makes the items.
    """

    def __init__(self, response: Response, items: Generator[T, None, None]) -> None:
        self._response = response
        self._items = items
        self._failed = False

    def __next__(self) -> T:
        if self._failed:
            raise self._response._interrupted()
        try:
            return next(self._items)
        except StopIteration:
            raise
        except BaseException:
            self._failed = True
            raise

    def close(self) -> None:
        """Stop, so that further iteration ends at once."""
        self._failed = False
        self._items.close()


class AsyncItems(AsyncIterator[T]):
    """The items that a decoder makes of a body, as they arrive.

    It is not an async generator, because Python finishes those late if a loop over
    them stops early.

    Args:
        response: The response, which is closed at the end and after any failure.
        decoder: Makes the items.
    """

    def __init__(self, response: AsyncResponse, decoder: Decoder[T]) -> None:
        self._response = response
        self._decoder = decoder
        self._ready: Iterator[T] = iter(())
        self._started = False
        self._ended = False
        self._failed = False

    async def __anext__(self) -> T:
        if self._failed:
            raise self._response._interrupted()
        try:
            while True:
                for item in self._ready:
                    return item
                if self._ended:
                    break
                piece = await self._next_piece()
                if piece is None:
                    self._ended = True
                    self._ready = self._decoder.finish()
                else:
                    self._ready = self._decoder.feed(piece)
        except EndOfItems:
            # The server may keep the connection open.
            self._ended, self._ready = True, iter(())
            await self._response.close()
        except BaseException as error:
            self._failed = True
            await self._response.close()
            if isinstance(error, LineTooLong):
                raise self._response._line_too_long(error) from None
            raise
        raise StopAsyncIteration

    async def _next_piece(self) -> Optional[bytes]:
        """Return the next piece, or a body that is in memory already."""
        response, first = self._response, not self._started
        self._started = True
        if response._content is not None:
            return response._content if first else None
        response._check_open()
        return await response._fetch_piece()


def _default_converter() -> ConverterProtocol:
    """Return a plain converter, for messages made without a client."""
    from ._converter import Converter

    return Converter()
