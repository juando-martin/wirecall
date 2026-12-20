# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Finding out which endpoints return lists in pages, and how they are linked.

OpenAPI cannot describe this. It comes from the configuration, or from the extensions
of other generators. Everything is checked against the definition.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, fields
from typing import Any, Optional, Union

from .._pages import _steps
from ._definition import Definition, Json
from ._errors import GenerateError, Notes
from ._layout import literal
from ._models import RECEIVED, Models, Type, _list
from ._settings import PageSettings, Settings, as_place

_CURSORS = (
    "cursor", "after", "starting_after", "page_token", "pageToken", "next_token",
    "nextToken", "marker", "continuation_token", "offset", "page",
)  # fmt: skip
_NEXTS = (
    "next_cursor", "nextCursor", "next_page_token", "nextPageToken", "next_token",
    "nextToken", "next_marker", "next_page", "next_page.offset", "last_id",
    "meta.next_cursor", "meta.nextCursor", "pagination.next_cursor",
    "paging.next.after", "pagination.nextCursor", "response_metadata.next_cursor",
    "cursor", "next",
)  # fmt: skip
_LINKS = (
    "next", "next_page_uri", "next_url", "nextUrl", "links.next", "_links.next.href",
    "paging.next", "meta.next_page_url",
)  # fmt: skip
_MORES = ("has_more", "hasMore", "has_next_page", "hasNextPage", "meta.has_more")
_OFFSETS = ("offset", "skip")
_NUMBERS = ("page", "page_number", "pageNumber")
_TOTALS = ("total", "total_count", "totalCount", "meta.total", "pagination.total")
_PAGES = ("total_pages", "totalPages", "meta.total_pages", "pagination.total_pages")


class _Misfit(Exception):
    """An endpoint lacks something that its pagination needs."""


@dataclass(frozen=True)
class Subject:
    """What an endpoint offers for its pages.

    Attributes:
        place: The method and path, for the notes.
        keys: The names by which the configuration can mean it.
        query: The schemas of its query parameters.
        body: The schema of its JSON body, or ``None``.
        answer: The schema of its JSON answer.
        headers: The names of the headers that the answer declares, in small letters.
        empty: Whether the answer may have no body.
        extensions: The operation itself, with any extensions.
        can_suggest: Whether to note that it looks like a list in pages.
    """

    place: str
    keys: list[str]
    query: Json
    body: Any
    answer: Any
    headers: frozenset[str]
    empty: bool
    extensions: Json
    can_suggest: bool


@dataclass(frozen=True)
class Paged:
    """The result of `Pagination.find`.

    Attributes:
        style: The value of the option ``pagination``, as code.
        item: The type of an item, as code.
    """

    style: str
    item: str


