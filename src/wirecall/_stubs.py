# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""Telling stubs, generators and other method bodies apart."""

from __future__ import annotations

import dis
import inspect
from collections.abc import Callable
from typing import Any, Literal

_DOCSTRING = object()
_NOP = dis.opmap["NOP"]


def _ellipsis() -> None: ...


def _docstring() -> None:
    """Stand in for a body that is only a docstring."""


def _not_implemented() -> None:
    raise NotImplementedError


def _documented_not_implemented() -> None:
    """Stand in for a body with a docstring that raises."""
    raise NotImplementedError


async def _async_ellipsis() -> None: ...


async def _async_docstring() -> None:
    """Stand in for a body that is only a docstring."""


async def _async_not_implemented() -> None:
    raise NotImplementedError


async def _async_documented_not_implemented() -> None:
    """Stand in for a body with a docstring that raises."""
    raise NotImplementedError


def _fingerprint(function: Any) -> tuple[Any, ...]:
    """Return what identifies a body: bytecode alone is not enough."""
    code = function.__code__
    constants = list(code.co_consts)
    if function.__doc__ is not None and constants[:1] == [function.__doc__]:
        constants[0] = _DOCSTRING
    # With -OO, Python 3.11 and 3.12 leave a NOP where the docstring was.
    units = [code.co_code[i : i + 2] for i in range(0, len(code.co_code), 2)]
    steps = b"".join(unit for unit in units if unit[0] != _NOP)
    return steps, code.co_names, tuple(constants)


_STUBS = {
    _fingerprint(function)
    for function in (
        _ellipsis,
        _docstring,
        _not_implemented,
        _documented_not_implemented,
        _async_ellipsis,
        _async_docstring,
        _async_not_implemented,
        _async_documented_not_implemented,
    )
}


def body_mode(function: Callable[..., Any], stub: bool) -> Literal["stub", "generator"]:
    """Return how the body of an endpoint is used.

    Args:
        function: The decorated method.
        stub: Whether the author declared it a stub.

    Raises:
        TypeError: The body does something but is not a generator.
    """
    if inspect.isasyncgenfunction(function):
        raise TypeError(
            "an async endpoint cannot contain `yield`; call endpoints from a plain "
            "`async def` method instead"
        )
    if stub:
        return "stub"
    if inspect.isgeneratorfunction(function):
        return "generator"
    if _fingerprint(function) in _STUBS:
        return "stub"
    if inspect.iscoroutinefunction(function):
        raise TypeError(
            "the body of an async endpoint must be empty (`...`); for anything else, "
            "call endpoints from a plain `async def` method"
        )
    raise TypeError(
        "the body of an endpoint must be empty (`...`) or a generator that yields "
        "the request; for anything else, call an endpoint from a plain method"
    )
