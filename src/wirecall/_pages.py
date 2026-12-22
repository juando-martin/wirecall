# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Lists that arrive in pages: how the pages are linked, and the loops over them."""

from __future__ import annotations

import functools
import hashlib
import json
import re
import typing
import uuid
from collections.abc import AsyncIterable, AsyncIterator, Iterable, Iterator
from dataclasses import KW_ONLY, dataclass
from typing import TYPE_CHECKING, Any, Generic, Literal, Optional, TypeVar, Union
from urllib.parse import parse_qsl, urljoin, urlsplit, urlunsplit

from ._clock import Deadline
from ._converter import StructureError
from ._errors import BodyNotReplayable, DecodeError, PageError
from ._headers import Headers, redact_url
from ._messages import BaseResponse, Request, origin_of

if TYPE_CHECKING:
    from ._async_client import AsyncClient
    from ._client import Client

T = TypeVar("T")

Place = Union[str, tuple[Union[str, int], ...]]
"""Where something is in a JSON body, such as ``"data[-1].id"``."""

Cursor = Union[str, int]
"""A cursor, a URL, an offset or a page number, which leads to a page."""

_STEP = re.compile(r"\[(-?[0-9]{1,9})\]|(?:^|\.)([^.\[\]]+)")


# -- places in a body ---------------------------------------------------------


class _Missing:
    """Stands for a value that is not in the body."""


_MISSING: Any = _Missing()


class _Misplaced(ValueError):
    """The body has another form than a place needs."""


@functools.lru_cache(maxsize=1024, typed=True)
def _steps(place: Place) -> tuple[Union[str, int], ...]:
    """Return the keys and indexes that lead to a place."""
    if isinstance(place, tuple):
        if not place or not all(type(step) in (str, int) for step in place):
            raise TypeError(f"the place {place!r} needs names and whole numbers")
        return place
    if not isinstance(place, str):
        raise TypeError(f"a place must be a string or a tuple, not {place!r}")
    steps: list[Union[str, int]] = []
    end = 0
    while match := _STEP.match(place, end):
        index, name = match.groups()
        steps.append(int(index) if name is None else name)
        end = match.end()
    if not steps or end != len(place) or place.startswith("."):
        raise TypeError(
            f"the place {place!r} is not valid; write it like 'data[-1].id', or use a "
            f"tuple such as ('data', -1, 'id') for keys with special characters"
        )
    return tuple(steps)


def _find(data: Any, place: Place) -> Any:
    """Return what is at a place, or ``_MISSING``.

    Raises:
        _Misplaced: A list is where an object should be, or the other way round.
    """
    for step in _steps(place):
        if data is None:
            return _MISSING
        if isinstance(step, str):
            if not isinstance(data, dict):
                raise _Misplaced(f"{_show(place)}: there is no object around {step!r}")
            data = data.get(step, _MISSING)
        else:
            if not isinstance(data, list):
                raise _Misplaced(f"{_show(place)}: there is no list around [{step}]")
            data = data[step] if -len(data) <= step < len(data) else _MISSING
        if data is _MISSING:
            break
    return data


def _show(place: Optional[Place]) -> str:
    """Write a place for a message."""
    if place is None:
        return "the body"
    return place if isinstance(place, str) else repr(place)


def _whole(data: Any, place: Optional[Place], least: int = 0) -> Optional[int]:
    """Return the whole number at a place, or ``None`` if there is none."""
    found = _MISSING if place is None else _find(data, place)
    if found is _MISSING or found is None:
        return None
    if type(found) is not int or found < least:
        raise _Misplaced(f"{_show(place)} should be a whole number from {least}")
    return found


def _is_whole(value: Any) -> bool:
    """Tell whether a value is a whole number, but not a boolean."""
    return isinstance(value, int) and not isinstance(value, bool)


# -- how the pages are linked -------------------------------------------------


@dataclass(frozen=True)
class _Answer:
    """What the styles look at to find the next page."""

    data: Any
    count: int
    response: BaseResponse
    request: Request


@dataclass(frozen=True)
class _Step:
    """Where a page leads to.

    Attributes:
        value: What the next page needs.
        last: Whether the loop ends here.
        sure: Whether the answer itself said so, and not only its items.
    """

    value: Optional[Cursor]
    last: bool
    sure: bool = True


