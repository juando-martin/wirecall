# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Middleware: code of the author around every call of a client."""

from __future__ import annotations

from collections.abc import Generator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from ._headers import Headers
    from ._messages import BaseResponse, Request


class Middleware:
    """Code that wraps every call of a client, for sync and async clients alike.

    Override `call`, `exchange`, or both, and give instances to the client:
    ``middleware = (Timing(),)`` in the class, ``middleware=...`` to the
    constructor, or to `Client.with_options`. The first one is the outermost.

    One instance serves many calls at once, in threads or tasks, so it keeps no
    state of one call on ``self``; the generator of `call` holds that state.
    Both methods run on the event loop in an async client, so they must not
    block.
    """

    def call(
        self, request: Request, *, stream: bool
    ) -> Generator[Request, BaseResponse, None]:
        """Wrap one call of `Client.send`, with its retries, redirects and auth.

        Yield the request, after changing it in place if needed, and receive
        the response, whatever its status. When the call fails, the exception
        is raised at the ``yield``; let it go on, or raise another.

        Args:
            request: The request. Auth signs it after this, on each attempt.
            stream: Whether the call streams. Then the body has not been read,
                and must not be.
        """
        yield request

    def exchange(self, exchange: Exchange) -> None:
        """Hear about one message exchanged with the transport.

        It is called once per attempt, per redirect and per request that auth
        sends again, after the headers of the response arrived or the transport
        failed. It only listens: an exception from it fails the call, which is
        then not retried.

        Args:
            exchange: Copies of what was sent and received.
        """


@dataclass(frozen=True)
class Exchange:
    """One message exchanged with the transport, for `Middleware.exchange`.

    Attributes:
        request: A copy of the request as sent, with its credentials. Its
            ``repr()`` and ``describe()`` hide them; use those in logs.
        status_code: The status of the response, or ``None`` if none arrived.
        headers: A copy of the headers of the response, or ``None``.
        error: The failure of the transport, or ``None``.
        seconds: How long until the headers arrived, or the failure.
        attempt: The number of the attempt, from 1.
        redirects: How many redirects came before, in this attempt.
    """

    request: Request
    status_code: Optional[int]
    headers: Optional[Headers]
    error: Optional[Exception]
    seconds: float
    attempt: int
    redirects: int


class HookFailed(Exception):
    """Carries an exception of `Middleware.exchange` past the retry rules."""

    def __init__(self, error: BaseException) -> None:
        super().__init__(error)
        self.error = error


def has_call(middleware: Middleware) -> bool:
    """Tell whether a middleware overrides `Middleware.call`."""
    return type(middleware).call is not Middleware.call


def has_exchange(middleware: Middleware) -> bool:
    """Tell whether a middleware overrides `Middleware.exchange`."""
    return type(middleware).exchange is not Middleware.exchange


def check_middleware(value: Any) -> tuple[Middleware, ...]:
    """Return the middleware of a setting as a tuple.

    Raises:
        TypeError: It is not a sequence of `Middleware` objects.
    """
    if isinstance(value, Middleware) or not isinstance(value, Sequence):
        raise TypeError("middleware must be a tuple or a list of Middleware objects")
    for item in value:
        if not isinstance(item, Middleware):
            raise TypeError(
                f"middleware must hold Middleware objects, not {type(item).__name__}"
            )
    return tuple(value)


def enter(
    middleware: Sequence[Middleware], request: Request, stream: bool
) -> list[tuple[Middleware, Generator[Request, BaseResponse, None]]]:
    """Run each ``call()`` up to its ``yield``, the outermost first.

    If one fails, those already started get the exception, and it is raised.
    """
    started: list[tuple[Middleware, Generator[Request, BaseResponse, None]]] = []
    for item in middleware:
        if not has_call(item):
            continue
        name = type(item).__name__
        failure: Optional[BaseException] = None
        flow = None
        try:
            flow = item.call(request, stream=stream)
            try:
                yielded = next(flow)
            except StopIteration:
                raise TypeError(f"{name}.call() must yield the request") from None
            if yielded is not request:
                closing = _close(flow)
                if closing is not None:
                    raise closing
                raise TypeError(
                    f"{name}.call() must yield the request it got, changed in place"
                )
        except BaseException as error:
            failure = error
        if failure is not None or flow is None:
            final = leave(started, None, failure)
            assert final is not None
            raise final
        started.append((item, flow))
    return started


def leave(
    started: list[tuple[Middleware, Generator[Request, BaseResponse, None]]],
    response: Optional[BaseResponse],
    error: Optional[BaseException],
) -> Optional[BaseException]:
    """Give the response, or the error, to each started ``call()``, innermost first.

    Returns:
        The exception to raise in the end, or ``None`` if the call succeeded.
    """
    for item, flow in reversed(started):
        name = type(item).__name__
        if error is None:
            try:
                flow.send(response)  # type: ignore[arg-type]
            except StopIteration:
                continue
            except BaseException as raised:
                error = raised
            else:
                error = _close(flow) or TypeError(f"{name}.call() must yield only once")
        else:
            try:
                flow.throw(error)
            except StopIteration:
                swallowed = TypeError(
                    f"{name}.call() must not swallow the error of the call"
                )
                swallowed.__cause__ = error
                error = swallowed
            except BaseException as raised:
                error = raised
            else:
                error = _close(flow) or TypeError(
                    f"{name}.call() must not yield after an error"
                )
    return error


def _close(flow: Generator[Request, BaseResponse, None]) -> Optional[BaseException]:
    """Close a generator that broke the rules, and return what its cleanup raised."""
    try:
        flow.close()
    except BaseException as error:
        return error
    return None
