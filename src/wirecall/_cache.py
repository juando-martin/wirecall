# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Keeping the answers of GET requests, by the rules of RFC 9111."""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Any, NamedTuple, Optional
from urllib.parse import quote, unquote_to_bytes, urlsplit

from ._auth import ApiKeyAuth, BasicAuth, BearerAuth, MultiAuth, RefreshingAuth
from ._clock import get_clock
from ._headers import Headers, redact_url
from ._messages import Request, origin_of

DEFAULT_SIZE = 16 * 1024 * 1024

#: Methods that change nothing on the server.
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE", "PROPFIND"})

#: Headers that change with each call but not the answer.
_TRACING = frozenset(
    "traceparent tracestate baggage x-request-id x-correlation-id".split()
)
#: With one of these the caller handles the conditions or parts itself.
_OWN = frozenset(
    "cache-control pragma range if-match if-none-match if-modified-since "
    "if-unmodified-since if-range".split()
)
#: What a 304 says about its own message and not about the kept answer.
_MESSAGE = frozenset(
    "content-length content-encoding content-type content-range "
    "transfer-encoding connection".split()
)
_DIRECTIVE = re.compile(r'([^\s,=]+)\s*(?:=\s*("(?:[^"\\]|\\.)*"|[^,]*))?')
#: The most seconds that count (RFC 9111, section 1.2.2).
_LONGEST = 2.0**31
#: What an entry takes besides its texts, roughly.
_OVERHEAD = 500

_polling: ContextVar[bool] = ContextVar("wirecall_polling", default=False)


@dataclass(frozen=True)
class Cache:
    """Keeps the answers of ``GET`` requests in memory, to use them again.

    Set it as ``cache`` on a client, a service or an endpoint. By default it follows
    what the server says in ``Cache-Control``, ``Expires``, ``ETag`` and
    ``Last-Modified``.

    A request that changes something, such as a ``POST``, forgets the answers of its
    own path only: ``PUT /pets/1`` does not forget the list at ``/pets``. Call
    ``clear_cache(client, "/pets")`` after it, or give the list a short ``ttl`` or
    ``cache=None``.

    Args:
        ttl: Seconds for which an answer is used without asking, whatever the
            server says, except ``no-store``. ``0`` always asks, but the server may
            say that nothing has changed.
        key: A function that gets the `Request` and returns a text that says whose
            answer it is. It must differ whenever the answers may, for example for
            each user and set of permissions. It is needed if the credentials can
            change between calls. A `Cache` without it takes that of the next level:
            the endpoint, the service, the client.

    Raises:
        ValueError: ``ttl`` is negative or not finite.
    """

    ttl: Optional[float] = None
    key: Optional[Callable[[Request], str]] = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        if self.ttl is not None and not 0 <= self.ttl < float("inf"):
            raise ValueError("ttl must be a finite number of seconds, 0 or more")
        if self.key is not None and not callable(self.key):
            raise TypeError("key must be a function of the request")


@dataclass(frozen=True)
class CacheEntry:
    """One kept answer, as `cache_info` shows it.

    Attributes:
        url: Its URL, with secrets hidden.
        age: Seconds since the server made it, or last confirmed it.
        size: The bytes it takes, with its headers and its key.
    """

    url: str
    age: float
    size: int


@dataclass(frozen=True)
class CacheInfo:
    """What a client keeps, and how often that helped.

    The counts begin with the client and include its copies.

    Attributes:
        hits: Calls answered without a request.
        revalidated: Calls answered after the server said that nothing changed.
        misses: The other calls that could have been answered from the cache.
        size: The bytes in use.
        limit: The ``cache_size`` of the client.
        entries: The answers, the one unused for longest first.
    """

    hits: int
    revalidated: int
    misses: int
    size: int
    limit: int
    entries: tuple[CacheEntry, ...]


@contextmanager
def polling() -> Iterator[None]:
    """Make the calls inside ask the server, because they wait for news."""
    token = _polling.set(True)
    try:
        yield
    finally:
        _polling.reset(token)


def check_cache(cache: Any) -> Optional[Cache]:
    """Return a setting ``cache``, or raise if it is something else."""
    if cache is None or isinstance(cache, Cache):
        return cache
    raise TypeError(f"cache must be a Cache or None, not {cache!r}")


# -- whose answer ---------------------------------------------------------------


class Same:
    """Compares an object by identity, and keeps it alive."""

    def __init__(self, item: Any) -> None:
        self.item = item

    def __hash__(self) -> int:
        return id(self.item)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Same) and other.item is self.item


