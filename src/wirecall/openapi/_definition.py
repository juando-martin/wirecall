# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Reading a definition and following its references."""

from __future__ import annotations

import json
import re
from contextlib import suppress
from pathlib import Path, PurePosixPath
from typing import Any, Optional
from urllib.parse import unquote

from ._errors import GenerateError, Notes

Json = dict[str, Any]

#: More values than any real definition has.
_MOST_VALUES = 20_000_000


def _yaml_loader() -> Any:
    """Return a loader that follows YAML 1.2, as OpenAPI wants.

    PyYAML follows version 1.1, where ``no`` is false and ``2026-01-01`` a date.
    """
    try:
        import yaml
    except ImportError:
        raise GenerateError(
            "reading YAML needs PyYAML: pip install 'wirecall[openapi]'"
        ) from None
    base: Any = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

    class Loader(base):  # type: ignore[misc]
        yaml_implicit_resolvers: dict[str, Any] = {}

    for tag, pattern, first in (
        ("bool", r"true|True|TRUE|false|False|FALSE", "tTfF"),
        ("null", r"~|null|Null|NULL|", ["~", "n", "N", ""]),
        ("int", r"[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+", "-+0123456789"),
        (
            "float",
            r"[-+]?(\.[0-9]+|[0-9]+(\.[0-9]*)?)([eE][-+]?[0-9]+)?",
            "-+0123456789.",
        ),
        ("merge", r"<<", "<"),
    ):
        Loader.add_implicit_resolver(
            f"tag:yaml.org,2002:{tag}", re.compile(f"^(?:{pattern})$"), list(first)
        )

    def integer(loader: Any, node: Any) -> int:
        text = loader.construct_scalar(node)
        # 010 is ten in YAML 1.2, and eight in 1.1.
        based = text.startswith(("0o", "0x"))
        return int(text, 0) if based else int(text)

    Loader.add_constructor("tag:yaml.org,2002:int", integer)
    return Loader


