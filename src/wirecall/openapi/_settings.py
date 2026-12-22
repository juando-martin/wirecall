# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""The configuration file of the generator."""

from __future__ import annotations

import fnmatch
import keyword
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional, Union, get_args
from urllib.parse import urlsplit

from .._pages import _steps
from ._errors import GenerateError

Form = Literal["sync", "async"]
PythonType = Literal["str", "bytes", "datetime", "date", "time", "UUID", "Decimal"]


@dataclass
class OperationSettings:
    """The table ``[operations."..."]`` for one operation.

    Attributes:
        name: The name of the method, as ``service.method`` or ``method``.
        none_on: The statuses that give ``None``.
        media: The media type of the body to use.
        result_media: The media type of the result to use.
        events: Whether the schema of server-sent events describes their ``data``, or
            an ``envelope`` with ``event`` and ``data``.
        pagination: ``False`` if it must not be paginated.
        multi_segment: The path parameters that may contain slashes.
    """

    name: Optional[str] = None
    none_on: list[int] = field(default_factory=list)
    media: Optional[str] = None
    result_media: Optional[str] = None
    events: Optional[Literal["data", "envelope"]] = None
    pagination: bool = True
    multi_segment: list[str] = field(default_factory=list)


Place = Union[str, list[Union[int, str]]]


@dataclass
class PageSettings:
    """A table ``[[pagination]]``, which says how pages are linked.

    It needs one of ``cursor``, ``page``, ``offset`` and ``link``. Places are written
    like ``data[-1].id``, or as a list of keys and indexes.

    Attributes:
        operations: The operations that it is for, with ``*`` for any text.
        skip: Operations that it is not for.
        cursor: The parameter that gets a cursor.
        page: The parameter that gets a page number.
        offset: The parameter that gets an offset.
        link: The place of the URL of the next page, or ``True`` for the header
            ``Link``.
        next: The place of the next cursor.
        more: The place of a boolean that says whether there are more pages.
        items: The place of the list, or ``"*"`` for the only list.
        step: The place of the number of items that a page covers.
        total: The place of the number of all items.
        pages: The place of the number of all pages.
        start: The offset or number of the first page.
        may_omit_items: Whether the server leaves out an empty list. By default, the
            definition says so.
    """

    operations: list[str] = field(default_factory=list)
    skip: list[str] = field(default_factory=list)
    cursor: Optional[Place] = None
    page: Optional[str] = None
    offset: Optional[str] = None
    link: Union[bool, Place, None] = None
    next: Optional[Place] = None
    more: Optional[Place] = None
    items: Optional[Place] = None
    step: Optional[Place] = None
    total: Optional[Place] = None
    pages: Optional[Place] = None
    start: Optional[int] = None
    may_omit_items: Optional[bool] = None

    def check(self, where: str) -> None:
        """Raise if the entries do not fit together.

        Raises:
            GenerateError: They do not.
        """
        ways = ("cursor", "page", "offset", "link")
        given = [way for way in ways if getattr(self, way) is not None]
        if len(given) != 1 or self.link is False:
            raise GenerateError(f"{where} needs one of cursor, page, offset and link")
        if not self.operations:
            raise GenerateError(f"{where} needs operations")
        for name, way in (
            ("next", "cursor"),
            ("step", "offset"),
            ("total", "offset"),
            ("pages", "page"),
        ):
            if getattr(self, name) is not None and way not in given:
                raise GenerateError(f"{where}: {name} is only for {way}")
        if self.cursor is not None and self.next is None:
            raise GenerateError(f"{where}: cursor needs next")
        if self.start is not None:
            if self.start < 0 or not {"page", "offset"} & set(given):
                raise GenerateError(f"{where}: start is the number of the first page")
        for name in (
            "cursor",
            "link",
            "next",
            "more",
            "items",
            "step",
            "total",
            "pages",
        ):
            place = getattr(self, name)
            if place is None or place is True or (name == "items" and place == "*"):
                continue
            place = as_place(place)
            setattr(self, name, place)
            if name == "cursor" and place and isinstance(place, str):
                # It may be a query parameter, which can have any name.
                continue
            try:
                _steps(tuple(place) if isinstance(place, list) else place)
            except TypeError as error:
                raise GenerateError(f"{where}.{name}: {error}") from None


