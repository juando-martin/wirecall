# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""Marker values that appear in signatures and models."""

from __future__ import annotations

import enum
from typing import Any, Final


class Unset(enum.Enum):
    """The type of `UNSET`.

    Add it to the type of a model field to tell "leave it alone" apart from
    "set it to null", as in ``status: Union[str, None, Unset] = UNSET``.
    """

    UNSET = "UNSET"

    def __bool__(self) -> bool:
        return False

    def __repr__(self) -> str:
        return "UNSET"


UNSET: Final = Unset.UNSET
"""A value that is not sent at all."""


class _Injected:
    """Type of `INJECTED`, with a readable representation."""

    def __repr__(self) -> str:
        return "INJECTED"


INJECTED: Any = _Injected()
"""Default of the ``request`` parameter of a generator endpoint.

The library replaces it with the `Request` of the call.
"""
