# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""Reading a definition and following its references."""

from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath
from typing import Any, Optional
from urllib.parse import unquote

from ._errors import GenerateError, Notes

Json = dict[str, Any]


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
        if path.suffix.lower() == ".json" or text.lstrip().startswith("{"):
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


def _text_keys(node: Any) -> Any:
    """Make every key a string, because YAML reads the status 200 as a number."""
    if isinstance(node, dict):
        return {
            key if isinstance(key, str) else json.dumps(key): _text_keys(value)
            for key, value in node.items()
        }
    if isinstance(node, list):
        return [_text_keys(item) for item in node]
    return node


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
        self._folder = path.resolve().parent
        self._files: dict[str, Any] = {"": self._read(path, "")}
        self._targets: dict[str, Any] = {}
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
            self._rebase(data, name)
        except RecursionError:
            raise GenerateError(f"{path} is nested too deeply") from None
        return data

    def _rebase(self, node: Any, name: str) -> None:
        """Turn the references of a file into ``folder/file.yaml#/pointer``."""
        if isinstance(node, list):
            for item in node:
                self._rebase(item, name)
        elif isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and not ref.startswith("//") and ":" not in ref:
                file, _, pointer = ref.partition("#")
                if file:
                    file = _normal(str(PurePosixPath(name).parent / unquote(file)))
                else:
                    file = name
                node["$ref"] = f"{file}#{pointer}"
            for item in node.values():
                self._rebase(item, name)

    def target(self, ref: str) -> Any:
        """Return what a reference points to, or ``None`` if it does not exist.

        Raises:
            GenerateError: It points to a place that is not allowed.
        """
        if ref not in self._targets:
            file, _, pointer = ref.partition("#")
            node = self._file(file, ref)
            for part in unquote(pointer).split("/")[1:]:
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
        if ":" in name or name.startswith("//") or "://" in ref:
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
            node = self.target(ref)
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
