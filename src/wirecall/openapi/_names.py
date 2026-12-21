# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Turning the names of a definition into Python names."""

from __future__ import annotations

import keyword
import re
import unicodedata
from typing import Iterable

#: What generated files may import. A model or a service never gets such a name.
TYPING = ("Annotated", "Any", "Dict", "List", "Literal", "Optional", "Tuple", "Union")
OURS = (
    "ApiKeyAuth",
    "AsyncClient",
    "AsyncLines",
    "AsyncService",
    "AsyncStream",
    "BasicAuth",
    "BearerAuth",
    "Body",
    "BodyParam",
    "Client",
    "Converter",
    "DELETE",
    "File",
    "FileParam",
    "Form",
    "FormParam",
    "GET",
    "HEAD",
    "HTTP",
    "Header",
    "HeaderParam",
    "Headers",
    "Json",
    "JsonBody",
    "JsonName",
    "Lines",
    "MultiAuth",
    "OPTIONS",
    "PATCH",
    "POST",
    "PUT",
    "PathParam",
    "Query",
    "QueryParam",
    "Service",
    "Stream",
    "UNSET",
    "Unset",
    "Upload",
    "camel_case",
    "service",
)
#: The same, but only if the client uses them, as many APIs have models called Event.
LIBRARY = (
    "AsyncPaginated",
    "CursorPages",
    "Event",
    "LinkPages",
    "NumberPages",
    "OffsetPages",
    "Paginated",
)
OTHERS = ("Decimal", "Path", "UUID", "dataclass", "dt")
SCALARS = ("bool", "bytes", "float", "int", "str")

#: A name in a class hides a type of the same name from the annotations below it.
MEMBERS = frozenset({*SCALARS, "dt", "service", "camel_case", "dataclass"})
TYPE_NAMES = frozenset({*TYPING, *OURS, *OTHERS, "None", "True", "False"})

_SMALL = {"a", "an", "the"}
_LINKS = {"and", "at", "by", "for", "from", "in", "is", "of", "on", "or", "to", "with"}


def words(text: str) -> list[str]:
    """Split a name of any style into words of ASCII letters and digits."""
    text = re.sub(r"(?<![0-9A-Za-z])\+(?=\d)", " plus ", text)
    text = re.sub(r"(?<![0-9A-Za-z])-(?=\d)", " minus ", text)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = text.replace("'", "")
    return re.findall(r"[vV]\d+|[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+", text)


def snake(text: str) -> str:
    """Return a name for a variable, such as ``photo_urls``."""
    if not re.fullmatch(r"[a-z][a-z0-9]*(_[a-z0-9]+)*", text, re.ASCII):
        text = "_".join(word.lower() for word in words(text)) or "value"
    if text[0].isdigit():
        text = f"n{text}"
    return f"{text}_" if keyword.iskeyword(text) or text == "self" else text


def pascal(text: str) -> str:
    """Return a name for a class, such as ``PetFood``."""
    name = "".join(word[0].upper() + word[1:] for word in words(text)) or "Model"
    return f"Model{name}" if name[0].isdigit() else name


def singular(word: str) -> str:
    """Return the singular of a common English plural."""
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("ss", "us", "is")) or not word.endswith("s"):
        return word
    return word[:-1]


def unique(candidates: Iterable[str], taken: set[str]) -> str:
    """Return the first free name, or the last one with a number, and take it."""
    name = ""
    for name in candidates:
        if name not in taken:
            break
    else:
        base, number = name.rstrip("_"), 2
        while (name := f"{base}_{number}" if base.islower() else f"{base}{number}") in (
            taken
        ):
            number += 1
    taken.add(name)
    return name


def own_words(group: str) -> set[str]:
    """Return the words that repeat the name of a service."""
    found = {word.lower() for word in words(group)}
    return found | {singular(word) for word in found} | {f"{word}s" for word in found}


