# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The configuration file of the generator."""

from __future__ import annotations

import fnmatch
import keyword
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional, get_args
from urllib.parse import urlsplit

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
        multi_segment: The path parameters that may contain slashes.
    """

    name: Optional[str] = None
    none_on: list[int] = field(default_factory=list)
    media: Optional[str] = None
    multi_segment: list[str] = field(default_factory=list)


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
        services: New names of services, by tag.
        models: New names of models, by the name in the definition.
        optional_fields: Fields that may be missing, by model.
        formats: The Python type for a ``format`` of strings.
        operations: Settings of operations, by ``operationId`` or ``GET /path``.
        trusted_servers: Other servers that may get the credentials.
        only: Leaves out everything else.
        skip: Leaves this out.
    """

    client: Optional[str] = None
    forms: list[Form] = field(default_factory=lambda: ["sync", "async"])
    lenient: bool = False
    descriptions: bool = True
    services: dict[str, str] = field(default_factory=dict)
    models: dict[str, str] = field(default_factory=dict)
    optional_fields: dict[str, list[str]] = field(default_factory=dict)
    formats: dict[str, PythonType] = field(default_factory=dict)
    operations: dict[str, OperationSettings] = field(default_factory=dict)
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
