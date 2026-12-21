# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""The webhooks and callbacks of a definition: what the API sends to you."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Optional

from .._webhooks import _same_json
from ._definition import Definition, Json
from ._errors import Notes
from ._layout import docstring, literal, wrap
from ._models import HOOK, RECEIVED, Models
from ._names import MEMBERS, pascal, snake, unique

_METHODS = ("post", "put", "patch", "get", "delete", "options", "head", "trace")
# Names that an attribute must not hide: those of WebhookSet, and those that
# later lines of the class body use, such as ``str`` as a model.
_TAKEN = {"read", "find", "converter", "wirecall", *MEMBERS}


@dataclass
class Hook:
    """One webhook or callback, ready to be written.

    Attributes:
        attribute: The name of the attribute.
        name: The name in the definition.
        model: The code of the type of its body.
        match: The constants that tell it apart.
        allows: The values that each property of the top level may have, or
            ``None`` for any.
        anything: Whether the body may have any key with any value.
        closed: Whether the body may have no keys besides those in ``allows``.
    """

    attribute: str
    name: str
    model: str
    match: dict[str, Any] = field(default_factory=dict)
    allows: dict[str, Optional[list[Any]]] = field(default_factory=dict)
    anything: bool = False
    closed: bool = False


def _json_schema(definition: Definition, operation: Json) -> tuple[bool, Any]:
    """Return whether there is a JSON body, and its schema."""
    request, _ = definition.follow(operation.get("requestBody"))
    content = request.get("content")
    content = content if isinstance(content, dict) else {}
    for media, value in content.items():
        kind = str(media).split(";")[0].strip().lower()
        if (kind == "application/json" or kind.endswith("+json")) and isinstance(
            value, dict
        ):
            return True, value.get("schema")
    return False, None


class Hooks:
    """Finds the webhooks and callbacks of a definition.

    Args:
        definition: The definition.
        models: Receives the models of their bodies.
        notes: Receives what cannot be expressed.
    """

    def __init__(self, definition: Definition, models: Models, notes: Notes) -> None:
        self.definition = definition
        self.models = models
        self.notes = notes
        # The callbacks of all operations share one class.
        self._callback_names = set(_TAKEN)
        self._callback_keys: set[str] = set()
        self._done: set[str] = set()

    def webhooks(self) -> list[Hook]:
        """Return the webhooks of the root."""
        found: list[Hook] = []
        taken = set(_TAKEN)
        keys: set[str] = set()
        raw = self.definition.root.get("webhooks")
        for key, item in (raw if isinstance(raw, dict) else {}).items():
            path, _ = self.definition.follow(item, f"webhooks.{key}")
            found += self._item(str(key), path, f"webhooks.{key}", taken, keys)
        if found:
            self.models.reserved.add("Webhooks")
        return _share_match(found)

    def callbacks(self, base: str, operation: Json, place: str) -> list[Hook]:
        """Return the callbacks of one operation.

        Args:
            base: The name of the endpoint, for the attribute names.
            operation: The operation in the definition.
            place: Where it is, for the notes.
        """
        found: list[Hook] = []
        if place in self._done:
            # Another variant of the same endpoint.
            return found
        self._done.add(place)
        raw, _ = self.definition.follow(operation.get("callbacks"))
        for key, value in raw.items():
            callback, _ = self.definition.follow(value, f"{place}.callbacks.{key}")
            for expression, item in callback.items():
                path, _ = self.definition.follow(item, place)
                where = f"{place}.callbacks.{key}.{expression}"
                names, keys = self._callback_names, self._callback_keys
                # Endpoints of two services may share a name, and a callback may
                # have several URLs; a number tells them apart.
                label, number = f"{base}_{key}", 1
                while _labels(label) & keys:
                    number += 1
                    label = f"{base}_{key}_{number}"
                found += self._item(label, path, where, names, keys)
        for hook in found:
            # Each callback has a URL of its own, so nothing has to tell it apart.
            hook.match = {}
        if found:
            self.models.reserved.add("Callbacks")
        return found

    def _item(
        self, name: str, path: Json, where: str, taken: set[str], keys: set[str]
    ) -> list[Hook]:
        """Return the hooks of one path item, one for each method with a body.

        Args:
            name: The name of the webhook or callback.
            path: The path item.
            where: The place, for the notes.
            taken: The attribute names of the class.
            keys: The names of the class, where ``_`` and ``-`` count the same.
        """
        methods = [m for m in _METHODS if isinstance(path.get(m), dict)]
        found = []
        for method in methods:
            operation: Json = path[method]
            label = name if len(methods) == 1 else f"{name}_{method}"
            here = f"{where}.{method}"
            has_json, schema = _json_schema(self.definition, operation)
            if not has_json:
                self.notes.add("webhook or callback without a JSON body", here)
                continue
            key = label.replace("_", "-")
            if key in keys:
                # WebhookSet could not tell them apart by name.
                self.notes.add("webhook with the name of another one", here)
                continue
            keys.add(key)
            hint = pascal(label)
            # A request body, written by the server of the API, that this side reads.
            tp = self.models.type(schema, hint, HOOK, where=here)
            attribute = unique([snake(label), f"{snake(label)}_hook"], taken)
            match, allows, anything = self._match(schema)
            model = tp.optional
            if model in ("str", "bytes"):
                # A JSON string; str and bytes alone are the body as it came.
                model = f"wirecall.Json[{model}]"
            target, _ = self.definition.follow(schema)
            closed = target.get("additionalProperties") is False or (
                target.get("unevaluatedProperties") is False
            )
            hook = Hook(attribute, label, model, match, allows, anything, closed)
            found.append(hook)
        return found

    def _match(self, schema: Any) -> tuple[dict[str, Any], dict[str, Any], bool]:
        """Return the required properties of the top level with one value.

        Returns:
            Those properties, the values that each property may have, and
            whether the body may have any key with any value.
        """
        shape = self.models.shape(schema)
        anything = shape.open or bool(shape.variants) or not shape.properties
        found: dict[str, Any] = {}
        allows: dict[str, Optional[list[Any]]] = {}
        for wire, raw in shape.properties.items():
            if self.models._one_way(raw) == RECEIVED:
                continue  # left out of a request body, so it may be missing
            prop, _ = self.definition.follow(raw)
            if "const" in prop:
                values: Optional[list[Any]] = [prop["const"]]
            else:
                enum = prop.get("enum")
                values = enum if isinstance(enum, list) and enum else None
            if wire in shape.loose:
                values = None  # one of the alternatives allows any value
            allows[wire] = values
            if wire not in shape.required or values is None or len(values) != 1:
                continue
            value = values[0]
            if isinstance(value, float) and not math.isfinite(value):
                continue  # no literal in Python code
            if isinstance(value, (str, int, float, bool)):
                found[wire] = value
        return found, allows, anything


