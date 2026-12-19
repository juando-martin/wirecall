# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""Read-only access to JSON objects of unknown shape."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any


def wrap(value: Any) -> Any:
    """Make a JSON value read-only."""
    if isinstance(value, dict):
        return JsonObject(value)
    if isinstance(value, list):
        return tuple(wrap(item) for item in value)
    return value


class JsonObject(Mapping[str, Any]):
    """A JSON object whose keys can also be read as attributes.

    Nested objects are `JsonObject` too, and arrays are tuples. Use
    ``obj["items"]`` for a key that has the name of a mapping method.

    Args:
        data: The decoded object. It is not copied.
    """

    __slots__ = ("_data",)

    def __init__(self, data: Mapping[str, Any]) -> None:
        self._data = data

    def __getitem__(self, key: str) -> Any:
        return wrap(self._data[key])

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") or name == "_data":
            raise AttributeError(name)
        try:
            return wrap(self._data[name])
        except KeyError:
            raise AttributeError(f"the JSON object has no key {name!r}") from None

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def __hash__(self) -> int:
        return hash(tuple(sorted((k, repr(v)) for k, v in self._data.items())))

    def __eq__(self, other: object) -> bool:
        if isinstance(other, JsonObject):
            return bool(self._data == other._data)
        return bool(self._data == other)

    def __repr__(self) -> str:
        return f"JsonObject({dict(self._data)!r})"