@dataclass(frozen=True)
class _Style:
    """What all the ways to link pages have in common."""

    _: KW_ONLY
    items: Optional[Place] = None
    more: Optional[Place] = None
    may_omit_items: bool = False

    def __post_init__(self) -> None:
        for name in ("items", "more", "next", "step", "total", "pages"):
            place = getattr(self, name, None)
            if place is not None:
                _steps(place)
        param = getattr(self, "param", "x")
        if not isinstance(param, (str, tuple)) or not param:
            raise TypeError(f"param must be the name of a parameter, not {param!r}")
        start = getattr(self, "start", 0)
        if not _is_whole(start) or start < 0:
            raise TypeError(f"start must be a whole number from 0, not {start!r}")

    def list_in(self, data: Any) -> Any:
        """Return the raw list of a page."""
        return data if self.items is None else _find(data, self.items)

    def has_more(self, data: Any) -> Optional[bool]:
        """Return what the answer says about more pages, or ``None``."""
        found = _MISSING if self.more is None else _find(data, self.more)
        if found is _MISSING or found is None:
            return None
        if not isinstance(found, bool):
            raise _Misplaced(f"{_show(self.more)} should be true or false")
        return found

    def check(self, request: Request) -> None:
        """Raise if the request of a call cannot be the first one of a loop."""

    def follow(self, answer: _Answer) -> _Step:
        """Return where an answer leads to."""
        raise NotImplementedError

    def apply(self, request: Request, value: Cursor) -> None:
        """Change the request of a call, so that it asks for another page."""
        raise NotImplementedError


@dataclass(frozen=True)
class CursorPages(_Style):
    """Pages that are linked by a cursor, which each answer gives for the next one.

    The loop ends when ``more`` is false, or else when there is no cursor.

    Attributes:
        param: The parameter that gets the cursor, as the server calls it.
        next: Where the cursor is in the answer, such as ``"meta.next"``. With
            ``"data[-1].id"`` the last item is the cursor.
        into: ``"body"`` if the cursor is sent in the JSON body. ``param`` is then a
            place, such as ``"options.cursor"``.
        items: Where the list is. ``None`` means that the body is the list.
        more: Where a boolean says whether there are more pages. If it is in the
            answer, it decides.
        may_omit_items: ``True`` if the server leaves out a list that is empty.
    """

    param: Place
    next: Place
    _: KW_ONLY
    into: Literal["query", "body"] = "query"

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.into == "body":
            if not all(isinstance(step, str) for step in _steps(self.param)):
                raise TypeError("param can only have names, because it is written to")
        elif self.into != "query":
            raise TypeError(f"into must be 'query' or 'body', not {self.into!r}")
        elif not isinstance(self.param, str):
            raise TypeError("param must be a string, unless into='body'")

    def check(self, request: Request) -> None:
        """Make sure that the cursor can be written to the body."""
        if self.into == "body":
            self._changed(request, "")

    def follow(self, answer: _Answer) -> _Step:
        """Return the cursor."""
        more, value = self.has_more(answer.data), _find(answer.data, self.next)
        if value in (_MISSING, None, ""):
            if more:
                raise _Misplaced(
                    f"{_show(self.more)} is true, but there is no cursor at "
                    f"{_show(self.next)}"
                )
            return _Step(None, True)
        if not isinstance(value, str) and not _is_whole(value):
            raise _Misplaced(f"{_show(self.next)} should be a string or a whole number")
        return _Step(value, more is False)

    def apply(self, request: Request, value: Cursor) -> None:
        """Write the cursor to the query or the body."""
        if not isinstance(value, str) and not _is_whole(value):
            raise TypeError(f"a cursor is a string or a whole number, not {value!r}")
        if self.into == "body":
            request.content = self._changed(request, value)
            if "Content-Type" not in request.headers:
                request.headers["Content-Type"] = "application/json"
        else:
            request.set_query(typing.cast(str, self.param), str(value))

    def _changed(self, request: Request, value: Cursor) -> bytes:
        """Return the JSON body of a request with a cursor in it."""
        body = request.content
        try:
            data = json.loads(body) if isinstance(body, bytes) else body
        except ValueError:
            data = _MISSING
        target = data = {} if data is None else data
        *above, last = _steps(self.param)
        for step in above:
            if isinstance(target, dict):
                if target.get(step) is None:
                    target[step] = {}
                target = target[step]
        if not isinstance(target, dict):
            raise TypeError(
                f"the cursor cannot be written to {_show(self.param)}, because the "
                f"body of the request is not a JSON object there"
            )
        target[last] = value
        return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


