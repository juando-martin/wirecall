# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Calling something until a condition holds."""

from __future__ import annotations

import inspect
import io
import logging
import math
from collections.abc import Awaitable, Callable
from typing import Any, Optional, TypeVar

from ._cache import polling
from ._clock import Clock, get_clock
from ._errors import WaitTimeout
from ._messages import AsyncResponse, BaseResponse, Response, retry_after_of
from ._readers import WithResponse
from ._streams import AsyncStream, PendingResponse, Stream

T = TypeVar("T")

logger = logging.getLogger("wirecall")

# The longest sleep. Longer numbers could overflow time.sleep().
_DAY = 86400.0
# Time that rounding can add or remove; less than this left counts as none.
_MOMENT = 1e-6


def _check_seconds(name: str, value: Any, *, zero: bool) -> None:
    """Reject a number of seconds that would never sleep or never end."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number, not {type(value).__name__}")
    low = value >= 0 if zero else value > 0
    try:
        finite = math.isfinite(value)
    except OverflowError:
        # An int too large for a float.
        finite = False
    if not (finite and low):
        above = "zero or more" if zero else "above zero"
        raise ValueError(f"{name} must be {above} and finite, not {value!r}")


def _check_arguments(
    done: Any, interval: float, deadline: Optional[float], max_interval: Optional[float]
) -> None:
    """Check everything that can be checked before the first call."""
    _check_seconds("interval", interval, zero=False)
    if interval > _DAY:
        raise ValueError(f"interval must be at most a day, not {interval!r}")
    if deadline is not None:
        _check_seconds("deadline", deadline, zero=True)
    if max_interval is not None:
        _check_seconds("max_interval", max_interval, zero=False)
        if not interval <= max_interval <= _DAY:
            raise ValueError(
                "max_interval must be at least interval and at most a day, not "
                f"{max_interval!r}"
            )
    if inspect.iscoroutinefunction(done) or inspect.iscoroutinefunction(
        getattr(done, "__call__", None)  # noqa: B004
    ):
        raise TypeError("done cannot be async: an awaitable is always true")


def _unwrapped(value: Any) -> Any:
    """Return what a `WithResponse`, or several, holds."""
    while isinstance(value, WithResponse):
        value = value.data
    return value


def _open_sync(value: Any) -> bool:
    """Tell whether a result keeps a connection that a sync caller can close."""
    value = _unwrapped(value)
    if isinstance(value, Response):
        return value._content is None
    return isinstance(value, (Stream, io.IOBase))


def _open_async(value: Any) -> bool:
    """Tell whether a result keeps a connection that must be awaited to close."""
    value = _unwrapped(value)
    if isinstance(value, PendingResponse):
        # Not sent yet; closing it cancels it.
        return True
    if isinstance(value, AsyncResponse):
        return value._content is None
    return isinstance(value, AsyncStream)


def _close_sync(value: Any) -> None:
    """Close a result that keeps a connection."""
    _unwrapped(value).close()


async def _close_async(value: Any) -> None:
    """Close a result of an async client, even while being cancelled."""
    value = _unwrapped(value)
    import asyncio

    try:
        on_asyncio = asyncio.current_task() is not None
    except RuntimeError:
        on_asyncio = False
    if on_asyncio:
        # A shielded scope of anyio does not stop task.cancel() of asyncio, and
        # asyncio.shield() reports a failed close by itself in Python 3.14.
        closing = asyncio.ensure_future(value.close())
        cancelled = False
        while not closing.done():
            try:
                await asyncio.wait({closing})
            except asyncio.CancelledError:
                cancelled = True
        if cancelled:
            if not closing.cancelled():
                # Retrieve a failure: the cancellation is what the caller sees.
                closing.exception()
            raise asyncio.CancelledError
        closing.result()
        return
    import anyio
    from anyio.lowlevel import checkpoint_if_cancelled

    with anyio.CancelScope(shield=True):
        await value.close()
    # A cancellation that came meanwhile wins over the error that follows.
    await checkpoint_if_cancelled()


_STREAM = (
    "call returned a stream, which keeps a connection open; read the body, for "
    "example with a result type that is not a stream"
)


def _refuse_awaitable(value: Any, message: str) -> None:
    """Raise for an awaitable, closing it if it is a coroutine."""
    if inspect.iscoroutine(value):
        value.close()
    raise TypeError(message)


def _done(done: Callable[[T], object], result: T) -> bool:
    """Ask whether the result is final."""
    answer = done(result)
    if inspect.isawaitable(answer):
        _refuse_awaitable(answer, "done cannot be async: an awaitable is always true")
    return bool(answer)


def _retry_after(result: Any, clock: Clock) -> Optional[float]:
    """Return the seconds of ``Retry-After`` in a result, or ``None``."""
    if isinstance(result, (BaseResponse, WithResponse)):
        if "retry-after" in result.headers:
            # The clock of the wait, like its deadline.
            return retry_after_of(result.headers, clock=clock)
    return None


class _Loop:
    """What both forms share: the clock, the deadline and the next sleep."""

    def __init__(
        self, interval: float, deadline: Optional[float], max_interval: Optional[float]
    ) -> None:
        self.clock = get_clock()
        self.deadline = deadline
        self.end = None if deadline is None else self.clock.monotonic() + deadline
        self.pause = interval
        self.max_interval = max_interval
        self.calls = 0
        # Whether the last sleep was cut to the time left: then that call was
        # the last look, even if rounding leaves a moment.
        self.last_look = False

    def next_sleep(self, result: Any) -> float:
        """Return how long to sleep before the next call.

        Raises:
            WaitTimeout: The deadline has passed, or the server asks to wait
                longer than the time left.
        """
        left = None if self.end is None else self.end - self.clock.monotonic()
        if left is not None and (left <= _MOMENT or self.last_look):
            raise WaitTimeout(
                f"the condition did not hold after {self.calls} calls in "
                f"{self.deadline:g} s",
                last=result,
                calls=self.calls,
                seconds=self.deadline,
            )
        wait = self.pause
        after = _retry_after(result, self.clock)
        if after is not None:
            if left is not None and after > left:
                raise WaitTimeout(
                    f"the server asks to wait {after:g} s, more than the "
                    f"{left:.3g} s left after {self.calls} calls",
                    last=result,
                    calls=self.calls,
                    seconds=self.deadline,
                )
            wait = max(wait, after)
        if left is not None and wait >= left - _MOMENT:
            # The last look, at the deadline.
            wait, self.last_look = left, True
        wait = min(wait, _DAY)
        if self.max_interval is not None:
            self.pause = min(self.pause * 2, self.max_interval)
        logger.debug("waiting %.3g s after %d calls", wait, self.calls)
        return wait


def wait_until(
    call: Callable[[], T],
    done: Callable[[T], object],
    *,
    interval: float,
    deadline: Optional[float],
    max_interval: Optional[float] = None,
) -> T:
    """Call something until a condition holds, and return its last result.

    The first call is made at once. After each one that is not final it sleeps
    for ``interval``, or for the time left if that is shorter, so the last call
    is made at the deadline. A call is never interrupted: its own timeout limits
    it. A ``Retry-After`` in a result makes the next call wait at least that long.

    Args:
        call: Asks once, as in ``lambda: api.jobs.get(job_id)``.
        done: Tells whether a result is final. Make it true for every final
            status, failures too, or the wait lasts until the deadline.
        interval: Seconds between the end of one call and the start of the
            next, above zero and at most a day.
        deadline: Seconds for the whole wait, or ``None`` to wait for ever.
        max_interval: If given, the interval doubles after each sleep, up to
            this.

    Returns:
        The first result for which ``done`` is true.

    Raises:
        WaitTimeout: The deadline passed, or the server asked to wait longer
            than the time left. ``error.last`` is the last result.
    """
    _check_arguments(done, interval, deadline, max_interval)
    loop = _Loop(interval, deadline, max_interval)
    while True:
        with polling():
            result = call()
        loop.calls += 1
        if inspect.isawaitable(result) or _open_async(result):
            _refuse_awaitable(
                result, "call returned something async; use async_wait_until"
            )
        if _open_sync(result):
            _close_sync(result)
            raise TypeError(_STREAM)
        if _done(done, result):
            return result
        loop.clock.sleep(loop.next_sleep(result))


async def async_wait_until(
    call: Callable[[], Awaitable[T]],
    done: Callable[[T], object],
    *,
    interval: float,
    deadline: Optional[float],
    max_interval: Optional[float] = None,
) -> T:
    """Call something async until a condition holds, and return its last result.

    It works like `wait_until`, for the calls of an `AsyncClient`. ``done``
    stays an ordinary function.

    Args:
        call: Returns an awaitable that asks once, as in
            ``lambda: api.jobs.get(job_id)``.
        done: Tells whether a result is final.
        interval: Seconds between the end of one call and the start of the
            next, above zero and at most a day.
        deadline: Seconds for the whole wait, or ``None`` to wait for ever.
        max_interval: If given, the interval doubles after each sleep, up to
            this.

    Returns:
        The first result for which ``done`` is true.

    Raises:
        WaitTimeout: The deadline passed, or the server asked to wait longer
            than the time left. ``error.last`` is the last result.
    """
    _check_arguments(done, interval, deadline, max_interval)
    loop = _Loop(interval, deadline, max_interval)
    while True:
        with polling():
            pending: Awaitable[T] = call()
        loop.calls += 1
        if not inspect.isawaitable(pending):
            if _open_async(pending):
                # A streamed endpoint of an async client: closed, and refused.
                await _close_async(pending)
                raise TypeError(_STREAM)
            if _open_sync(pending):
                _close_sync(pending)
            raise TypeError("call returned no awaitable; use wait_until")
        with polling():
            result: T = await pending
        if _open_async(result):
            await _close_async(result)
            raise TypeError(_STREAM)
        if _open_sync(result):
            _close_sync(result)
            raise TypeError(_STREAM)
        if _done(done, result):
            return result
        await loop.clock.async_sleep(loop.next_sleep(result))
