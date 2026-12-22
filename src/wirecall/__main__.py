# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""The command ``wirecall``."""

from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Optional, Sequence

from ._version import __version__

_PLACES = 3


def _parser() -> argparse.ArgumentParser:
    """Describe the command line."""
    parser = argparse.ArgumentParser(prog="wirecall", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser(
        "generate",
        help="write a client for an OpenAPI definition",
        description="Write a client for an OpenAPI definition.",
    )
    command.add_argument("definition", help="a JSON or YAML file, OpenAPI 3")
    command.add_argument("-o", "--output", required=True, help="the folder to write to")
    command.add_argument("-c", "--config", help="a TOML file with settings")
    command.add_argument(
        "--check",
        action="store_true",
        help="write nothing, and fail if the files are out of date",
    )
    command.add_argument(
        "--external-refs",
        action="store_true",
        help="follow references to other files below the folder of the definition",
    )
    command.add_argument(
        "-v", "--verbose", action="store_true", help="list every place of each note"
    )
    command = commands.add_parser(
        "export",
        help="write the OpenAPI definition of a client class",
        description="Write the OpenAPI 3.1 definition of a client class, which is "
        "imported for it.",
    )
    command.add_argument("client", help="the class, such as shop.client:Shop")
    command.add_argument("-o", "--output", required=True, help="the JSON file to write")
    command.add_argument("--title", help="the title; by default, the name of the class")
    command.add_argument(
        "--api-version", default="0.0.0", help="the version of the API"
    )
    command.add_argument(
        "--check",
        action="store_true",
        help="write nothing, and fail if the file is out of date",
    )
    return parser


def _load(name: str) -> Any:
    """Import a class given as ``module:Class``.

    Raises:
        ValueError: There is no such class.
    """
    module, colon, attribute = name.partition(":")
    if not (module and colon and attribute):
        raise ValueError(f"{name!r} is not of the form module:Class")
    # As `python -m` does, but not the command itself.
    sys.path.insert(0, os.getcwd())
    try:
        found = importlib.import_module(module)
    except ModuleNotFoundError as error:
        raise ValueError(f"cannot import {module}: {error}") from error
    if not hasattr(found, attribute):
        raise ValueError(f"{module} has no {attribute}")
    return getattr(found, attribute)


def _export(options: argparse.Namespace) -> int:
    """Run ``wirecall export``."""
    from .openapi import export

    notes: list[str] = []
    try:
        definition = export(
            _load(options.client),
            title=options.title,
            version=options.api_version,
            notes=notes,
        )
        text = (
            json.dumps(definition, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        )
        # Before the file is opened, which empties it.
        data = text.encode("utf-8")
        for note in notes:
            print(f"note: {_printable(note)}", file=sys.stderr)
        path = Path(options.output)
        old = path.read_text("utf-8") if path.exists() else None
        if options.check:
            print(f"{path} is {'up to date' if old == text else 'out of date'}")
            return int(old != text)
        if old != text:
            path.write_bytes(data)
    except (OSError, TypeError, ValueError) as error:
        print(f"wirecall: {_printable(str(error))}", file=sys.stderr)
        return 2
    count = sum(len(item) for item in definition["paths"].values())
    done = "no changes" if old == text else "written"
    print(f"{path}: {count} operations; {done}")
    return 0


def main(arguments: Optional[Sequence[str]] = None) -> int:
    """Run the command.

    Returns:
        0 for success, 1 if ``--check`` found something out of date, 2 for an error.
    """
    options = _parser().parse_args(arguments)
    if options.command == "export":
        return _export(options)
    from .openapi import GenerateError, generate

    try:
        result = generate(
            options.definition,
            options.output,
            config=options.config,
            external_refs=options.external_refs,
            check=options.check,
        )
    except GenerateError as error:
        print(f"wirecall: {_printable(str(error))}", file=sys.stderr)
        return 2
    for what, places in result.notes.items():
        print(f"note: {what} ({len(places)})", file=sys.stderr)
        shown = places if options.verbose else places[:_PLACES]
        for place in shown:
            print(f"    {_printable(place)}", file=sys.stderr)
        if len(places) > len(shown):
            print(
                f"    and {len(places) - len(shown)} more; see --verbose",
                file=sys.stderr,
            )
    server = result.server or "none, so each client needs an address"
    print(f"server: {_printable(server)}", file=sys.stderr)
    old = [*result.changed, *result.obsolete]
    if options.check:
        if old:
            print(f"out of date in {options.output}: {', '.join(old)}")
            return 1
        print(f"{options.output} is up to date")
        return 0
    done = f"wrote {', '.join(result.changed)}" if result.changed else "no changes"
    print(
        f"{options.output}: {result.endpoints} endpoints and {result.models} models; "
        f"{done}"
    )
    if "examples.py" in result.changed:
        print(
            "examples.py has the examples of the definition as they are; check that "
            "they hold nothing that should not be shared"
        )
    return 0


def _printable(text: str) -> str:
    """Remove what could control the terminal, since the text may come from anyone."""
    return "".join(c if c.isprintable() else "?" for c in text)


if __name__ == "__main__":
    raise SystemExit(main())