Key = tuple[str, tuple[tuple[str, str], ...], str, Same]
"""The URL, the headers, the text of ``Cache.key``, and the auth."""


def _one_account(auth: Any) -> bool:
    """Tell whether an auth sends the same credentials in every call.

    A subclass may do anything, so only the classes themselves count.
    """
    if type(auth) is MultiAuth:
        return all(_one_account(part) for part in auth._parts)
    if type(auth) is BearerAuth:
        return isinstance(auth._source, str)
    return type(auth) in (BasicAuth, ApiKeyAuth, RefreshingAuth)


def key_of(policy: Cache, request: Request, auth: Any, cookies: bool) -> Key:
    """Return what tells the answer to a request apart from all others.

    Args:
        policy: The setting for the call.
        request: The request before authentication.
        auth: What will sign it, if anything.
        cookies: Whether the transport adds cookies.

    Raises:
        TypeError: It is not known whose answer it will be.
    """
    who = ""
    if policy.key is not None:
        who = policy.key(request.copy())
        if not isinstance(who, str):
            raise TypeError(f"key of Cache must return a str, not {type(who).__name__}")
    elif cookies:
        raise TypeError(
            "the cache cannot tell whose cookies the transport sends; give "
            "Cache(key=...), a function that names the user"
        )
    elif auth is not None and not _one_account(auth):
        raise TypeError(
            f"the cache cannot tell whose answers these are, because "
            f"{type(auth).__name__} may use other credentials in each call; give "
            f"Cache(key=...), a function that names the user"
        )
    pairs = [(n.lower(), v) for n, v in request.headers.pairs()]
    # Sorted by name only, because the order of the values of one name counts.
    kept = sorted((p for p in pairs if p[0] not in _TRACING), key=lambda p: p[0])
    return request.url, tuple(kept), who, Same(auth)


def can_cache(request: Request) -> bool:
    """Tell whether the answer to a request may come from the cache."""
    return (
        request.method == "GET"
        and request.content in (None, b"")
        and not any(name in request.headers for name in _OWN)
    )


# -- how long -------------------------------------------------------------------


def _directives(headers: Headers) -> dict[str, str]:
    """Parse ``Cache-Control``; a directive given twice has an invalid value."""
    found: dict[str, str] = {}
    for name, value in _DIRECTIVE.findall(headers.get("cache-control", "")):
        name = name.lower()
        found[name] = "twice" if name in found else value.strip().strip('"')
    return found


def _seconds(text: Optional[str]) -> float:
    """Read a number of seconds; an invalid one is 0, and a huge one is cut."""
    if not (text and text.isascii() and text.isdigit()):
        return 0.0
    return min(float(text), _LONGEST)


def _date(text: Optional[str]) -> Optional[float]:
    """Read a date of HTTP, or return ``None`` if it is not valid."""
    try:
        found = parsedate_to_datetime(text or "")
        return found.timestamp() if found.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        return None


class Moment(NamedTuple):
    """A point in time on both clocks.

    The monotonic clock can stand still while the computer sleeps, and the other one
    can be set back. So the longer of the two times counts, which at worst costs a
    request.
    """

    monotonic: float
    wall: float

    @classmethod
    def now(cls) -> Moment:
        """Return this moment."""
        clock = get_clock()
        return cls(clock.monotonic(), clock.time())

    def elapsed(self) -> float:
        """Return how many seconds have passed since."""
        now = Moment.now()
        return max(0.0, now.monotonic - self.monotonic, now.wall - self.wall)


@dataclass(frozen=True, repr=False)
class Entry:
    """A kept answer.

    Attributes:
        url: The URL with secrets hidden.
        headers: The header fields.
        content: The body.
        at: When its request began.
        initial_age: How old it was then.
    """

    url: str
    headers: Headers
    content: bytes
    at: Moment
    initial_age: float

    @property
    def age(self) -> float:
        """How many seconds ago the server made it."""
        return self.initial_age + self.at.elapsed()

    @property
    def conditions(self) -> dict[str, str]:
        """The headers that ask whether it has changed.

        A value that is not ASCII could not be sent.
        """
        found = {
            "If-None-Match": self.headers.get("etag"),
            "If-Modified-Since": self.headers.get("last-modified"),
        }
        return {n: v for n, v in found.items() if v and v.isascii()}

    def confirmed_by(self, headers: Headers) -> bool:
        """Tell whether a 304 with these headers is about this answer.

        Servers may give a tag its weak form, ``W/"x"``, in one of the two.
        """
        tag, own = headers.get("etag"), self.headers.get("etag", "")
        return tag is None or tag.removeprefix("W/") == own.removeprefix("W/")

    def lifetime(self) -> float:
        """Return for how many seconds the server lets it be used."""
        rules = _directives(self.headers)
        if "no-cache" in rules:
            return 0.0
        if "max-age" in rules:
            return _seconds(rules["max-age"])
        end, start = _date(self.headers.get("expires")), _date(self.headers.get("date"))
        return max(0.0, end - start) if end is not None and start is not None else 0.0

    def fresh(self, policy: Cache) -> bool:
        """Tell whether it can be used without asking."""
        if _polling.get():
            return False
        if policy.ttl is not None:
            return self.at.elapsed() < policy.ttl
        return self.age < self.lifetime()

    def worth_keeping(self, policy: Cache) -> bool:
        """Tell whether it may be kept, and whether it can be of use."""
        if "no-store" in _directives(self.headers) or "set-cookie" in self.headers:
            return False
        vary = {n.strip().lower() for n in self.headers.get("vary", "").split(",")}
        if "*" in vary or vary & _TRACING:
            return False
        return policy.ttl is not None or self.lifetime() > 0 or bool(self.conditions)