@dataclass(frozen=True)
class LinkPages(_Style):
    """Pages whose answers hold the URL of the next one.

    The URL can be relative. It must lead to the server of the endpoint, or
    `PageError` is raised and nothing is sent. The loop ends when ``more`` is false,
    or else when there is no URL.

    Attributes:
        next: Where the URL is in the answer. ``None`` means the header ``Link``
            with ``rel="next"``.
        items: Where the list is. ``None`` means that the body is the list.
        more: Where a boolean says whether there are more pages. If it is in the
            answer, it decides.
        may_omit_items: ``True`` if the server leaves out a list that is empty.
    """

    next: Optional[Place] = None

    def follow(self, answer: _Answer) -> _Step:
        """Return the absolute URL."""
        more = self.has_more(answer.data)
        if self.next is None:
            link: Any = next_link(answer.response.headers)
        else:
            link = _find(answer.data, self.next)
        if link in (_MISSING, None, ""):
            if more:
                raise _Misplaced(f"{_show(self.more)} is true, but there is no link")
            return _Step(None, True)
        if not isinstance(link, str):
            raise _Misplaced(f"{_show(self.next)} should be a URL")
        secret = answer.response.request._secret_query
        url = _at_home(link, answer.response.url, answer.request, secret)
        return _Step(url, more is False)

    def apply(self, request: Request, value: Cursor) -> None:
        """Replace the whole URL."""
        if not isinstance(value, str):
            raise TypeError(f"the start of these pages is a URL, not {value!r}")
        request.url = _at_home(value, request.url, request, request._secret_query)


@dataclass(frozen=True)
class _Counted(_Style):
    """What offsets and page numbers have in common."""

    def current(self, request: Request) -> int:
        """Return the number in a request, or the one of the first page."""
        param: str = self.param  # type: ignore[attr-defined]
        start: int = self.start  # type: ignore[attr-defined]
        query = urlsplit(request.url).query
        values = [v for n, v in parse_qsl(query, keep_blank_values=True) if n == param]
        if not values:
            return start
        if len(values) > 1 or not _digits(values[0]):
            raise ValueError(f"the parameter {param!r} must be one whole number from 0")
        return int(values[0])

    def check(self, request: Request) -> None:
        """Make sure that the call itself begins with a number."""
        self.current(request)

    def apply(self, request: Request, value: Cursor) -> None:
        """Write the number to the query."""
        if not (_digits(value) if isinstance(value, str) else _is_whole(value)):
            raise TypeError(f"the start must be a whole number from 0, not {value!r}")
        if int(value) < 0:
            raise ValueError(f"the start must be a whole number from 0, not {value!r}")
        request.set_query(self.param, str(int(value)))  # type: ignore[attr-defined]


def _digits(value: str) -> bool:
    """Tell whether a text is a whole number of a sensible length."""
    return value.isascii() and value.isdigit() and len(value) < 20


@dataclass(frozen=True)
class OffsetPages(_Counted):
    """Pages that begin after a number of items.

    The loop ends when ``more`` is false, or when ``total`` is reached. If the answer
    has neither, it ends at an empty page.

    Attributes:
        param: The query parameter that gets the offset, as the server calls it.
        step: Where the answer says how much the offset grows, such as ``"limit"``.
            Without it, the items are counted, which repeats some if the server
            filters a page after cutting it.
        total: Where the number of all items is.
        start: The offset of the first item of the list, 0 or 1 as the API counts.
            It is the offset of the first page if the call does not give one, and
            ``total`` is counted from it. To skip items, give the offset in the call.
        items: Where the list is. ``None`` means that the body is the list.
        more: Where a boolean says whether there are more pages. If it is in the
            answer, it decides.
        may_omit_items: ``True`` if the server leaves out a list that is empty.
    """

    param: str
    _: KW_ONLY
    step: Optional[Place] = None
    total: Optional[Place] = None
    start: int = 0

    def follow(self, answer: _Answer) -> _Step:
        """Return the next offset."""
        more, total = self.has_more(answer.data), _whole(answer.data, self.total)
        step = _whole(answer.data, self.step, 1)
        grown = self.current(answer.request) + (step or answer.count)
        if more is not None:
            if more and not step and not answer.count:
                raise _Misplaced(
                    f"{_show(self.more)} is true, but the page is empty, so the next "
                    f"offset is not known"
                )
            last = not more
        elif total is not None:
            last = grown - self.start >= total or not (step or answer.count)
        else:
            last = not answer.count
        sure = more is not None or total is not None
        return _Step(None if last else grown, last, sure)