def method_names(group: str, path: str, verb: str, operation_id: str) -> list[str]:
    """Return names for the method of an operation, the best first.

    Args:
        group: The name of the service.
        path: The path of the operation.
        verb: The HTTP method, in small letters.
        operation_id: The ``operationId``, or an empty text.
    """
    path, *extra = re.split(r"[?#]", path)
    from_path = _name_from_path(group, path, verb)
    if extra:
        extra = [snake("_".join([from_path, *extra]))]
    operation_id = operation_id.strip()
    # FastAPI appends the path and the method: read_item_items__item_id__get.
    tail = re.sub(r"\W", "_", path) + "_" + verb
    if operation_id.lower().endswith(tail.lower()):
        operation_id = operation_id[: -len(tail)]
    own = own_words(group)
    parts = [w.lower() for w in words(re.split(r"[/.]", operation_id)[-1])]
    whole = [word for word in (w.lower() for w in words(operation_id))]
    if not parts or _repeats_path(parts, path, verb):
        return [from_path, *extra, *([snake(operation_id)] if parts else [])]
    short = _without(parts, own)
    if not short or short[0] in _LINKS or short[-1] in _LINKS:
        short = parts
    return [snake("_".join(p)) for p in (short, parts, whole)]


def _without(parts: list[str], own: set[str]) -> list[str]:
    """Remove the name of the service at the start, or right after the verb.

    Further on, it matters: ``create_booking_payment`` does not create a booking.
    """
    parts = [word for word in parts if word not in _SMALL]
    start = 0 if parts and parts[0] in own else 1
    end = start
    while end < len(parts) and parts[end] in own:
        end += 1
    return parts[:start] + parts[end:]


def _repeats_path(parts: list[str], path: str, verb: str) -> bool:
    """Tell whether an ``operationId`` is only the method and the path."""
    if parts[0] != verb or len(parts) < 2:
        return False
    flat = "".join(words(path)).lower()
    fixed = "".join(words(re.sub(r"\{[^}]*\}", "", path))).lower()
    versionless = re.sub(r"^(api)?v\d+", "", fixed)
    rest = "".join(parts[1:])
    if rest in (flat, fixed) or rest == versionless:
        return True
    # GetCustomersCustomer repeats /v1/customers/{customer} word by word.
    in_path = {w.lower() for w in words(path)}
    nouns = len([p for p in path.split("/") if p and not re.fullmatch(r"v\d+", p)])
    return nouns > 1 and all(p in in_path for p in parts[1:]) and len(parts) > nouns


def _name_from_path(group: str, path: str, verb: str) -> str:
    """Name an operation after its method and the end of its path."""
    steps = [step for step in path.split("/") if step]
    own = own_words(group)
    start = 0
    for index, step in enumerate(steps):
        if "{" not in step and {w.lower() for w in words(step)} & own:
            start = index + 1
            break
        if re.fullmatch(r"v\d+|api", step):
            start = index + 1
    fixed = [snake(step) for step in steps[start:] if "{" not in step]
    item = path.rstrip("/").endswith("}")
    if verb == "get":
        action = "get" if item else "list"
    elif verb == "post":
        action = "create" if not item else "update"
    else:
        action = {"put": "replace", "patch": "update"}.get(verb, verb)
    return snake("_".join([action, *fixed]))


def group_from_path(path: str) -> str:
    """Return the first part of a path that says something."""
    for step in re.split(r"[?#]", path)[0].split("/"):
        if step and "{" not in step and not re.fullmatch(r"(?i)v?\d[\d.-]*|api", step):
            if words(step):
                return step
    return "root"


def client_name(title: str) -> str:
    """Make the name of the client class from the title of the API."""
    title = re.split(r"\s+[-–—|:]\s+|\(", title)[0]
    noise = {"api", "apis", "rest", "openapi", "specification", "spec", "the"}
    kept = [
        word
        for word in re.split(r"\s+", title)
        if word.lower() not in noise and not re.fullmatch(r"v?\d[\d.]*", word)
    ]
    name = pascal(" ".join(kept)) if words(" ".join(kept)) else "Api"
    return f"{name}Api" if name in TYPE_NAMES else name