class Pagination:
    """Finds the pagination of endpoints.

    Args:
        definition: The definition.
        settings: The configuration.
        models: The models.
        notes: Receives what cannot be expressed.
    """

    def __init__(
        self, definition: Definition, settings: Settings, models: Models, notes: Notes
    ) -> None:
        self.definition = definition
        self.settings = settings
        self.models = models
        self.notes = notes

    def find(self, subject: Subject, hint: str) -> Optional[Paged]:
        """Return how an endpoint is paginated, or ``None``.

        Raises:
            GenerateError: The configuration names the endpoint, but does not fit it.
        """
        for entry in self.settings.pagination:
            patterns = self.settings.pages(entry, subject.keys)
            if not patterns:
                continue
            named = any(pattern in subject.keys for pattern in patterns)
            try:
                made = self._fit(entry, subject, named)
            except _Misfit as error:
                if named:
                    raise GenerateError(
                        f"pagination does not fit {subject.place}: {error}"
                    ) from None
                continue
            for pattern in patterns:
                self.settings.use("pagination", pattern)
            return self._paged(made, subject, hint)
        unusable = False
        for name, read in (
            ("x-speakeasy-pagination", self._speakeasy),
            ("x-fern-pagination", self._fern),
        ):
            data = subject.extensions.get(name)
            if data in (None, False):
                continue
            try:
                return self._paged(
                    self._fit(read(data, subject), subject, True), subject, hint
                )
            except (_Misfit, GenerateError) as error:
                self.notes.add(
                    f"pagination in {name} that cannot be used",
                    f"{subject.place}: {error}",
                )
                unusable = True
        if subject.can_suggest and not unusable:
            self._suggest(subject)
        return None

    # -- looking into schemas -------------------------------------------------

    def _at(self, schema: Any, place: Any) -> Any:
        """Return the schema at a place, or ``None``."""
        for step in _steps(place):
            if isinstance(step, int):
                schema = self._items(schema)
            else:
                schema = self._properties(schema).get(step)
            if schema is None:
                return None
        return schema

    def _properties(self, schema: Any) -> Json:
        """Return the properties of an object."""
        return self.models.shape(schema).flat().properties

    def _items(self, schema: Any, depth: int = 0) -> Any:
        """Return the schema of the items of a list, or ``None`` if it is none."""
        target, _ = self.definition.follow(schema)
        kind = target.get("type")
        kinds = kind if isinstance(kind, list) else [kind]
        if "array" in kinds or (kind is None and "items" in target):
            return target.get("items", {})
        for word in ("allOf", "anyOf", "oneOf"):
            for part in _list(target, word) if depth < 20 else ():
                found = self._items(part, depth + 1)
                if found is not None:
                    return found
        return None

    def _is_list(self, schema: Any) -> bool:
        """Tell whether a value is always a list, or null."""
        return self._items(schema) is not None and self._kinds(schema) <= {"array"}

    def _kinds(self, schema: Any, depth: int = 0) -> set[str]:
        """Return the JSON types that a value can have; empty if it is not known."""
        target, _ = self.definition.follow(schema)
        kind = target.get("type")
        found = {str(k) for k in (kind if isinstance(kind, list) else [kind]) if k}
        for word in ("allOf", "anyOf", "oneOf"):
            for part in _list(target, word) if depth < 20 else ():
                found |= self._kinds(part, depth + 1)
        return found - {"null"}

    def _need(self, subject: Subject, what: str, place: Any, *kinds: str) -> None:
        """Raise unless the answer has a value of some type at a place."""
        if place is None:
            return
        schema = self._at(subject.answer, place)
        if schema is None:
            raise _Misfit(f"the answer has nothing at {what} = {_shown(place)}")
        found = self._kinds(schema)
        if found and not found & set(kinds):
            raise _Misfit(f"{what} = {_shown(place)} is of type {', '.join(found)}")

    # -- fitting --------------------------------------------------------------

    def _fit(self, entry: PageSettings, subject: Subject, named: bool) -> _Made:
        """Check an entry against an endpoint.

        Raises:
            _Misfit: It does not have what the entry needs.
        """
        items = self._list_place(entry, subject)
        whole = ("integer", "number")
        self._need(subject, "more", entry.more, "boolean")
        self._need(subject, "total", entry.total, *whole)
        self._need(subject, "pages", entry.pages, *whole)
        self._need(subject, "step", entry.step, *whole)
        arguments: list[str] = []
        options: dict[str, Any] = {}
        param: Any = entry.cursor or entry.page or entry.offset
        if entry.link is not None:
            name = "LinkPages"
            if entry.link is True:
                if "link" not in subject.headers and not named:
                    raise _Misfit("the answer declares no header Link")
            else:
                self._need(subject, "link", entry.link, "string")
                options["next"] = entry.link
        elif entry.cursor is not None:
            name = "CursorPages"
            self._need(subject, "next", entry.next, "string", "integer")
            options["next"] = entry.next
            if not isinstance(param, str) or param not in subject.query:
                try:
                    found = self._at(subject.body, param)
                except TypeError:
                    # A name such as "page[after]" is no place.
                    found = None
                if subject.body is None or found is None:
                    raise _Misfit(f"there is no parameter {_shown(param)}")
                options["into"] = "body"
            arguments.append(_code(param))
        else:
            name = "NumberPages" if entry.page is not None else "OffsetPages"
            if param not in subject.query:
                raise _Misfit(f"there is no query parameter {_shown(param)}")
            arguments.append(_code(param))
            options["step"], options["total"] = entry.step, entry.total
            options["pages"] = entry.pages
            usual = 1 if name == "NumberPages" else 0
            start = entry.start
            if start is None:
                start = self._default(subject.query[param], usual)
            if start != usual:
                options["start"] = start
        options["more"], options["items"] = entry.more, items
        may_omit = entry.may_omit_items
        if may_omit is None:
            may_omit = subject.empty or not self._is_required(subject.answer, items)
        if may_omit:
            options["may_omit_items"] = True
        arguments += [
            f"{key}={_code(value)}"
            for key, value in options.items()
            if value is not None
        ]
        return _Made(f"{name}({', '.join(arguments)})", items)

    def _list_place(self, entry: PageSettings, subject: Subject) -> Any:
        """Return the place of the list, or ``None`` if the answer is the list."""
        if entry.items is None:
            if not self._is_list(subject.answer):
                raise _Misfit("the answer is not a list; say where it is with items")
            return None
        if entry.items == "*":
            if self._is_list(subject.answer):
                return None
            lists = [
                name
                for name, schema in self._properties(subject.answer).items()
                if self._is_list(schema)
            ]
            if len(lists) != 1:
                raise _Misfit(f"the answer has {len(lists)} lists; name one with items")
            return as_place([lists[0]])
        schema = self._at(subject.answer, entry.items)
        if schema is None or not self._is_list(schema):
            raise _Misfit(f"there is no list at items = {_shown(entry.items)}")
        return entry.items

    def _is_required(self, schema: Any, items: Any) -> bool:
        """Tell whether the list is always there."""
        for step in _steps(items) if items is not None else ():
            if isinstance(step, str):
                if step not in self.models.shape(schema).flat().required:
                    return False
            schema = self._at(schema, (step,))
        return True

    def _default(self, schema: Any, usual: int) -> int:
        """Return the number of the first page, by the default of the parameter."""
        target, _ = self.definition.follow(schema)
        found = target.get("default")
        return found if type(found) is int and found in (0, 1) else usual

    def _paged(self, made: _Made, subject: Subject, hint: str) -> Paged:
        """Return the code for an endpoint."""
        schema = subject.answer
        if made.items is not None:
            schema = self._at(schema, made.items)
        item: Type = self.models.type(self._items(schema), hint, RECEIVED)
        self.models.library |= {"Paginated", "AsyncPaginated", made.style.split("(")[0]}
        return Paged(made.style, item.optional)

    # -- the extensions of other generators -----------------------------------

    def _speakeasy(self, data: Any, subject: Subject) -> PageSettings:
        """Read ``x-speakeasy-pagination``."""
        data = data if isinstance(data, dict) else {}
        kind, outputs = data.get("type"), data.get("outputs")
        outputs = outputs if isinstance(outputs, dict) else {}
        inputs = {
            item.get("type"): item.get("name")
            for item in _list(data, "inputs")
            if isinstance(item, dict) and isinstance(item.get("type"), str)
        }
        entry = PageSettings(operations=[subject.place])
        results = outputs.get("results")
        entry.items = "*" if results is None else _json_path(results)
        if kind == "cursor":
            entry.cursor = _text(inputs.get("cursor"), "the cursor")
            entry.next = _json_path(outputs.get("nextCursor"))
        elif kind == "url":
            entry.link = _json_path(outputs.get("nextUrl"))
        elif kind == "offsetLimit" and "page" in inputs:
            entry.page = _text(inputs["page"], "the page")
            if outputs.get("numPages") is not None:
                entry.pages = _json_path(outputs["numPages"])
        elif kind == "offsetLimit":
            entry.offset = _text(inputs.get("offset"), "the offset")
        else:
            raise _Misfit(f"the type {kind!r} is not known")
        entry.check("pagination")
        return entry

    def _fern(self, data: Any, subject: Subject) -> PageSettings:
        """Read ``x-fern-pagination``."""
        if data is True:
            data = self.definition.root.get("x-fern-pagination")
        data = data if isinstance(data, dict) else {}
        entry = PageSettings(operations=[subject.place])
        entry.items = _fern_path(data.get("results"), "response")
        if data.get("has-next-page") is not None:
            entry.more = _fern_path(data["has-next-page"], "response")
        links = [data[key] for key in ("next_uri", "next_path") if data.get(key)]
        if data.get("cursor") is not None:
            entry.cursor = _fern_path(data["cursor"], "request")
            entry.next = _fern_path(data.get("next_cursor"), "response")
        elif links:
            entry.link = _fern_path(links[0], "response")
        elif data.get("offset") is not None:
            name = _fern_path(data["offset"], "request")
            name = _text(name, "the offset")
            if data.get("step") is not None:
                entry.offset = name
            elif "page" in name.lower():
                entry.page = name
            else:
                raise _Misfit(f"{name!r} may be an offset or a page number")
        else:
            raise _Misfit("it has no cursor, link or offset")
        entry.check("pagination")
        return entry

    # -- suggestions ----------------------------------------------------------

    def _suggest(self, subject: Subject) -> None:
        """Note an endpoint that looks like a list in pages."""
        known = {*_CURSORS, *_OFFSETS, *_NUMBERS}
        names = [name for name in subject.query if name in known]
        if not names and "link" not in subject.headers:
            return
        items = None if self._is_list(subject.answer) else "*"
        try:
            items = self._list_place(PageSettings(items=items), subject)
        except _Misfit:
            return
        found = next((e for e in self._guesses(names, items, subject)), None)
        text = subject.place
        if found is not None:
            parts = [
                f"{f.name} = {_shown(value)}"
                for f in fields(found)
                if f.name not in ("operations", "skip")
                and (value := getattr(found, f.name)) is not None
            ]
            text = f"{text}: {', '.join(parts)}"
        self.notes.add("list in pages, see [[pagination]] in the settings", text)

    def _guesses(self, names: list[str], items: Any, subject: Subject) -> Any:
        """Yield the entries that would fit an endpoint, the likeliest first."""

        def first(places: tuple[str, ...], *kinds: str) -> Any:
            for place in places:
                schema = self._at(subject.answer, place)
                if schema is not None and self._kinds(schema) & set(kinds):
                    return place
            return None

        more = first(_MORES, "boolean")
        common: dict[str, Any] = {"operations": [], "more": more, "items": items}
        cursors = [name for name in names if name in _CURSORS]
        following = first(_NEXTS, "string")
        link = first(_LINKS, "string")
        entries = []
        if "link" in subject.headers:
            entries.append(PageSettings(link=True, **common))
        if link == "next" and set(cursors) - {"offset", "page"}:
            # It may as well be a cursor.
            found = self.definition.follow(self._at(subject.answer, link))[0]
            link = link if found.get("format") in ("uri", "url") else None
        if link is not None:
            entries.append(PageSettings(link=link, **common))
        # A number is a page or an offset, and no cursor that is a text.
        cursors = [n for n in cursors if self._kinds(subject.query[n]) != {"integer"}]
        if cursors and following is not None:
            entries.append(PageSettings(cursor=cursors[0], next=following, **common))
        last = [name for name in names if name in ("after", "starting_after")]
        if last:
            place = f"{items or ''}[-1].id"
            entries.append(PageSettings(cursor=last[0], next=place, **common))
        for name in names:
            if name in _OFFSETS:
                total = first(_TOTALS, "integer", "number")
                step = first(("limit",), "integer", "number")
                entries.append(
                    PageSettings(offset=name, total=total, step=step, **common)
                )
            if name in _NUMBERS:
                pages = first(_PAGES, "integer", "number")
                entries.append(PageSettings(page=name, pages=pages, **common))
        for entry in entries:
            try:
                self._fit(entry, subject, False)
            except (_Misfit, TypeError):
                continue
            yield entry