@dataclass(frozen=True)
class NumberPages(_Counted):
    """Pages with a number.

    The loop ends when ``more`` is false, or after the last one of ``pages``. If the
    answer has neither, it ends at an empty page.

    Attributes:
        param: The query parameter that gets the number, as the server calls it.
        pages: Where the number of all pages is.
        start: The number of the first page.
        items: Where the list is. ``None`` means that the body is the list.
        more: Where a boolean says whether there are more pages. If it is in the
            answer, it decides.
        may_omit_items: ``True`` if the server leaves out a list that is empty.
    """

    param: str
    _: KW_ONLY
    pages: Optional[Place] = None
    start: int = 1

    def follow(self, answer: _Answer) -> _Step:
        """Return the next number."""
        more, pages = self.has_more(answer.data), _whole(answer.data, self.pages)
        number = self.current(answer.request)
        if more is not None:
            last = not more
        elif pages is not None:
            last = number - self.start + 1 >= pages
        else:
            last = not answer.count
        sure = more is not None or pages is not None
        return _Step(None if last else number + 1, last, sure)


Pagination = Union[CursorPages, LinkPages, OffsetPages, NumberPages]
STYLES = typing.get_args(Pagination)


# -- links --------------------------------------------------------------------

_TOKEN = r"[^\s\"<>,;=]+"
_LINK = re.compile(
    rf"<([^<>]*)>((?:\s*;\s*{_TOKEN}(?:\s*=\s*(?:\"(?:[^\"\\]|\\.)*\"|{_TOKEN}))?)*)"
)
_LINK_PARAM = re.compile(
    rf";\s*({_TOKEN})(?:\s*=\s*(?:\"((?:[^\"\\]|\\.)*)\"|({_TOKEN})))?"
)


def next_link(headers: Headers) -> Optional[str]:
    """Return the URL with ``rel="next"`` of the header ``Link``, if there is one."""
    for url, text in _LINK.findall(", ".join(headers.get_all("link"))):
        params: dict[str, str] = {}
        for name, quoted, plain in _LINK_PARAM.findall(text):
            # Only the first one of each name counts.
            params.setdefault(name.lower(), quoted or plain)
        # With an anchor, the link belongs to another page than this one.
        if "next" in params.get("rel", "").lower().split() and "anchor" not in params:
            return str(url).strip()
    return None


def _at_home(link: str, source: str, request: Request, secret: Iterable[str]) -> str:
    """Return the absolute URL of a link, if it leads to the server of a request.

    Args:
        link: The link, which may be relative.
        source: The URL of the answer that has the link.
        request: The request of the call.
        secret: Names of the query whose values must not be shown.

    Raises:
        _Misplaced: It leads to another server, or is not a URL.
    """
    home = origin_of(request.url)
    target = request.copy()
    try:
        url = urljoin(source, link.strip())
        if "@" in urlsplit(url).netloc:
            raise _Misplaced("the link to the next page has a user name")
        target.url = url
        origin = origin_of(target.url)
    except _Misplaced:
        raise
    except ValueError as error:
        raise _Misplaced("the link to the next page is not a URL") from error
    if origin != home and (home, origin) == (
        ("https", home[1], 443),
        ("http", home[1], 80),
    ):
        # Servers behind a proxy often do not know that they are reached by https.
        parts = urlsplit(target.url)
        netloc = parts.netloc.removesuffix(":80")
        target.url = urlunsplit(parts._replace(scheme="https", netloc=netloc))
    elif origin != home:
        raise _Misplaced(
            f"the link to the next page leads to another server: "
            f"{redact_url(target.url, secret)}"
        )
    return target.url


# -- the loops ----------------------------------------------------------------


@dataclass(frozen=True, eq=False)
class Page(Generic[T]):
    """One page of a list.

    Attributes:
        items: The items of the page.
        response: Its response, whose body has been read. Use
            ``page.response.parse(CustomerList)`` for what else is in the body.
        next: What leads to the next page: a cursor, an offset, a number or a
            complete URL. Give it as ``start`` to go on later. With a cursor or a URL
            it can also be there on the last page, if the server sent it.
        last: Whether the loop ends here.
    """

    items: list[T]
    response: BaseResponse
    next: Optional[Cursor]
    last: bool


