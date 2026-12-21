# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Case-insensitive headers, and the rules for hiding secrets."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, MutableMapping
from typing import Union, cast
from urllib.parse import unquote_plus, urlsplit, urlunsplit

HeaderSource = Union[Mapping[str, str], Iterable[tuple[str, str]]]

HIDDEN = "***"

SECRET_HEADERS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        # The signatures of webhooks.
        "stripe-signature",
        "svix-signature",
        "webhook-signature",
        "x-hub-signature",
        "x-hub-signature-256",
        "x-shopify-hmac-sha256",
        "x-slack-signature",
    }
)
SECRET_QUERY = frozenset(
    {
        "access_token",
        "api-key",
        "api_key",
        "apikey",
        "auth",
        "client_secret",
        "key",
        "password",
        "refresh_token",
        "secret",
        "sig",
        "signature",
        "token",
        "x-amz-credential",
        "x-amz-security-token",
        "x-amz-signature",
    }
)


def check_header_value(name: str, value: str) -> str:
    """Return the value, or raise `ValueError` if it contains a line break."""
    if any(char in value for char in "\r\n\0"):
        raise ValueError(f"header {name!r} contains a line break or a null character")
    return value


class Headers(MutableMapping[str, str]):
    """Header fields, looked up without regard to case.

    Setting a name replaces all its values. A name that appears more than once
    reads as its values joined with ``", "``; use `get_all` to keep them apart.

    Args:
        source: A mapping or pairs of names and values.
    """

    def __init__(self, source: HeaderSource = ()) -> None:
        self._items: list[tuple[str, str]] = []
        # Names to hide in repr() besides the well-known ones, in lower case.
        self._secret: frozenset[str] = frozenset()
        pairs: Iterable[tuple[str, str]]
        if isinstance(source, Headers):
            pairs = source.pairs()
        elif isinstance(source, Mapping):
            pairs = cast(Mapping[str, str], source).items()
        else:
            pairs = source
        for name, value in pairs:
            self.add(name, value)

    def add(self, name: str, value: str) -> None:
        """Add a field and keep the ones that have the same name."""
        self._items.append((name, check_header_value(name, value)))

    def get_all(self, name: str) -> list[str]:
        """Return every value of a field, in order; empty if there is none."""
        key = name.lower()
        return [v for n, v in self._items if n.lower() == key]

    def pairs(self) -> list[tuple[str, str]]:
        """Return all fields in order, repeated names included."""
        return list(self._items)

    def copy(self) -> Headers:
        """Return an independent copy."""
        return Headers(self._items)

    def __getitem__(self, name: str) -> str:
        values = self.get_all(name)
        if not values:
            raise KeyError(name)
        return ", ".join(values)

    def __setitem__(self, name: str, value: str) -> None:
        check_header_value(name, value)
        key = name.lower()
        for index, (existing, _) in enumerate(self._items):
            if existing.lower() == key:
                rest = [i for i in self._items[index + 1 :] if i[0].lower() != key]
                self._items[index:] = [(name, value), *rest]
                return
        self._items.append((name, value))

    def __delitem__(self, name: str) -> None:
        if name not in self:
            raise KeyError(name)
        key = name.lower()
        self._items = [item for item in self._items if item[0].lower() != key]

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and bool(self.get_all(name))

    def __iter__(self) -> Iterator[str]:
        seen: set[str] = set()
        for name, _ in self._items:
            if name.lower() not in seen:
                seen.add(name.lower())
                yield name

    def __len__(self) -> int:
        return len({name.lower() for name, _ in self._items})

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Mapping):
            return NotImplemented
        mine = {name.lower(): value for name, value in self.items()}
        return mine == {str(name).lower(): value for name, value in other.items()}

    def __repr__(self) -> str:
        return f"Headers({redact_headers(self, self._secret)!r})"


def redact_headers(
    headers: Headers, secret: Iterable[str] = ()
) -> list[tuple[str, str]]:
    """Return the fields with secret values hidden.

    Args:
        headers: The fields to show.
        secret: Names to hide besides the well-known ones, in lower case.
    """
    hidden = SECRET_HEADERS.union(secret)
    return [
        (name, HIDDEN if name.lower() in hidden else value)
        for name, value in headers.pairs()
    ]


def redact_url(url: str, secret: Iterable[str] = ()) -> str:
    """Return the URL without user info and with secret query values hidden.

    Args:
        url: The URL to show.
        secret: Query names to hide besides the well-known ones.
    """
    parts = urlsplit(url)
    netloc = parts.netloc
    if "@" in netloc:
        netloc = f"{HIDDEN}@{netloc.rpartition('@')[2]}"
    hidden = SECRET_QUERY.union(name.lower() for name in secret)
    query = []
    for item in parts.query.split("&") if parts.query else []:
        name, equals, _ = item.partition("=")
        if equals and unquote_plus(name).lower() in hidden:
            item = f"{name}={HIDDEN}"
        query.append(item)
    return urlunsplit((parts.scheme, netloc, parts.path, "&".join(query), ""))
