# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Waiting before a request, so that the server does not refuse it."""

from __future__ import annotations

import math
import threading
import weakref
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import KW_ONLY, dataclass
from typing import Any, Optional, Union

from ._clock import Clock, Deadline, get_clock

# One lock for every count, so that two limits cannot block each other. It is held
# only for arithmetic: nothing waits, logs or calls other code under it.
_lock = threading.Lock()

# The longest pause after a 429, also without max_wait: a wrong or absurd
# Retry-After must not stop a client for years, or make sleep() overflow.
LONGEST_PAUSE = 86400.0


@dataclass(frozen=True, eq=False)
class RateLimit:
    """How many requests may start in a period.

    A request waits until it may start, in place of being refused with 429. One
    object is one count in each client: a constant used on several endpoints
    counts them together, and equal objects count apart.

    Args:
        calls: How many requests may start in any period of ``per`` seconds.
        per: The length of the period in seconds, at least 0.001.
        max_wait: The longest that one request waits, in seconds. ``0`` fails at
            once instead of waiting, and ``None`` sets no limit. A request that
            would wait longer raises `RateLimitExceeded`. A pause after a 429 is
            never longer than this either, and never longer than a day.
        shared: Whether every client that uses this object counts together. By
            default each client, with its copies from ``with_options()``, counts
            for itself.

    Raises:
        TypeError: A value has the wrong type.
        ValueError: A value is out of range.
    """

    calls: int
    per: float = 1.0
    _: KW_ONLY
    max_wait: Optional[float] = 60.0
    shared: bool = False

    def __post_init__(self) -> None:
        if isinstance(self.calls, bool) or not isinstance(self.calls, int):
            raise TypeError("calls must be a whole number")
        for name in ("per", "max_wait"):
            value = getattr(self, name)
            if isinstance(value, bool) or not (
                isinstance(value, (int, float))
                or (name == "max_wait" and value is None)
            ):
                raise TypeError(f"{name} must be a number")
        if self.calls < 1:
            raise ValueError("calls must be at least 1")
        if not (math.isfinite(self.per) and self.per >= 0.001):
            raise ValueError("per must be finite and at least 0.001 seconds")
        if self.max_wait is not None and not (
            math.isfinite(self.max_wait) and self.max_wait >= 0
        ):
            raise ValueError("max_wait must be None, or finite and not negative")
        if not isinstance(self.shared, bool):
            raise TypeError("shared must be True or False")


RateLimits = Union[RateLimit, Sequence[RateLimit], None]
"""One `RateLimit`, several of them, or ``None`` for none."""


def as_limits(value: Any) -> tuple[RateLimit, ...]:
    """Return the limits of a setting as a tuple.

    Raises:
        TypeError: It is not a `RateLimit`, a sequence of them or ``None``.
    """
    if value is None:
        return ()
    if isinstance(value, RateLimit):
        return (value,)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        found = tuple(value)
        if all(isinstance(limit, RateLimit) for limit in found):
            return found
    raise TypeError(
        "request_rate_limit must be a RateLimit, a list of them or None, not "
        f"{type(value).__name__}"
    )


class RateCount:
    """The last requests under one limit in one client, and its pause.

    Its methods run under the lock. It keeps copies of the numbers of the limit,
    not the limit itself, which the counts of shared limits must not keep alive.
    """

    def __init__(self, limit: RateLimit) -> None:
        self.calls = limit.calls
        self.per = limit.per
        self.max_wait = limit.max_wait
        self.times: deque[float] = deque(maxlen=limit.calls)
        self.paused = (0.0, 0.0)  # since when, until when
        self.clock: Clock = get_clock()

    def _same_clock(self) -> None:
        """Forget everything that another clock wrote.

        Times of the real clock mean nothing to the one of ``fake_clock()``, nor
        the times of one fake clock to the next.
        """
        clock = get_clock()
        if clock is not self.clock:
            self.clock = clock
            self.times.clear()
            self.paused = (0.0, 0.0)

    def needs(self, now: float) -> float:
        """Return the seconds until a request may start, or 0.

        Nothing is rounded down, so that a limit is never passed.
        """
        self._same_clock()
        since, until = self.paused
        wait = until - now if since <= now else 0.0
        if len(self.times) == self.calls:
            wait = max(wait, self.times[0] + self.per - now)
        return max(wait, 0.0)

    def pause(self, now: float, seconds: float) -> bool:
        """Pause for some seconds, but not longer than ``max_wait``.

        A pause is only ever extended, and never longer than a day.

        Returns:
            Whether no pause was running before.
        """
        self._same_clock()
        longest = LONGEST_PAUSE if self.max_wait is None else self.max_wait
        until = now + min(seconds, longest, LONGEST_PAUSE)
        if until <= now:
            return False
        since, before = self.paused
        running = since <= now < before
        if not running or until > before:
            self.paused = (now, until)
        return not running