@dataclass(frozen=True, eq=False)
class Source:
    """What a paginated result needs to send its requests.

    Attributes:
        client: The client.
        request: The request of the call, for the first page.
        style: How the pages are linked.
        item: The type of the items.
        key: The header with an automatic idempotency key, if there is one.
    """

    client: Any
    request: Request
    style: Pagination
    item: Any
    key: Optional[str]

    def __post_init__(self) -> None:
        name = self.label()
        if not self.request.replayable:
            raise BodyNotReplayable(
                f"{name}(): the body can be read only once, but every page sends it"
            )
        try:
            self.style.check(self.request)
        except (TypeError, ValueError) as error:
            raise type(error)(f"{name}(): {error}") from error

    def label(self) -> str:
        """Return the name of the endpoint, for messages."""
        endpoint = self.request.endpoint
        return endpoint.name if endpoint else self.request.describe()

    def prepared(self, value: Optional[Cursor]) -> Request:
        """Return a request for the page that a value leads to."""
        request = self.request.copy()
        if value is not None:
            self.style.apply(request, value)
        if self.key is not None:
            # With the key of another page, the server would answer with that one.
            request.headers[self.key] = str(uuid.uuid4())
        return request


class Loop(Generic[T]):
    """The state of one loop over pages, for any kind of client.

    Args:
        source: Where the pages come from.
        start: What leads to the first page, or ``None`` for the one of the call.
    """

    def __init__(self, source: Source, start: Optional[Cursor]) -> None:
        self._source = source
        try:
            self._next: Optional[Request] = source.prepared(start)
        except _Misplaced as error:
            raise PageError(f"{source.label()}: {error}") from None
        self._seen: set[bytes] = set()
        self._body: Optional[bytes] = None
        self._busy = False

    def enter(self) -> Optional[Request]:
        """Return the request for the next page, or ``None`` after the last one.

        Call `leave` in any case when its answer has been handled.
        """
        if self._busy:
            raise RuntimeError(
                f"{self._source.label()}: this loop is waiting for a page already; "
                f"do not share it between threads or tasks"
            )
        if self._next is None:
            return None
        self._busy = True
        request = self._next.copy()
        if request._deadline is not None:
            # What the caller did since the last page does not count.
            request._deadline = Deadline(request._deadline.seconds)
        return request

    def leave(self) -> None:
        """Allow the next request."""
        self._busy = False

    def receive(self, response: BaseResponse) -> Page[T]:
        """Read a page and prepare the request for the one after it.

        If it raises, the loop has not moved, and asks for the same page again.
        """
        with response._reading():
            return self._receive(response)

    def _receive(self, response: BaseResponse) -> Page[T]:
        """Do the work of `receive`."""
        source, request = self._source, self._next
        assert request is not None
        style, label = source.style, source.label()
        converter, wanted = source.client.converter, list[source.item]  # type: ignore[name-defined]
        if response.content.strip():
            try:
                data = converter.load_json(response.content, wanted)
            except ValueError as error:
                raise DecodeError(
                    f"{label}: the body is not JSON: {error}", response
                ) from error
        else:
            data = _MISSING
        items = self._items(data, wanted, response)
        answer = _Answer(
            None if data is _MISSING else data, len(items), response, request
        )
        try:
            step = style.follow(answer)
            following = None
            if not step.last:
                following = source.prepared(step.value)
                following._follow_up = True
                self._check_progress(request, following)
            body = self._fingerprint(style, data, step, response)
        except _Misplaced as error:
            raise PageError(f"{label}: {error}", response) from None
        self._seen.add(_identity(request))
        self._body, self._next = body, following
        return Page(items, response, step.value, step.last)

    def _items(self, data: Any, wanted: Any, response: BaseResponse) -> list[T]:
        """Return the items of a page as models."""
        source = self._source
        style, label = source.style, source.label()
        place = _show(style.items)
        try:
            found = _MISSING if data is _MISSING else style.list_in(data)
        except _Misplaced as error:
            raise DecodeError(f"{label}: {error}", response) from None
        if found is _MISSING and not style.may_omit_items:
            raise DecodeError(
                f"{label}: there is no list at {place}; if the server leaves out an "
                f"empty one, use may_omit_items=True",
                response,
            )
        if found is _MISSING or found is None:
            return []
        if not isinstance(found, list):
            raise DecodeError(f"{label}: {place} should be a list", response)
        try:
            items: list[T] = source.client.converter.structure(found, wanted)
        except StructureError as error:
            raise DecodeError(
                f"{label}: {place}{error.path}: {error.reason}", response
            ) from error
        except Exception as error:
            raise DecodeError(
                f"{label}: {place}: {type(error).__name__}: {error}", response
            ) from error
        return items

    def _check_progress(self, request: Request, following: Request) -> None:
        """Raise if the next page has been read already."""
        identity = _identity(following)
        if identity == _identity(request) or identity in self._seen:
            raise _Misplaced(
                "the next page is one that has been read already, so the loop would "
                "never end"
            )

    def _fingerprint(
        self, style: Pagination, data: Any, step: _Step, response: BaseResponse
    ) -> Optional[bytes]:
        """Return a mark of the body, and raise if the page before had the same.

        Some servers answer with their last page to every higher number. Plain values
        may repeat, so only lists of objects count.
        """
        if step.last or step.sure or not isinstance(style, _Counted):
            return None
        if not all(isinstance(item, dict) for item in style.list_in(data)):
            return None
        body = hashlib.sha256(response.content).digest()
        if body == self._body:
            raise _Misplaced(
                "this page is the same as the one before, so the loop would never end"
            )
        return body


