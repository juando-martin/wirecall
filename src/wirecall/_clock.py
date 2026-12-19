# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The clock used for retries, ``Retry-After`` and deadlines.

Everything that waits or measures time in the library goes through `get_clock`, so
that `wirecall.testing.fake_clock` can replace it.
"""

from __future__ import annotations

import time


class Clock:
    """Real time."""

    def monotonic(self) -> float:
        """Return seconds on a clock that never goes back."""
        return time.monotonic()

    def time(self) -> float:
        """Return seconds since the epoch."""
        return time.time()

    def sleep(self, seconds: float) -> None:
        """Wait for a number of seconds."""
        time.sleep(seconds)

    async def async_sleep(self, seconds: float) -> None:
        """Wait for a number of seconds without blocking the event loop."""
        # Only asynchronous clients pay for this import.
        import anyio

        await anyio.sleep(seconds)


_current: Clock = Clock()


def get_clock() -> Clock:
    """Return the clock in use."""
    return _current


def set_clock(clock: Clock) -> Clock:
    """Replace the clock in use and return the previous one."""
    global _current
    previous, _current = _current, clock
    return previous


class Deadline:
    """The moment at which a call must have finished."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self._expires = get_clock().monotonic() + seconds

    def remaining(self) -> float:
        """Return the seconds left, zero if there are none."""
        return max(0.0, self._expires - get_clock().monotonic())

    def expired(self) -> bool:
        """Tell whether no time is left."""
        return self.remaining() <= 0
