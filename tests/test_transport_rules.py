# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""The rules that every transport must follow, run on each of them.

To add a transport, add a way to set it up to ``SETUPS``.
"""

import asyncio
import contextlib
import functools
import time

import pytest

from wirecall import (
    AsyncHttpxTransport,
    AsyncResponse,
    AsyncTransport,
    HttpxTransport,
    Request,
    Response,
    Transport,
    TransportError,
)
from wirecall.testing import AsyncMockTransport, MockTransport, ScriptServer


class Waiting:
    """Gives an asynchronous transport or response a synchronous face."""

    def __init__(self, target, loop):
        self.target, self.loop = target, loop

    def __getattr__(self, name):
        value = getattr(self.target, name)
        return self._waiting(value) if callable(value) else value

    def _waiting(self, function):
        def call(*args):
            result = function(*args)
            if hasattr(result, "__anext__"):
                return self._pieces(result)
            if asyncio.iscoroutine(result):
                result = self.loop.run_until_complete(result)
            return (
                Waiting(result, self.loop)
                if isinstance(result, AsyncResponse)
                else result
            )

        return call

    def _pieces(self, pieces):
        while (piece := self.loop.run_until_complete(anext(pieces, None))) is not None:
            yield piece

    def __enter__(self):
        self.loop.run_until_complete(self.target.__aenter__())
        return self

    def __exit__(self, *exc):
        self.loop.run_until_complete(self.target.__aexit__(*exc))


@contextlib.contextmanager
def waiting(make):
    """Open an asynchronous transport on a loop of its own."""
    with contextlib.closing(asyncio.new_event_loop()) as loop:
        with Waiting(make(), loop) as transport:
            yield transport
        loop.run_until_complete(loop.shutdown_default_executor())


@contextlib.contextmanager
def real(status, headers, pieces, make=HttpxTransport):
    """Serve a chunked response; an exception among the pieces hangs up."""

    def handler(connection):
        head = [f"HTTP/1.1 {status} Any"] + [f"{k}: {v}" for k, v in headers]
        head += ["Transfer-Encoding: chunked", "Connection: close", "", ""]
        connection.sendall("\r\n".join(head).encode())
        for piece in pieces:
            if isinstance(piece, Exception):
                return
            connection.sendall(b"%x\r\n%s\r\n" % (len(piece), piece))
        connection.sendall(b"0\r\n\r\n")

    with ScriptServer(handler) as server, make() as transport:

        def sent():
            (raw,) = server.requests
            head, _, body = raw.partition(b"\r\n\r\n")
            return head.split(b"\r\n")[0].decode(), head.lower(), body

        yield transport, server.url, sent


@contextlib.contextmanager
def mocked(status, headers, pieces, make=MockTransport):
    """Set up the same response in a `MockTransport`."""
    with make() as transport:

        def anything(request):
            from wirecall.testing import MockResponse

            return MockResponse(status, content=pieces, headers=headers)

        for method in ("GET", "POST", "purge"):
            transport.on(method, "/a%20b", anything)

        def sent():
            (request,) = transport.requests
            path = request.url.removeprefix("http://mock.test")
            head = "\r\n".join(f"{k}: {v}" for k, v in request.headers.pairs())
            return (
                f"{request.method} {path} HTTP/1.1",
                head.lower().encode(),
                request.content or b"",
            )

        yield transport, "http://mock.test", sent


SETUPS = {
    "httpx2": real,
    "mock": mocked,
    "async httpx2": functools.partial(real, make=lambda: waiting(AsyncHttpxTransport)),
    "async mock": functools.partial(mocked, make=lambda: waiting(AsyncMockTransport)),
}


@pytest.fixture(params=SETUPS)
def serve(request):
    return SETUPS[request.param]


def test_is_a_transport(serve):
    with serve(200, [], []) as (transport, _, _):
        if isinstance(transport, Waiting):
            assert isinstance(transport.target, AsyncTransport)
        else:
            assert isinstance(transport, Transport)


def test_request_is_sent_as_given(serve):
    with serve(200, [], []) as (transport, url, sent):
        request = Request(
            "purge", f"{url}/a%20b?x=1&x=%26", headers={"X-Own": "v"}, content=b"data"
        )
        transport.send(request).read()
        line, head, body = sent()
    assert line == "purge /a%20b?x=1&x=%26 HTTP/1.1"
    assert b"x-own: v" in head and body == b"data"


@pytest.mark.parametrize("status", [204, 302, 401, 503])
def test_status_is_not_interpreted(serve, status):
    headers = [("Location", "/elsewhere"), ("Retry-After", "0")]
    with serve(status, headers, []) as (transport, url, sent):
        response = transport.send(Request("GET", f"{url}/a%20b"))
        assert isinstance(
            getattr(response, "target", response), (Response, AsyncResponse)
        )
        assert (
            response.status_code == status
            and response.headers["location"] == "/elsewhere"
        )
        response.close()
        sent()  # exactly one request arrived


def test_repeated_headers_are_kept(serve):
    with serve(200, [("Set-Cookie", "a=1"), ("Set-Cookie", "b=2")], []) as (
        transport,
        url,
        _,
    ):
        with transport.send(Request("GET", f"{url}/a%20b")) as response:
            assert response.headers.get_all("set-cookie") == ["a=1", "b=2"]


def test_body_arrives_whole(serve):
    with serve(200, [], [b"one", b"two" * 50_000, b"\x00"]) as (transport, url, _):
        with transport.send(Request("GET", f"{url}/a%20b")) as response:
            assert response.read() == b"one" + b"two" * 50_000 + b"\x00"


def test_broken_body_is_an_error(serve):
    with serve(200, [], [b"one", TransportError("cut off")]) as (transport, url, _):
        with transport.send(Request("GET", f"{url}/a%20b")) as response:
            pieces = response.iter_bytes()
            assert next(pieces) == b"one"
            with pytest.raises(TransportError):
                next(pieces)


def test_streamed_content_is_sent_whole(serve):
    from wirecall._content import IterableContent

    with serve(200, [], []) as (transport, url, sent):
        content = IterableContent(iter([b"ab", b"cd"]))
        transport.send(Request("POST", f"{url}/a%20b", content=content)).read()
        body = sent()[2]
    assert body in (b"abcd", b"2\r\nab\r\n2\r\ncd\r\n0\r\n\r\n")


def test_closing_early_is_quick(serve):
    with serve(200, [], [b"x" * 1000] * 10) as (transport, url, _):
        started = time.monotonic()
        transport.send(Request("GET", f"{url}/a%20b")).close()
        assert time.monotonic() - started < 2
