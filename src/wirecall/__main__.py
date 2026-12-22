# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""The command ``wirecall``."""

from __future__ import annotations

import argparse
import sys
from typing import Optional, Sequence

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
    return parser


def main(arguments: Optional[Sequence[str]] = None) -> int:
    """Run the command.

    Returns:
        0 for success, 1 if ``--check`` found old files, 2 for an error.
    """
    options = _parser().parse_args(arguments)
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
