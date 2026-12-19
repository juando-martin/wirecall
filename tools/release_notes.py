#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""Print the text of a GitHub release, taken from ``CHANGES.md``.

Use ``python tools/release_notes.py 0.1.2``. It fails if the version has no dated
entry, so that a release cannot go out without one.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "https://github.com/juando-martin/wirecall"
DOCUMENTATION = "https://wirecall.readthedocs.io/en/stable/"


def release_notes(changes: str, version: str) -> str:
    """Return the release text of one version.

    Args:
        changes: The contents of ``CHANGES.md``.
        version: The version, without ``v``.

    Raises:
        ValueError: If the version has no dated entry, or an empty one.
    """
    heading = rf"^## {re.escape(version)} \(\d{{4}}-\d\d-\d\d\)\n(.*?)(?=^## |\Z)"
    found = re.search(heading, changes, re.MULTILINE | re.DOTALL)
    if found is None or not found[1].strip():
        raise ValueError(f"CHANGES.md has no dated entry for {version}")
    # GitHub shows each line end of a release as a line break, so join the lines
    # of a paragraph or list item.
    entry = re.sub(r"\n(?!\n|[-*] ) *(?=\S)(?<!\n\n)", " ", found[1].strip())
    return (
        f"{entry}\n\n"
        f"```shell\npip install --upgrade wirecall\n```\n\n"
        f"[Documentation]({DOCUMENTATION}) · "
        f"[All changes]({REPOSITORY}/blob/v{version}/CHANGES.md)\n"
    )


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: release_notes.py VERSION")
    try:
        text = release_notes((ROOT / "CHANGES.md").read_text("utf-8"), sys.argv[1])
    except ValueError as error:
        sys.exit(str(error))
    sys.stdout.write(text)
