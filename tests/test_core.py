# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""The shared core, run without an event loop."""

import asyncio
import gc

import pytest

from wirecall import GET, Client, Lines, Retry
from wirecall._core import run
from wirecall.testing import MockResponse, MockTransport, fake_clock


class Api(Client):
    @GET("/number")
    def number(self) -> int: ...

    @GET("/log")
    def log(self) -> Lines: ...


def test_run_returns_the_result():
    async def core():
        return 5

    assert run(core()) == 5


def test_run_passes_exceptions_on():
    async def core():
        raise KeyError("x")

    with pytest.raises(KeyError):
        run(core())


def test_run_rejects_a_real_wait():
    cleaned = []

    async def core():
        try:
            await asyncio.sleep(0)
        finally:
            cleaned.append(True)

    with pytest.raises(RuntimeError, match="tried to wait"):
        run(core())
    assert cleaned == [True]


def test_sync_client_works_inside_an_event_loop():
    mock = MockTransport().on(
        "GET", "/number", [MockResponse(503), MockResponse(json=5)]
    )
    api = Api("http://api.test", transport=mock, retry=Retry(attempts=2))

    async def main():
        return api.number()

    with fake_clock() as clock:
        assert asyncio.run(main()) == 5
    assert len(clock.sleeps) == 1


def test_dropped_stream_closes_at_once_inside_an_event_loop():
    closed = []

    class Recording(MockTransport):
        def send(self, request):
            response = super().send(request)
            response._close = lambda: closed.append(True)
            return response

    mock = Recording().on("GET", "/log", content=[b"one\n", b"two\n"])
    api = Api("http://api.test", transport=mock)

    async def main():
        lines = api.log()
        assert next(lines) == "one"
        del lines
        gc.collect()
        return list(closed)

    assert asyncio.run(main()) == [True]