# The counts of shared limits, by the id of the limit, with a weak reference to
# it. Entries of limits that are gone are removed when one is added, under the
# lock. A WeakKeyDictionary would change itself in a callback of the garbage
# collector, which can run in any thread, also while the lock is held.
_shared: dict[int, tuple[weakref.ref[RateLimit], RateCount]] = {}


class RateCounts:
    """The counts of one client, which its copies share."""

    def __init__(self) -> None:
        self._own: dict[RateLimit, RateCount] = {}

    def of(self, limits: Iterable[RateLimit]) -> tuple[RateCount, ...]:
        """Return the counts of some limits, each once."""
        found = []
        # Read before the lock: a sequence of the author could call a client.
        unique = list(dict.fromkeys(limits))
        with _lock:
            for limit in unique:
                if not limit.shared:
                    found.append(self._own.setdefault(limit, RateCount(limit)))
                    continue
                entry = _shared.get(id(limit))
                if entry is None or entry[0]() is not limit:
                    for key in [k for k, (ref, _) in _shared.items() if ref() is None]:
                        del _shared[key]
                    entry = _shared[id(limit)] = (weakref.ref(limit), RateCount(limit))
                found.append(entry[1])
        return tuple(found)


class Turn:
    """One request that waits until all its limits have room.

    Args:
        counts: The counts of its limits; none for a request to another origin.

    Attributes:
        left: What is left of the smallest ``max_wait``, in seconds.
        waited: Whether it has slept already.
        expired: Whether `take` found the deadline passed. The sender must then
            raise without sending.
    """

    def __init__(self, counts: tuple[RateCount, ...]) -> None:
        self._counts = counts
        longest = [count.max_wait for count in counts if count.max_wait is not None]
        self.left = min(longest, default=math.inf)
        self.waited = False
        self.expired = False
        self._taken: Optional[float] = None

    def needs(self) -> float:
        """Return the seconds until every limit has room, or 0."""
        if not self._counts:
            return 0.0
        with _lock:
            now = get_clock().monotonic()
            return max(count.needs(now) for count in self._counts)

    def take(self, deadline: Optional[Deadline] = None) -> bool:
        """Take a place under every limit, or under none.

        Args:
            deadline: The deadline of the request. If it has passed, nothing
                is taken, ``expired`` is set, and the result is ``True``.

        Returns:
            ``False`` if a limit has no room after all; nothing was taken then.
        """
        if not self._counts:
            return True
        with _lock:
            if deadline is not None and deadline.expired():
                self.expired = True
                return True
            now = get_clock().monotonic()
            if any(count.needs(now) for count in self._counts):
                return False
            for count in self._counts:
                count.times.append(now)
            self._taken = now
            return True

    def give_back(self) -> None:
        """Free the place of a request that is not sent after all.

        Without it the limits allow one request less for a while. Removing it
        cannot let one through too early: when it was taken, every time before it
        under its limits was at least a period older.
        """
        taken, self._taken = self._taken, None
        if taken is None:
            return
        with _lock:
            for count in self._counts:
                if taken in count.times:
                    count.times.remove(taken)

    def pause(self, seconds: float) -> bool:
        """Pause every limit, up to its ``max_wait``.

        Returns:
            Whether one of them was not paused before.
        """
        if not self._counts:
            return False
        with _lock:
            now = get_clock().monotonic()
            return any([count.pause(now, seconds) for count in self._counts])