def _identity(request: Request) -> bytes:
    """Return a mark that only an equal request has."""
    body = request.content if isinstance(request.content, bytes) else b""
    return hashlib.sha256(request.url.encode() + b"\n" + body).digest()


class _PageIterator(Iterator[Page[T]]):
    """Loops over the pages in a synchronous client.

    It is not a generator, so that it can go on after an error.
    """

    def __init__(self, client: Client, loop: Loop[T]) -> None:
        self._client = client
        self._loop = loop

    def __next__(self) -> Page[T]:
        request = self._loop.enter()
        if request is None:
            raise StopIteration
        try:
            return self._loop.receive(self._client._fetch_page(request))
        finally:
            self._loop.leave()


class _ItemIterator(Iterator[T]):
    """Loops over the items in a synchronous client."""

    def __init__(self, pages: Iterator[Page[T]]) -> None:
        self._pages = pages
        self._items: Iterator[T] = iter(())

    def __next__(self) -> T:
        while True:
            for item in self._items:
                return item
            self._items = iter(next(self._pages).items)


class _AsyncPageIterator(AsyncIterator[Page[T]]):
    """Loops over the pages in an asynchronous client."""

    def __init__(self, client: AsyncClient, loop: Loop[T]) -> None:
        self._client = client
        self._loop = loop

    async def __anext__(self) -> Page[T]:
        request = self._loop.enter()
        if request is None:
            raise StopAsyncIteration
        try:
            return self._loop.receive(await self._client._fetch_page(request))
        finally:
            self._loop.leave()


class _AsyncItemIterator(AsyncIterator[T]):
    """Loops over the items in an asynchronous client."""

    def __init__(self, pages: AsyncIterator[Page[T]]) -> None:
        self._pages = pages
        self._items: Iterator[T] = iter(())

    async def __anext__(self) -> T:
        while True:
            for item in self._items:
                return item
            self._items = iter((await self._pages.__anext__()).items)


class Paginated(Iterable[T], Generic[T]):
    """The items of a list that arrives in pages.

    Loop over it. Each page is requested when its first item is needed, so errors of
    the server are raised in the loop. Each new loop sends the requests again; use
    ``list(...)`` to keep the items. No connection stays open between pages.

    Endpoints return it if they have the option ``pagination``.
    """

    def __init__(self, source: Source) -> None:
        self._source = source

    def __iter__(self) -> Iterator[T]:
        return _ItemIterator(self.pages())

    def pages(self, *, start: Optional[Cursor] = None) -> Iterator[Page[T]]:
        """Loop over whole pages.

        After an error, ``next()`` asks for the same page again.

        Args:
            start: The ``next`` of a page, to go on after it, also in another loop. The
                other arguments of the call have to be the same.

        Raises:
            PageError: ``start`` is a URL of another server.
            TypeError: ``start`` does not fit these pages.
        """
        return _PageIterator(self._source.client, Loop(self._source, start))

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self._source.request.describe()}>"


class AsyncPaginated(AsyncIterable[T], Generic[T]):
    """The items of a list that arrives in pages, for asynchronous clients.

    Loop over it with ``async for``, without ``await`` or ``async with``. The rest is
    as in `Paginated`.
    """

    def __init__(self, source: Source) -> None:
        self._source = source

    def __aiter__(self) -> AsyncIterator[T]:
        return _AsyncItemIterator(self.pages())

    def pages(self, *, start: Optional[Cursor] = None) -> AsyncIterator[Page[T]]:
        """Loop over whole pages. See `Paginated.pages`.

        Args:
            start: The ``next`` of a page of an earlier loop, to go on after that page.
        """
        return _AsyncPageIterator(self._source.client, Loop(self._source, start))

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self._source.request.describe()}>"