def read_data(path: Path) -> Any:
    """Read a JSON or YAML file.

    Raises:
        GenerateError: The file does not exist or is not valid.
    """
    try:
        text = path.read_text("utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        raise GenerateError(f"cannot read {path}: {error}") from None
    try:
        if path.suffix.lower() == ".json":
            return json.loads(text)
        if text.lstrip().startswith("{"):
            # JSON under another name, or YAML that looks like it.
            with suppress(ValueError):
                return json.loads(text)
        import yaml

        return yaml.load(text, _yaml_loader())
    except ImportError:
        return _yaml_loader()  # explains what to install
    except (ValueError, RecursionError) as error:
        raise GenerateError(f"{path} is not valid: {error}") from None
    except Exception as error:
        if type(error).__module__.startswith("yaml"):
            raise GenerateError(f"{path} is not valid YAML: {error}") from None
        raise


def _text_keys(data: Any) -> Any:
    """Make every key a string, because YAML reads the status 200 as a number.

    Raises:
        GenerateError: The aliases of a YAML file make it grow without measure.
    """
    # What an alias repeats stays one object, but counts each time.
    done: dict[int, tuple[Any, int]] = {}

    def visit(node: Any) -> tuple[Any, int]:
        if not isinstance(node, (dict, list)):
            return node, 1
        if id(node) in done:
            return done[id(node)]
        new: Any
        if isinstance(node, dict):
            pairs = [(key, visit(value)) for key, value in node.items()]
            new = {k if isinstance(k, str) else json.dumps(k): v for k, (v, _) in pairs}
            size = 1 + sum(count for _, (_, count) in pairs)
        else:
            items = [visit(item) for item in node]
            new = [item for item, _ in items]
            size = 1 + sum(count for _, count in items)
        if size > _MOST_VALUES:
            raise GenerateError("the definition is too large; its aliases repeat a lot")
        done[id(node)] = new, size
        return new, size

    return visit(data)[0]


def _anchors(data: Any) -> dict[str, str]:
    """Return the place of each ``$anchor`` of a file, as a pointer."""
    found: dict[str, str] = {}
    seen: set[int] = set()

    def visit(node: Any, pointer: str) -> None:
        if not isinstance(node, (dict, list)) or id(node) in seen:
            return
        seen.add(id(node))
        if isinstance(node, dict):
            for word in ("$anchor", "$dynamicAnchor"):
                if isinstance(node.get(word), str):
                    found.setdefault(node[word], pointer)
            for key, value in node.items():
                visit(value, f"{pointer}/{key.replace('~', '~0').replace('/', '~1')}")
        else:
            for index, value in enumerate(node):
                visit(value, f"{pointer}/{index}")

    visit(data, "")
    return found


class Definition:
    """An OpenAPI document, with the files that it refers to.

    Args:
        path: The main file.
        external_refs: Whether references to other files may be followed. They must
            be in the folder of the main file, or below it.

    Raises:
        GenerateError: It is not a supported definition.
    """

    def __init__(self, path: Path, external_refs: bool = False) -> None:
        self.path = path
        self.external_refs = external_refs
        self.notes = Notes()
        self._main = path.resolve()
        self._folder = self._main.parent
        self._files: dict[str, Any] = {"": self._read(path, "")}
        self._targets: dict[str, Any] = {}
        self._merged: dict[int, Json] = {}
        self.root = self._files[""]
        self._check()

    def _check(self) -> None:
        """Reject what is not OpenAPI 3."""
        if not isinstance(self.root, dict):
            raise GenerateError(f"{self.path} is not an OpenAPI definition")
        if "swagger" in self.root:
            raise GenerateError(
                f"{self.path} uses Swagger {self.root['swagger']}; convert it to "
                f"OpenAPI 3 first, for example with https://converter.swagger.io"
            )
        version = str(self.root.get("openapi", ""))
        if not re.match(r"3\.[012](\.|$)", version):
            found = f"version {version!r}" if version else "no version"
            raise GenerateError(
                f"{self.path} has {found}; OpenAPI 3.0, 3.1 and 3.2 are supported"
            )

    def _read(self, path: Path, name: str) -> Any:
        """Read a file and make its references independent of the place."""
        try:
            data = _text_keys(read_data(path))
            self._rebase(data, name, _anchors(data), set())
        except RecursionError:
            raise GenerateError(f"{path} is nested too deeply") from None
        return data

    def _rebase(
        self, node: Any, name: str, anchors: dict[str, str], seen: set[int]
    ) -> None:
        """Turn the references of a file into ``folder/file.yaml#/pointer``."""
        if not isinstance(node, (dict, list)) or id(node) in seen:
            return
        seen.add(id(node))
        if isinstance(node, list):
            for item in node:
                self._rebase(item, name, anchors, seen)
            return
        if isinstance(node.get("$ref"), str):
            node["$ref"] = self._absolute(node["$ref"], name, anchors)
        rule = node.get("discriminator")
        mapping = rule.get("mapping") if isinstance(rule, dict) else None
        if isinstance(mapping, dict) and id(mapping) not in seen:
            seen.add(id(mapping))
            for value, target in mapping.items():
                # The target may also be only the name of a schema.
                if isinstance(target, str) and re.search(
                    r"[#/]|\.(json|ya?ml)$", target
                ):
                    mapping[value] = self._absolute(target, name, anchors)
        for item in node.values():
            self._rebase(item, name, anchors, seen)

    def _absolute(self, ref: str, name: str, anchors: dict[str, str]) -> str:
        """Return a reference that means the same in every file."""
        file, _, pointer = ref.partition("#")
        if file.startswith("//") or ":" in file:
            return ref
        # Decoded once here, so that each schema has only one reference.
        pointer = unquote(pointer)
        if not file:
            return f"{name}#{anchors.get(pointer, pointer)}"
        file = _normal(str(PurePosixPath(name).parent / unquote(file)))
        if (self._folder / file).resolve() == self._main:
            file = ""
        return f"{file}#{pointer}"

    def target(self, ref: str) -> Any:
        """Return what a reference points to, or ``None`` if it does not exist.

        Raises:
            GenerateError: It points to a place that is not allowed.
        """
        if ref not in self._targets:
            file, _, pointer = ref.partition("#")
            node = self._file(file, ref)
            if pointer and not pointer.startswith("/"):
                # Those of the same file are pointers already.
                found = _anchors(node).get(pointer)
                node, pointer = (None, "") if found is None else (node, found)
            for part in pointer.split("/")[1:]:
                key = part.replace("~1", "/").replace("~0", "~")
                if isinstance(node, dict):
                    node = node.get(key)
                elif isinstance(node, list) and key.isdecimal():
                    node = node[int(key)] if int(key) < len(node) else None
                else:
                    node = None
            self._targets[ref] = node
        return self._targets[ref]

    def _file(self, name: str, ref: str) -> Any:
        """Return the contents of a file, if it may be read."""
        if name in self._files:
            return self._files[name]
        if ":" in name or name.startswith("//"):
            raise GenerateError(
                f"the reference {ref!r} needs the network, which is never used; "
                f"bundle the definition into one file first"
            )
        if not self.external_refs:
            raise GenerateError(
                f"the reference {ref!r} points to another file; allow that with "
                f"--external-refs"
            )
        path = (self._folder / name).resolve()
        if not path.is_relative_to(self._folder):
            raise GenerateError(
                f"the reference {ref!r} points outside the folder of the definition"
            )
        self._files[name] = self._read(path, name)
        return self._files[name]

    def _whole(self, node: Any) -> Any:
        """Turn a reference with a schema next to it into ``allOf``.

        Following the reference alone would lose the rest.
        """
        if not isinstance(node, dict) or not isinstance(node.get("$ref"), str):
            return node
        if not node.keys() & {"properties", "allOf", "oneOf", "anyOf"}:
            return node
        if id(node) not in self._merged:
            rest = {key: value for key, value in node.items() if key != "$ref"}
            self._merged[id(node)] = {"allOf": [{"$ref": node["$ref"]}, rest]}
        return self._merged[id(node)]

    def follow(self, node: Any, where: str = "") -> tuple[Json, Optional[str]]:
        """Follow references up to an object.

        Returns:
            The object, empty if there is none, and the last reference.
        """
        last: Optional[str] = None
        seen: set[str] = set()
        while isinstance(node, dict) and isinstance(node.get("$ref"), str):
            ref: str = node["$ref"]
            last = ref
            if ref in seen:
                node = None
                break
            seen.add(ref)
            node = self._whole(self.target(ref))
        if not isinstance(node, dict):
            if last is not None:
                self.notes.add("reference that leads nowhere", f"{where} {last}")
            return {}, last
        return node, last


def _normal(path: str) -> str:
    """Remove ``.`` and ``..`` from a relative path, where that is possible."""
    parts: list[str] = []
    for part in path.split("/"):
        if part == ".." and parts and parts[-1] != "..":
            parts.pop()
        elif part not in ("", "."):
            parts.append(part)
    return ("/" if path.startswith("/") else "") + "/".join(parts)