def as_place(place: Place) -> Any:
    """Return a place as a text if it can be one, or else as a tuple."""
    if isinstance(place, str):
        return place
    text = ""
    for step in place:
        text += f"[{step}]" if isinstance(step, int) else f".{step}" if text else step
    try:
        if _steps(text) == tuple(place):
            return text
    except TypeError:
        pass
    return tuple(place)


@dataclass
class Choice:
    """The tables ``[only]`` and ``[skip]``.

    Attributes:
        tags: Tags of operations.
        operations: Values of ``operationId``, or ``GET /path``. ``*`` stands for
            any text.
    """

    tags: list[str] = field(default_factory=list)
    operations: list[str] = field(default_factory=list)


@dataclass
class Settings:
    """What the configuration file can say.

    Attributes:
        client: The name of the client class.
        forms: The kinds of client to write.
        lenient: Whether every field of a received model may be missing.
        descriptions: Whether to copy the descriptions of parameters and fields.
        examples: Whether to write the example responses into ``examples.py``.
        services: New names of services, by tag.
        models: New names of models, by the name in the definition.
        optional_fields: Fields that may be missing, by model.
        formats: The Python type for a ``format`` of strings.
        operations: Settings of operations, by ``operationId`` or ``GET /path``.
        pagination: How lists in pages are linked. The first entry that fits counts.
        trusted_servers: Other servers that may get the credentials.
        only: Leaves out everything else.
        skip: Leaves this out.
    """

    client: Optional[str] = None
    forms: list[Form] = field(default_factory=lambda: ["sync", "async"])
    lenient: bool = False
    descriptions: bool = True
    examples: bool = True
    services: dict[str, str] = field(default_factory=dict)
    models: dict[str, str] = field(default_factory=dict)
    optional_fields: dict[str, list[str]] = field(default_factory=dict)
    formats: dict[str, PythonType] = field(default_factory=dict)
    operations: dict[str, OperationSettings] = field(default_factory=dict)
    pagination: list[PageSettings] = field(default_factory=list)
    trusted_servers: list[str] = field(default_factory=list)
    only: Optional[Choice] = None
    skip: Choice = field(default_factory=Choice)

    def __post_init__(self) -> None:
        self._unused: set[tuple[str, ...]] = {
            *(("services", key) for key in self.services),
            *(("models", key) for key in self.models),
            *(("operations", key) for key in self.operations),
            *(("trusted_servers", url) for url in self.trusted_servers),
            *(
                ("optional_fields", key, name)
                for key, names in self.optional_fields.items()
                for name in names
            ),
        }
        for table, choice in (("only", self.only), ("skip", self.skip)):
            if choice is not None:
                self._unused |= {(table, "tags", tag) for tag in choice.tags}
                self._unused |= {(table, "operations", o) for o in choice.operations}
        self._trusted: dict[str, list[str]] = {}
        for url in self.trusted_servers:
            origin = server_origin(url)
            if origin is None:
                raise GenerateError(f"trusted_servers: {url!r} is not a server")
            self._trusted.setdefault(origin, []).append(url)
        if self.client is not None:
            _check_name(self.client, "client")
        for table in ("services", "models"):
            for key, name in getattr(self, table).items():
                _check_name(name, f"{table}.{key}")
        for key, operation in self.operations.items():
            if operation.name is not None:
                parts = operation.name.split(".")
                if len(parts) > 2:
                    raise GenerateError(f"operations.{key}: name has too many dots")
                for part in parts:
                    _check_name(part, f"operations.{key}")
            for status in operation.none_on:
                if status != 304 and not 400 <= status < 500:
                    raise GenerateError(
                        f"operations.{key}: none_on accepts 4xx statuses and 304, "
                        f"not {status}"
                    )
        for number, entry in enumerate(self.pagination, 1):
            entry.check(f"pagination {number}")
            self._unused |= {("pagination", pattern) for pattern in entry.operations}
            self._unused |= {("pagination.skip", pattern) for pattern in entry.skip}
        if not self.forms:
            raise GenerateError("forms cannot be empty")

    def use(self, *entry: str) -> None:
        """Remember that an entry was good for something."""
        self._unused.discard(entry)

    def check_used(self) -> None:
        """Raise if an entry did not match anything in the definition."""
        if self._unused:
            names = ", ".join(".".join(entry) for entry in sorted(self._unused))
            raise GenerateError(
                f"the configuration has entries that match nothing in the "
                f"definition: {names}"
            )

    def operation(self, keys: list[str]) -> OperationSettings:
        """Return the settings of an operation, by any of its names."""
        for key in keys:
            if key in self.operations:
                self.use("operations", key)
                return self.operations[key]
        return OperationSettings()

    def wants(self, keys: list[str], tags: list[str]) -> bool:
        """Tell whether an operation belongs to the client."""

        def listed(table: str, choice: Choice) -> bool:
            found = False
            for tag in tags:
                if tag in choice.tags:
                    self.use(table, "tags", tag)
                    found = True
            for pattern in choice.operations:
                if any(fnmatch.fnmatchcase(key, pattern) for key in keys):
                    self.use(table, "operations", pattern)
                    found = True
            return found

        wanted = self.only is None or listed("only", self.only)
        return not listed("skip", self.skip) and wanted

    def pages(self, entry: PageSettings, keys: list[str]) -> list[str]:
        """Return the patterns of an entry that mean an operation.

        They count as used only when the entry fits the operation.
        """

        def matching(patterns: list[str]) -> list[str]:
            return [
                pattern
                for pattern in patterns
                if pattern in keys
                or any(fnmatch.fnmatchcase(key, pattern) for key in keys)
            ]

        if skipped := matching(entry.skip):
            for pattern in skipped:
                self.use("pagination.skip", pattern)
            return []
        return matching(entry.operations)

    def trusts(self, url: str) -> bool:
        """Tell whether a server may get the credentials."""
        entries = self._trusted.get(server_origin(url) or "", [])
        for entry in entries:
            self.use("trusted_servers", entry)
        return bool(entries)

    def may_miss(self, names: tuple[str, ...], wire: str) -> bool:
        """Tell whether a required field of a model is listed as optional."""
        for name in names:
            if wire in self.optional_fields.get(name, ()):
                self.use("optional_fields", name, wire)
                return True
        return False