def _labels(label: str) -> set[str]:
    """Return the names that `Hooks._item` may give the methods of a path item."""
    names = {label, *(f"{label}_{method}" for method in _METHODS)}
    return {name.replace("_", "-") for name in names}


def _admits(values: Optional[list[Any]], value: Any) -> bool:
    """Tell whether a property with these values may have a value, as JSON compares."""
    if values is None:
        return True
    return any(_same_json(v, value) for v in values)


def _share_match(hooks: list[Hook]) -> list[Hook]:
    """Take ``match`` from hooks that another could be mistaken for."""
    lost: set[int] = set()
    for one in hooks:
        for other in hooks:
            if one is other or not one.match:
                continue
            # Could a body of the other one have all of these values?
            # A key that it does not declare may still be there, unless it is closed.
            if other.anything or all(
                _admits(other.allows[key], value)
                if key in other.allows
                else not other.closed
                for key, value in one.match.items()
            ):
                lost.update((id(one), id(other)))
    for hook in hooks:
        if id(hook) in lost:
            hook.match = {}
    return hooks


def render_hooks(
    title: str, webhooks: list[Hook], callbacks: list[Hook], camel: bool, best: bool
) -> str:
    """Write the classes of ``webhooks.py``.

    They use ``wirecall.Webhook``, so that a model may be called ``Webhook``.

    Args:
        title: The title of the API.
        webhooks: The webhooks.
        callbacks: The callbacks.
        camel: Whether names in JSON are written like ``photoUrls``.
        best: Whether unions pick the model that knows most of the keys.
    """
    converter = ["field_name=wirecall.camel_case"] if camel else []
    converter += ['unions="best"'] if best else []
    parts = []
    for kind, hooks in (("Webhooks", webhooks), ("Callbacks", callbacks)):
        if not hooks:
            continue
        what = "webhooks" if kind == "Webhooks" else "callbacks of operations"
        lines = [
            f"class {kind}(wirecall.WebhookSet):",
            docstring(f"The {what} that {title} sends to you.", 4).rstrip("\n"),
        ]
        if converter:
            # The models leave out names that the client's converter works out.
            lines += ["", f"    converter = wirecall.Converter({', '.join(converter)})"]
        for hook in hooks:
            arguments = [literal(hook.name), hook.model]
            if hook.match:
                pairs = ", ".join(
                    f"{literal(k)}: {literal(v)}" for k, v in hook.match.items()
                )
                arguments.append(f"match={{{pairs}}}")
            lines.append("")
            head = (
                f"{hook.attribute}: wirecall.Webhook[{hook.model}] = wirecall.Webhook("
            )
            lines.append(wrap(f"{head}{', '.join(arguments)})", 4))
        parts.append("\n".join(lines))
    return "\n\n\n".join(parts)
