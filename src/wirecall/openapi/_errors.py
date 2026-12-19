# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""What can go wrong, and what cannot be expressed."""

from __future__ import annotations


class GenerateError(Exception):
    """The definition or the configuration cannot be used."""


class Notes:
    """Collects what the generated client lacks, with the places.

    Nothing is left out in silence: whatever cannot be expressed ends up here.
    """

    def __init__(self) -> None:
        self._places: dict[str, list[str]] = {}

    def add(self, what: str, where: str) -> None:
        """Remember one place, once."""
        places = self._places.setdefault(what, [])
        if where not in places:
            places.append(where)

    def all(self) -> dict[str, list[str]]:
        """Return the places of everything, the most frequent first."""
        items = sorted(self._places.items(), key=lambda item: (-len(item[1]), item[0]))
        return dict(items)