def entry_of(url: str, headers: Headers, content: bytes, start: Moment) -> Entry:
    """Return the entry for an answer.

    Args:
        url: The URL with secrets hidden.
        headers: The header fields of the answer.
        content: Its body.
        start: When its request began.
    """
    age = _seconds(headers.get("age"))
    sent = _date(headers.get("date"))
    if sent is not None:
        # Compared with the start of the request, so that it never seems too young.
        age = max(age, start.wall - sent)
    return Entry(url, Headers(headers), content, start, age)


def refreshed(entry: Entry, headers: Headers, start: Moment) -> Entry:
    """Return an entry with the headers of a 304 (RFC 9111, section 3.2)."""
    new = [(n, v) for n, v in headers.pairs() if n.lower() not in _MESSAGE]
    gone = {"age", "date", *(n.lower() for n, _ in new)}
    old = [(n, v) for n, v in entry.headers.pairs() if n.lower() not in gone]
    return entry_of(entry.url, Headers([*old, *new]), entry.content, start)


# -- the store ------------------------------------------------------------------


Place = tuple[tuple[str, str, Optional[int]], str]
"""An origin and a path in one encoded form."""


def _place(url: str) -> Place:
    """Return what the URLs of one path share, whatever their query."""
    segments = (urlsplit(url).path or "/").split("/")
    # A slash inside a segment stays encoded, because it is no separator.
    path = "/".join(quote(unquote_to_bytes(part), safe="") for part in segments)
    return origin_of(url), path


class Asking:
    """One request that is under way and whose answer may be kept.

    Attributes:
        key: The key of its answer.
        number: Later requests have higher ones.
        spoiled: Whether its answer may be older than what is known since.
        outcome: The count to which its call belongs.
    """

    def __init__(self, key: Key, number: int) -> None:
        self.key = key
        self.place = _place(key[0])
        self.number = number
        self.spoiled = False
        self.outcome = "misses"


class Store:
    """The answers that a client and its copies keep.

    Its lock is held only for its own changes, never while a request is under way.

    Args:
        limit: The most bytes to keep. The answers unused for longest go first.
    """

    def __init__(self, limit: int) -> None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ValueError("cache_size must be a number of bytes, 0 or more")
        self._limit = limit
        self._size = 0
        self._number = 0
        self._counts = {"hits": 0, "revalidated": 0, "misses": 0}
        self._entries: OrderedDict[Key, tuple[Entry, Place, int]] = OrderedDict()
        self._asking: set[Asking] = set()
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        return f"<Store of {len(self._entries)} answers, {self._size} bytes>"

    def get(self, key: Key) -> Optional[Entry]:
        """Return a kept answer, which counts as used."""
        with self._lock:
            if key not in self._entries:
                return None
            self._entries.move_to_end(key)
            return self._entries[key][0]

    def hit(self) -> None:
        """Count a call that needed no request."""
        with self._lock:
            self._counts["hits"] += 1

    @contextmanager
    def ask(self, key: Key) -> Iterator[Asking]:
        """Register a request, so that a change made meanwhile is noticed."""
        with self._lock:
            self._number += 1
            one = Asking(key, self._number)
            self._asking.add(one)
        try:
            yield one
        finally:
            with self._lock:
                self._asking.discard(one)
                self._counts[one.outcome] += 1

    def put(self, one: Asking, entry: Optional[Entry]) -> None:
        """Keep the answer of a request, or none, in place of an older one."""
        key = one.key
        size = 0 if entry is None else _size(key, entry)
        with self._lock:
            if one.spoiled:
                return
            for other in self._asking:
                # It began before this one, so it may bring an older state.
                if other.number < one.number and other.key == key:
                    other.spoiled = True
            self._drop(key)
            if entry is None or size > self._limit // 4:
                return
            self._entries[key] = entry, one.place, size
            self._size += size
            while self._size > self._limit:
                self._drop(next(iter(self._entries)))

    def discard(self, key: Key, entry: Entry) -> None:
        """Forget one answer, unless another one has taken its place."""
        with self._lock:
            if key in self._entries and self._entries[key][0] is entry:
                self._drop(key)

    def forget(self, url: Optional[str] = None) -> int:
        """Forget the answers of the path of a URL, or all, and count them.

        Requests under way may bring back the old state, so theirs are not kept.
        """
        place = None if url is None else _place(url)
        with self._lock:
            for one in self._asking:
                if place in (None, one.place):
                    one.spoiled = True
            gone = [k for k, (_, p, _) in self._entries.items() if place in (None, p)]
            for key in gone:
                self._drop(key)
            return len(gone)

    def info(self) -> CacheInfo:
        """Return a copy of what there is to know."""
        with self._lock:
            entries = [(entry, size) for entry, _, size in self._entries.values()]
            counts, total = dict(self._counts), self._size
        shown = tuple(CacheEntry(entry.url, entry.age, size) for entry, size in entries)
        return CacheInfo(**counts, size=total, limit=self._limit, entries=shown)

    def _drop(self, key: Key) -> None:
        """Remove an entry, if there is one. The caller has the lock."""
        old = self._entries.pop(key, None)
        if old is not None:
            self._size -= old[2]


