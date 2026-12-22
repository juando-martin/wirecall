# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Which method bodies count as stubs. CI runs this on every Python version."""

import os
import subprocess
import sys

import pytest

from wirecall._stubs import body_mode


def dots(self): ...
def empty(self):
    pass


def doc(self):
    """Doc."""


def doc_dots(self):
    """Doc."""
    ...


def doc_nie(self):
    """Doc."""
    raise NotImplementedError


def nie(self):
    raise NotImplementedError


def nothing(self):
    return None


def defaults(self, a=1, *, b="x"): ...


def five(self):
    return 5


def text(self):
    return "abc"


def true(self):
    return True


def other_error(self):
    raise ValueError


def message(self):
    raise NotImplementedError("later")


def calls(self):
    self.run()


def super_call(self):
    return super().get()


def branch(self):
    if self.x:
        return 1


def doc_five(self):
    """Doc."""
    return 5


def doc_text(self):
    """Doc."""
    return "Doc."


def generator(self):
    yield 1


async def async_generator(self):
    yield 1


async def async_dots(self): ...
async def async_doc(self):
    """Doc."""


async def async_doc_dots(self):
    """Doc."""
    ...


async def async_doc_nie(self):
    """Doc."""
    raise NotImplementedError


async def async_nie(self):
    raise NotImplementedError


async def async_defaults(self, a=1, *, b="x"): ...
async def async_five(self):
    return 5


async def async_calls(self):
    await self.run()


ASYNC_STUBS = [
    async_dots,
    async_doc,
    async_doc_dots,
    async_doc_nie,
    async_nie,
    async_defaults,
]
ASYNC_BODIES = [async_five, async_calls, async_generator]
STUBS = [dots, empty, doc, doc_dots, doc_nie, nie, nothing, defaults, *ASYNC_STUBS]
BODIES = [
    five,
    text,
    true,
    other_error,
    message,
    calls,
    super_call,
    branch,
    doc_five,
    doc_text,
]


@pytest.mark.parametrize("function", STUBS, ids=lambda f: f.__name__)
def test_stub(function):
    assert body_mode(function, False) == "stub"


@pytest.mark.parametrize("function", BODIES, ids=lambda f: f.__name__)
def test_other_body_is_an_error(function):
    with pytest.raises(TypeError, match="plain method"):
        body_mode(function, False)
    assert body_mode(function, True) == "stub"


def test_generator():
    assert body_mode(generator, False) == "generator"


@pytest.mark.parametrize("function", ASYNC_BODIES, ids=lambda f: f.__name__)
def test_async_body_is_an_error(function):
    with pytest.raises(TypeError, match="plain `async def` method"):
        body_mode(function, False)


@pytest.mark.parametrize("flag", ["-O", "-OO"])
def test_optimized_python(flag):
    code = (
        "import sys; sys.path.insert(0, sys.argv[1])\n"
        "import test_stubs as t\n"
        "bad = [f.__name__ for f in t.STUBS if t.body_mode(f, False) != 'stub']\n"
        "for f in t.BODIES + t.ASYNC_BODIES:\n"
        "    try: t.body_mode(f, False)\n"
        "    except TypeError: continue\n"
        "    bad.append(f.__name__)\n"
        "sys.exit(' '.join(bad) or 0)\n"
    )
    result = subprocess.run(
        [sys.executable, flag, "-c", code, os.path.dirname(__file__)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