def server_origin(url: str) -> Optional[str]:
    """Return the scheme, host and port of a server, or ``None`` if it has none."""
    from .._messages import origin_of

    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return None
        return str(origin_of(url))
    except ValueError:
        return None


def _check_name(name: str, place: str) -> None:
    """Raise if a name cannot be used in Python."""
    if not name.isidentifier() or not name.isascii() or keyword.iskeyword(name):
        raise GenerateError(f"{place}: {name!r} is not a valid Python name")


def read_settings(path: Path) -> Settings:
    """Read a configuration file.

    Raises:
        GenerateError: It cannot be read, or has wrong entries.
    """
    try:
        data = tomllib.loads(path.read_text("utf-8"))
    except (OSError, ValueError) as error:
        raise GenerateError(f"cannot read {path}: {error}") from None
    try:
        return make_settings(data)
    except GenerateError as error:
        raise GenerateError(f"{path}: {error}") from None


def make_settings(data: dict[str, Any]) -> Settings:
    """Check the types of a configuration.

    Raises:
        GenerateError: An entry does not exist or has the wrong type.
    """
    from .. import Converter, StructureError

    data = dict(data)
    operations = data.get("operations")
    if isinstance(operations, dict):
        data["operations"] = {
            key: {**value, "none_on": [value["none_on"]]}
            if isinstance(value, dict) and type(value.get("none_on")) is int
            else value
            for key, value in operations.items()
        }
    try:
        settings: Settings = Converter(unknown="error").structure(data, Settings)
    except StructureError as error:
        raise GenerateError(f"{error.path.lstrip('.')}: {error.reason}") from None
    return settings


PYTHON_TYPES: tuple[str, ...] = get_args(PythonType)
