# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""When to send a request again."""

from __future__ import annotations

import random
from collections.abc import Set
from dataclasses import dataclass
from typing import Optional

from ._messages import BaseResponse

_IDEMPOTENT = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})


def is_idempotent(method: str) -> bool:
    """Tell whether a method is idempotent unless declared otherwise."""
    return method in _IDEMPOTENT


@dataclass(frozen=True)
class Retry:
    """A policy for sending a request again after a failure.

    Only idempotent requests are retried, unless the connection could not be
    opened and so nothing was sent. An idempotency key makes any request one.

    Attributes:
        attempts: How many times to send at most, the first one included.
        backoff: The longest wait before the second attempt, in seconds. It
            doubles each time, and the actual wait is a random part of it.
        max_delay: The longest wait. If the server asks for more with
            ``Retry-After``, the library gives up at once.
        statuses: The statuses to retry.
        unsafe: Whether to retry endpoints that are not idempotent too, which
            can repeat their effect.
    """

    attempts: int = 3
    backoff: float = 0.5
    max_delay: float = 30.0
    statuses: Set[int] = frozenset({429, 502, 503, 504})
    unsafe: bool = False

    def __post_init__(self) -> None:
        if self.attempts < 1:
            raise ValueError("attempts must be at least 1")
        if self.backoff < 0 or self.max_delay < 0:
            raise ValueError("backoff and max_delay cannot be negative")

    def delay(self, attempt: int, response: Optional[BaseResponse]) -> Optional[float]:
        """Return the seconds to wait after an attempt, or ``None`` to give up.

        Args:
            attempt: The number of the attempt that failed, from 1.
            response: The response, if one arrived.
        """
        if response is not None:
            asked = response.retry_after(-1.0)
            if "Retry-After" in response.headers and asked > 0:
                return asked if asked <= self.max_delay else None
        ceiling = min(self.max_delay, self.backoff * 2 ** (attempt - 1))
        return random.uniform(0, ceiling)