def _size(key: Key, entry: Entry) -> int:
    """Return roughly how many bytes an entry and its key take."""
    pairs = (*key[1], *entry.headers.pairs())
    texts = sum(len(name) + len(value) for name, value in pairs)
    return (
        len(key[0]) + len(key[2]) + len(entry.url) + texts + len(entry.content)
    ) + _OVERHEAD


# -- settings and functions -----------------------------------------------------


def choose(
    policy: Any, options: Mapping[str, Any], owner: Any, client: Any
) -> Optional[Cache]:
    """Check the setting for a call, and give it a ``key`` if it has none.

    Args:
        policy: The setting that wins for the call.
        options: The options of the endpoint.
        owner: The service of the endpoint, if any.
        client: The client.
    """
    chosen = check_cache(policy)
    if chosen is None or chosen.key is not None:
        return chosen
    places = (options.get("cache"), getattr(owner, "cache", None), client.cache)
    for place in places:
        if isinstance(place, Cache) and place.key is not None:
            return Cache(chosen.ttl, key=place.key)
    return chosen


def shown_url(request: Request, *others: Request) -> str:
    """Return the URL of a request, with what any of them knows to be secret."""
    secret = request._secret_query.union(*(other._secret_query for other in others))
    return redact_url(request.url, secret)


def _store_of(client: Any) -> Store:
    """Return the store of a client, or raise if it is something else."""
    store = getattr(client, "_wirecall_store", None)
    if not isinstance(store, Store):
        raise TypeError(f"expected a client, not {type(client).__name__}")
    return store


def clear_cache(client: Any, path: Optional[str] = None) -> int:
    """Forget the answers that a client keeps, of one path or all.

    An answer that is under way is not kept either. Copies made with
    ``with_options()`` share what they keep, so it counts for all of them. For an
    async client it is the same, without ``await``.

    Args:
        client: A `Client` or an `AsyncClient`.
        path: The path after ``base_url``, with that of the service and with real
            values, such as ``"/users/5/orders"``, or an absolute URL. It stands for
            any query and every account, but not for the paths below it. A slash
            inside a value has to be written as ``%2F``.

    Returns:
        How many answers were forgotten.

    Raises:
        ValueError: The path has a query, a fragment or a placeholder, so it would
            never match.
    """
    store = _store_of(client)
    if path is None:
        return store.forget()
    if not isinstance(path, str):
        raise TypeError(f"the path must be a string, not {type(path).__name__}")
    if any(character in path for character in "?#{}"):
        raise ValueError(
            f"the path {path!r} must have no query, fragment or placeholder; "
            f"write it as in '/users/5/orders'"
        )
    return store.forget(client._absolute(path))


def cache_info(client: Any) -> CacheInfo:
    """Return what a client keeps, and how often that helped.

    It shows no bodies, headers or accounts. Two answers with one URL belong to
    different accounts or differ in a header. Looking does not count as use.

    Args:
        client: A `Client` or an `AsyncClient`.
    """
    return _store_of(client).info()
