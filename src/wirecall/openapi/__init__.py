# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Clients from OpenAPI definitions, and definitions from clients.

The commands ``wirecall generate`` and ``wirecall export`` use this module. Importing
``wirecall`` does not load it.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Union

from ._definition import Definition
from ._endpoints import Endpoints, render_client, render_examples
from ._errors import GenerateError, Notes
from ._export import export
from ._layout import MARK, docstring, render_file
from ._models import Models
from ._settings import Settings, read_settings
from ._webhooks import render_hooks

__all__ = ["GenerateError", "Generated", "export", "generate"]

_FILES = (
    "__init__.py",
    "models.py",
    "client.py",
    "async_client.py",
    "webhooks.py",
    "examples.py",
)


@dataclass
class Generated:
    """The result of `generate`.

    Attributes:
        files: The text of each file, by name.
        notes: What the client lacks, with the places in the definition.
        endpoints: The number of endpoints.
        models: The number of models.
        changed: The files that were different from those on the disk.
        obsolete: Generated files that are no longer needed.
        server: The address that the client uses, or an empty text.
    """

    files: dict[str, str]
    notes: dict[str, list[str]]
    endpoints: int
    models: int
    changed: list[str] = field(default_factory=list)
    obsolete: list[str] = field(default_factory=list)
    server: str = ""


def generate(
    definition: Union[str, Path],
    output: Union[str, Path, None] = None,
    *,
    config: Union[str, Path, None] = None,
    external_refs: bool = False,
    check: bool = False,
) -> Generated:
    """Write a client for an OpenAPI definition.

    The definition is only data: its texts never become code, the generated code does
    not run, and nothing is fetched from the network.

    Args:
        definition: A JSON or YAML file with OpenAPI 3.0, 3.1 or 3.2.
        output: The folder of the new package, which is created if necessary.
            Without it, nothing is written.
        config: A TOML file with settings.
        external_refs: Whether to follow references to files in the folder of the
            definition, or below it.
        check: Whether to leave the files alone, and only compare them.

    Returns:
        The files and what the client lacks.

    Raises:
        GenerateError: The definition or the configuration cannot be used, or a file
            in the folder was not generated.
    """
    settings = read_settings(Path(config)) if config is not None else Settings()
    source = Definition(Path(definition), external_refs)
    try:
        result = _build(source, settings)
    except RecursionError:
        raise GenerateError(f"{definition} is nested too deeply") from None
    if output is not None:
        _compare(result, Path(output))
        if not check:
            _write(result, Path(output))
    return result


def _build(source: Definition, settings: Settings) -> Generated:
    """Work the files out."""
    # The first time only finds out what is sent and what is received.
    first = Models(source, settings, Notes())
    Endpoints(source, settings, first, Notes()).build()
    first.finish()
    notes = source.notes = Notes()
    models = Models(source, settings, notes, first)
    api = Endpoints(source, settings, models, notes).build()
    models.finish()
    settings.check_used()
    title = api.title.rstrip(".")
    files = {"__init__.py": f"{MARK}\n{docstring(f'A client for {title}.', 0)}"}
    code = models.render()
    local = {}
    if code:
        files["models.py"] = render_file(f"Models of {title}.", code)
        local = {".models": models.defined()}
    for form, name in (("sync", "client.py"), ("async", "async_client.py")):
        if form in settings.forms:
            is_async = form == "async"
            body = render_client(api, models.camel, models.best, is_async)
            kind = "Asynchronous client" if is_async else "Client"
            doc = f"{kind} for {title}."
            files[name] = render_file(doc, body, local, models.library)
    if api.webhooks or api.callbacks:
        hooks = api.webhooks, api.callbacks
        body = render_hooks(title, *hooks, models.camel, models.best)
        doc = f"What {title} sends to you."
        files["webhooks.py"] = render_file(doc, body, local)
    examples = render_examples(api)
    if examples:
        doc = (
            f"Example responses of {title}, for tests: "
            f"MockTransport(examples=EXAMPLES)."
        )
        # Long texts of the definition cannot be broken.
        body = f"# ruff: noqa: E501\n{examples}"
        files["examples.py"] = render_file(doc, body, library={"MockResponse"})
    count = sum(len(service.endpoints) for service in api.services)
    return Generated(
        files, notes.all(), count, len(models.classes), server=api.base_url
    )


def _read(path: Path) -> Optional[str]:
    """Return the text of a file, or ``None`` if there is none."""
    try:
        return path.read_bytes().decode("utf-8", "replace")
    except FileNotFoundError:
        return None
    except OSError as error:
        raise GenerateError(f"cannot read {path}: {error}") from None


def _compare(result: Generated, folder: Path) -> None:
    """Find out which files are new or different.

    Raises:
        GenerateError: A file was written by somebody else.
    """
    for name in _FILES:
        there = _read(folder / name)
        ours = there is not None and there.startswith(MARK)
        if name not in result.files:
            if ours:
                result.obsolete.append(name)
        elif name == "__init__.py" and there is not None and not ours:
            # A package may have an own one, to export what it likes.
            del result.files[name]
        elif name in ("webhooks.py", "examples.py") and there is not None and not ours:
            # Probably code of the author for the same purpose; it stays.
            del result.files[name]
            what = f"own {name}, which stays; the {name[:-3]} were left out"
            result.notes.setdefault(what, []).append(str(folder / name))
        elif there is not None and not ours:
            raise GenerateError(
                f"{folder / name} was not generated by wirecall, so it stays as it "
                f"is; choose another folder"
            )
        elif there != result.files[name]:
            result.changed.append(name)


def _write(result: Generated, folder: Path) -> None:
    """Write the files that changed, and remove those without a use."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for name in result.changed:
            # Replaced in one step, so that a failure leaves no half file.
            temporary = folder / f".{name}.{secrets.token_hex(8)}.tmp"
            try:
                # Only a new file, so that a link put there leads nowhere.
                with temporary.open("x", encoding="utf-8", newline="\n") as file:
                    file.write(result.files[name])
                temporary.replace(folder / name)
            finally:
                temporary.unlink(missing_ok=True)
        for name in result.obsolete:
            (folder / name).unlink()
    except OSError as error:
        raise GenerateError(f"cannot write to {folder}: {error}") from None