@dataclass(frozen=True)
class _Made:
    """An entry that fits: the code of its style, and the place of the list."""

    style: str
    items: Any


def _text(value: Any, what: str) -> str:
    """Return a name from an extension."""
    if not isinstance(value, str) or not value:
        raise _Misfit(f"{what} is not given")
    return value


def _json_path(path: Any) -> Union[str, list[Union[str, int]], None]:
    """Turn a simple JSONPath such as ``$.data[-1].id`` into a place.

    The path of the whole body gives ``None``.
    """
    if not isinstance(path, str) or not path.startswith("$"):
        raise _Misfit(f"the path {path!r} is not known")
    rest = re.sub(r"\[\(@\.length\s*-\s*1\)\]|\[-1:\]", "[-1]", path[1:])
    rest = rest.removesuffix("[*]")
    steps: list[Union[str, int]] = []
    while rest:
        found = re.match(
            r"\.([^.\[\]'\"*@()]+)|\[(-?\d{1,9})\]|\['([^']+)'\]|\[\"([^\"]+)\"\]", rest
        )
        if found is None:
            raise _Misfit(f"the path {path!r} is not known")
        index = found[2]
        steps.append(int(index) if index else found[1] or found[3] or found[4])
        rest = rest[found.end() :]
    return as_place(steps) if steps else None


def _fern_path(path: Any, start: str) -> Any:
    """Turn a path of Fern, such as ``$response.data``, into a place."""
    if isinstance(path, str) and (path + ".").startswith(f"${start}."):
        return _json_path("$" + path[len(start) + 1 :])
    raise _Misfit(f"the path {path!r} does not begin with ${start}")


def _shown(value: Any) -> str:
    """Write a value as in a TOML file."""
    return json.dumps(value)


def _code(value: Any) -> str:
    """Write a place, a name or a number as Python code."""
    if isinstance(value, (list, tuple)):
        inner = ", ".join(literal(step) for step in value)
        return f"({inner},)" if len(value) == 1 else f"({inner})"
    return literal(value)
