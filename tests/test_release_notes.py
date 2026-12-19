# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The text of the GitHub release page."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from release_notes import release_notes  # noqa: E402

CHANGES = """# Changes

## Unreleased

- Later.

## 1.2.0 (2026-12-20)

Two fixes
in this one:

- The first, which
  takes two lines.
- The second.

## 1.1.0 (2026-12-19)

## 1.0.0 (2026-12-18)

First version.
"""


def test_entry_of_one_version():
    notes = release_notes(CHANGES, "1.2.0")
    assert notes.startswith(
        "Two fixes in this one:\n\n"
        "- The first, which takes two lines.\n- The second.\n\n```shell\n"
    )
    assert "Later" not in notes
    assert "First version" not in notes
    assert "/blob/v1.2.0/CHANGES.md" in notes


def test_last_entry():
    assert release_notes(CHANGES, "1.0.0").startswith("First version.\n\n```")


@pytest.mark.parametrize("version", ["1.1.0", "1.3.0", "Unreleased", "1.2", "1x2.0"])
def test_version_without_a_dated_entry(version):
    with pytest.raises(ValueError, match="no dated entry"):
        release_notes(CHANGES, version)
