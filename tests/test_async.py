# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""What only asynchronous clients do. The shared rules are in test_sending.py."""

import asyncio
import logging
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import (
    Annotated,
    AsyncGenerator,
    AsyncIterable,
    AsyncIterator,
    Dict,
    Generator,
    List,
    Optional,
    Union,
)

import anyio
import httpx2
import pytest

from wirecall import (
    GET,
    INJECTED,
    POST,
    UNSET,
    AsyncClient,
    AsyncHttpxTransport,
    AsyncLines,
    AsyncResponse,
    AsyncService,
    AsyncStream,
    AsyncTransport,
    BaseResponse,
    BearerAuth,
    Body,
    BodyNotReplayable,
    Client,
    DeadlineExceeded,
    DecodeError,
    File,
    Headers,
    HttpxTransport,
    Lines,
    NotFound,
    PoolTimeout,
    ReadWith,
    RefreshingAuth,
    Request,
    Response,
    ResponseTooLarge,
    Retry,
    ServerError,
    Service,
    Stream,
    TransportError,
    Unauthorized,
    WirecallError,
    WithResponse,
    build_request,
    service,
)
from wirecall.testing import (
    AsyncMockTransport,
    MockResponse,
    MockTransport,
    ScriptServer,
    fake_clock,
    reply,
)

BASE = "https://api.example.com"


@dataclass
class Pet:
    id: int
    name: str


class Pets(AsyncService, path="/pet"):
    @GET("/{pet_id}", none_on=404)
    async def get(self, pet_id: int) -> Optional[Pet]: ...

    @POST()
    async def add(self, pet: Pet) -> Pet: ...

    @GET("/{pet_id}/info")
    async def info(self, pet_id: int) -> WithResponse[Dict[str, int]]: ...

    async def get_all(self, *ids: int) -> List[Optional[Pet]]:
        return await asyncio.gather(*(self.get(i) for i in ids))


class Api(AsyncClient):
    pets = service(Pets)

    @GET("/x")
    async def x(self) -> bytes: ...

    @GET("/x")
    async def raw(self) -> AsyncResponse: ...

    @GET("/x", raise_for_status=False)
    async def any_status(self) -> AsyncResponse: ...

    @GET("/x")
    async def nothing(self) -> None: ...

    @GET("/x")
    async def headers_only(self) -> Headers: ...

    @POST("/up")
    async def upload(self, data: Body[Union[bytes, Path]]) -> None: ...

    @POST("/up")
    async def attach(self, data: File[Path]) -> None: ...


REX = {"id": 1, "name": "Rex"}


@pytest.fixture
def mock():
    return AsyncMockTransport()


def go(function, *args):
    """Run an async test with asyncio."""
    return asyncio.run(function(*args))


# -- calls --------------------------------------------------------------------


@pytest.mark.parametrize("backend", ["asyncio", "trio"])
def test_calls(mock, backend):
    mock.on("GET", "/pet/1", json=REX).on("GET", "/pet/2", status=404).on(
        "POST", "/pet", json=REX
    )
    mock.on("GET", "/pet/1/info", json={"a": 1}, headers={"X-Total": "3"})

    async def main():
        async with Api(BASE, transport=mock) as api:
            assert await api.pets.get(1) == Pet(1, "Rex")
            assert await api.pets.get(2) is None
            assert await api.pets.add(Pet(1, "Rex")) == Pet(1, "Rex")
            info = await api.pets.info(1)
            assert info.data == {"a": 1} and info.headers["X-Total"] == "3"

    anyio.run(main, backend=backend)
    assert mock.requests[2].content == b'{"id":1,"name":"Rex"}'
    assert not mock.closed


def test_results(mock):
    mock.on("GET", "/x", content=[b"a", b"b"], headers={"X-A": "1"})

    async def main():
        api = Api(BASE, transport=mock)
        assert await api.x() == b"ab"
        response = await api.raw()
        assert (
            isinstance(response, AsyncResponse)
            and response.text == "ab"
            and response.parse(str) == "ab"
        )
        assert await api.nothing() is None
        assert (await api.headers_only())["X-A"] == "1"
        assert await api.request("GET", "/x", returns=str) == "ab"
        assert await api.request("GET", "/x", returns=None) is None
        sent = len(mock.requests)
        for tp, message in [
            (Response, "use AsyncResponse"),
            (Lines, "use AsyncLines"),
            (AsyncLines, "AsyncClient.stream"),
            (AsyncStream[int], "AsyncClient.stream"),
        ]:
            with pytest.raises(TypeError, match=message):
                await api.request("GET", "/x", returns=tp)
        assert len(mock.requests) == sent

    go(main)


def test_errors(mock):
    mock.on("GET", "/x", status=404, json={"message": "gone"})

    async def main():
        api = Api(BASE, transport=mock)
        for call in (api.x, api.nothing, api.headers_only, api.raw):
            with pytest.raises(NotFound) as caught:
                await call()
            assert caught.value.message == "gone" and isinstance(
                caught.value.response, BaseResponse
            )
        response = await api.any_status()
        assert response.status_code == 404 and response.json() == {"message": "gone"}
        with pytest.raises(NotFound):
            response.raise_for_status()
        assert response.parse(Dict[str, str], check=False) == {"message": "gone"}

    go(main)


def test_streamed_response(mock):
    mock.on("GET", "/x", content=[b"one\ntw", b"o\n"])

    async def main():
        api = Api(BASE, transport=mock)
        async with await api.send(build_request(api.x), stream=True) as response:
            with pytest.raises(RuntimeError, match="await response.read"):
                _ = response.content
            assert [line async for line in response.iter_lines()] == ["one", "two"]
        async with await api.send(build_request(api.x), stream=True) as response:
            assert [p async for p in response.iter_bytes(4)] == [
                b"one\n",
                b"tw",
                b"o\n",
            ]
        async with await api.send(build_request(api.x), stream=True) as response:
            assert (
                await response.read() == b"one\ntwo\n" and response.text == "one\ntwo\n"
            )

    go(main)


def test_wait():
    async def main():
        with fake_clock() as clock:
            response = AsyncResponse(202, {"Retry-After": "7"})
            await response.wait()
            assert clock.sleeps == [7]

    go(main)


def test_fake_clock_lets_other_tasks_run(mock):
    mock.on("GET", "/x", [MockResponse(503)] * 3 + [MockResponse()])
    turns = []

    async def other():
        for _ in range(3):
            turns.append(1)
            await asyncio.sleep(0)

    async def main():
        with fake_clock():
            await asyncio.gather(
                Api(BASE, transport=mock, retry=Retry(attempts=4)).x(), other()
            )

    go(main)
    assert len(turns) == 3


def test_transport_is_closed_by_its_owner(mock, monkeypatch):
    monkeypatch.setattr("wirecall._async_client.AsyncHttpxTransport", lambda: mock)

    async def main():
        async with Api(BASE) as api:
            await api.with_options(timeout=1).close()
            assert not mock.closed
        assert mock.closed

    go(main)


# -- auth ---------------------------------------------------------------------


def test_flow_can_look_at_an_error_body(mock):
    seen = []

    class Challenge:
        def flow(self, request: Request) -> Generator[Request, BaseResponse, None]:
            response = yield request
            if response.status_code == 401:
                request.headers["Nonce"] = response.json()["nonce"]
                response = yield request
            with pytest.raises(RuntimeError, match="has not been read"):
                _ = response.content
            seen.append(response.status_code)

    mock.on(
        "GET", "/x", [MockResponse(401, {"nonce": "n1"}), MockResponse(content=b"ok")]
    )

    async def main():
        assert await Api(BASE, transport=mock, auth=Challenge()).x() == b"ok"

    go(main)
    assert mock.requests[1].headers["Nonce"] == "n1" and seen == [200]


def test_error_read_for_auth_is_still_reported(mock):
    mock.on("GET", "/x", status=401, json={"message": "no"})

    async def main():
        with pytest.raises(Unauthorized) as caught:
            await Api(BASE, transport=mock, auth=BearerAuth("t")).x()
        assert caught.value.message == "no"

    go(main)


# -- declarations -------------------------------------------------------------


class Custom:
    stream, accept = True, "*/*"


def test_wrong_declarations():
    def declare(base, function, **options):
        return type("Broken", (base,), {"call": GET("/x", **options)(function)})

    async def plain(self) -> int: ...
    async def stream(self) -> Stream[int]: ...
    async def response(self) -> Response: ...
    async def streamed(self) -> AsyncResponse: ...
    async def lines(self) -> AsyncLines: ...
    async def custom(self) -> Annotated[int, ReadWith(Custom())]: ...
    def unopened(self) -> AsyncResponse: ...
    def events(self) -> AsyncStream[int]: ...
    def maybe(self) -> Optional[AsyncStream[int]]: ...
    def wrapped(self) -> WithResponse[AsyncStream[int]]: ...
    def bare(self) -> AsyncStream: ...
    def iterator(self) -> AsyncIterator[int]: ...
    def sync(self) -> int: ...
    def sync_response(self) -> AsyncResponse: ...
    def generator(
        self, *, request: Request = INJECTED
    ) -> Generator[Request, Response, int]:
        return (yield request).parse(int)

    for base, function, message, options in [
        (Service, plain, "needs AsyncService", {}),
        (AsyncService, sync, "needs `async def`", {}),
        (AsyncService, generator, "generator endpoints need Service", {}),
        (AsyncService, stream, "use AsyncStream", {}),
        (AsyncService, streamed, "stream=True needs a plain `def`", {"stream": True}),
        (AsyncService, response, "use AsyncResponse", {}),
        (AsyncService, lines, "needs a plain `def`", {}),
        (AsyncService, custom, "custom reader", {}),
        (AsyncService, unopened, "or stream=True", {}),
        (AsyncService, maybe, "catch NotFound", {"none_on": 404}),
        (AsyncService, events, "catch NotFound", {"none_on": 404}),
        (AsyncService, wrapped, "attribute `response`", {}),
        (AsyncService, bare, "item type", {}),
        (AsyncService, iterator, "use AsyncStream", {}),
        (Service, events, "use Stream", {}),
        (Service, sync_response, "use Response", {}),
    ]:
        with pytest.raises(TypeError, match=message):
            declare(base, function, **options)


def test_forms_are_not_mixed(mock):
    class SyncPets(Service):
        pass

    with pytest.raises(TypeError, match="must derive from AsyncService"):
        type("Mixed", (AsyncClient,), {"pets": service(SyncPets)})
    with pytest.raises(TypeError, match="must derive from Service"):
        type("Mixed", (Client,), {"pets": service(Pets)})
    with pytest.raises(TypeError, match="AsyncHttpxTransport, not MockTransport"):
        Api(BASE, transport=MockTransport())
    with pytest.raises(
        TypeError, match="AsyncMockTransport is for asynchronous clients"
    ):
        Client(BASE, transport=mock)
    for name in ("stream", "close", "send"):
        with pytest.raises(TypeError, match="used by the library"):

            async def endpoint(self) -> int: ...

            type("Hidden", (AsyncClient,), {name: GET("/x")(endpoint)})


# -- a real connection --------------------------------------------------------


@asynccontextmanager
async def connect(handler, **options):
    """Yield a client of a `ScriptServer`, and its connection pool."""
    with ScriptServer(handler) as server:
        async with AsyncHttpxTransport(**options) as transport:
            yield (
                Api(server.url, transport=transport),
                transport._client._transport._pool,
            )


def stall(release):
    def handler(connection):
        connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\nabc")
        release.wait(5)

    return handler


@pytest.mark.parametrize("backend", ["asyncio", "trio"])
def test_real_call(backend, caplog):
    caplog.set_level(logging.DEBUG)

    async def main():
        async with connect(reply(b"hello", headers=["Set-Cookie: S3CRET"])) as (
            api,
            pool,
        ):
            assert await api.x() == b"hello"
            assert pool.connections == []

    anyio.run(main, backend=backend)
    assert "S3CRET" not in caplog.text and "httpcore2" not in caplog.text
    assert isinstance(AsyncHttpxTransport(), AsyncTransport)


def test_connection_is_used_again():
    def twice(connection):
        for _ in range(2):
            connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
            if _ == 0:
                while b"\r\n\r\n" not in connection.recv(65536):
                    pass

    async def main():
        async with connect(twice) as (api, pool):
            await api.nothing()
            assert len(pool.connections) == 1
            assert await api.x() == b"ok"

    go(main)


@pytest.mark.parametrize("backend", ["asyncio", "trio"])
def test_cancelling_frees_the_connection(backend):
    release = threading.Event()

    async def main():
        async with connect(stall(release)) as (api, pool):
            retrying = api.with_options(retry=Retry(attempts=5))
            for call in (retrying.x, retrying.nothing):
                with anyio.move_on_after(0.2) as scope:
                    await call()
                assert scope.cancelled_caught and pool.connections == []
            release.set()

    anyio.run(main, backend=backend)


def test_deadline_while_the_body_stalls():
    release = threading.Event()

    async def main():
        async with connect(stall(release)) as (api, pool):
            with pytest.raises(DeadlineExceeded):
                await api.with_options(deadline=0.2).x()
            assert pool.connections == []
            release.set()

    go(main)


def test_more_calls_than_connections():
    one = httpx2.Limits(max_connections=1)

    async def main():
        async with connect(reply(b"ok"), limits=one) as (api, _):
            # The connect timeout is short, but it does not apply to the pool.
            api = api.with_options(timeout=(0.5, 5))
            assert await asyncio.gather(*(api.x() for _ in range(30))) == [b"ok"] * 30

    go(main)


@pytest.mark.parametrize(
    "options, deadline, error",
    [({"pool_timeout": 0.1}, UNSET, PoolTimeout), ({}, 0.1, DeadlineExceeded)],
)
def test_full_pool(options, deadline, error):
    release = threading.Event()
    one = httpx2.Limits(max_connections=1)

    async def main():
        async with connect(stall(release), limits=one, **options) as (api, _):
            async with await api.send(build_request(api.x), stream=True):
                with pytest.raises(error, match="more calls at once"):
                    await api.with_options(deadline=deadline).x()
                release.set()

    go(main)


def test_uploads_do_not_block_the_loop(tmp_path, monkeypatch):
    """A second task must keep running while files are read slowly."""
    import time

    from wirecall._content import PathContent

    original = PathContent._open

    def slow(self):
        for piece in original(self):
            before = ticks[0]
            time.sleep(0.1)
            advanced.append(ticks[0] - before)
            yield piece

    monkeypatch.setattr(PathContent, "_open", slow)
    path = tmp_path / "data.bin"
    path.write_bytes(b"x" * 200_000)
    ticks, advanced = [0], []

    async def heartbeat():
        while True:
            await asyncio.sleep(0.001)
            ticks[0] += 1

    async def main():
        with ScriptServer(reply()) as server:
            async with AsyncHttpxTransport() as transport:
                beat = asyncio.create_task(heartbeat())
                api = Api(server.url, transport=transport)
                await api.upload(path)
                await api.attach(path)
                beat.cancel()
                return server.requests

    raw, form = go(main)
    assert raw.endswith(b"x" * 200_000) and b"content-length: 200000" in raw.lower()
    assert b"x" * 200_000 in form and b"multipart/form-data" in form
    assert len(advanced) >= 2 and min(advanced) > 0


def test_server_error_is_retried():
    answers = iter([reply(status="503 Busy"), reply(b"ok")])

    def handler(connection):
        next(answers)(connection)

    async def main():
        async with connect(handler) as (api, _):
            with fake_clock():
                assert await api.with_options(retry=Retry(attempts=2)).x() == b"ok"

    go(main)


def test_anything_else_is_an_error():
    async def main():
        async with connect(reply(status="500 Oops")) as (api, _):
            with pytest.raises(ServerError):
                await api.x()

    go(main)
    with pytest.raises(TypeError, match="client= cannot"):
        AsyncHttpxTransport(client=object(), http2=True)
    with pytest.raises(TypeError, match="not MockTransport|not HttpxTransport"):
        Api(BASE, transport=HttpxTransport())


def test_synchronous_clients_do_not_load_anyio():
    """Importing anyio takes time that only asynchronous clients should spend."""
    import subprocess
    import sys

    code = (
        "import sys\n"
        "from wirecall import Client\n"
        "from wirecall.testing import MockTransport\n"
        "mock = MockTransport().on('GET', '/x', json=1)\n"
        "assert Client('http://mock.test', transport=mock).request('GET', '/x') == 1\n"
        "sys.exit('anyio' in sys.modules)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


# -- streams ------------------------------------------------------------------

BACKENDS = pytest.mark.parametrize("backend", ["asyncio", "trio"])


class Feeds(AsyncClient):
    @GET("/x")
    def lines(self) -> AsyncLines: ...

    @GET("/x")
    def pets(self) -> AsyncStream[Pet]: ...

    @GET("/x", chunk_size=2)
    def chunks(self) -> AsyncStream[bytes]: ...

    @GET("/x", chunk_size=1)
    def text(self) -> AsyncStream[str]: ...

    @GET("/x", stream=True)
    def raw(self) -> AsyncResponse: ...

    @GET("/x", stream=True, raise_for_status=False)
    def any_status(self) -> AsyncResponse: ...

    @POST("/x")
    async def up(self, data: Body[AsyncIterable[bytes]]) -> bytes: ...

    @GET("/x")
    async def get(self) -> bytes: ...

    @POST("/login", auth=None)
    async def login(self) -> str: ...


async def items(stream):
    async with stream as entered:
        assert entered is stream
        return [item async for item in stream]


@BACKENDS
def test_streams(mock, backend):
    text = '{"id":1,"name":"Ré"}\r\n\n{"id":2,"name":"Max"}'.encode()
    mock.on("GET", "/x", content=[text[:17], text[17:]], headers={"X-A": "1"})

    async def main():
        api = Feeds(BASE, transport=mock)
        assert await items(api.lines()) == [
            '{"id":1,"name":"Ré"}',
            "",
            '{"id":2,"name":"Max"}',
        ]
        assert mock.requests[-1].headers["Accept"] == "*/*"
        assert await items(api.pets()) == [Pet(1, "Ré"), Pet(2, "Max")]
        assert "ndjson" in mock.requests[-1].headers["Accept"]
        chunks = await items(api.chunks())
        assert b"".join(chunks) == text and max(map(len, chunks)) == 2
        assert "".join(await items(api.text())) == text.decode()
        async with api.lines() as lines:
            assert (
                lines.response.status_code == 200
                and lines.response.headers["X-A"] == "1"
            )
            async for line in lines:
                break
        assert lines.response._closed and [x async for x in lines] == []

    anyio.run(main, backend=backend)


def test_stream_from_a_body_in_memory():
    class Memory(AsyncMockTransport):
        async def send(self, request):
            return AsyncResponse(200, content=self.body, request=request)

    async def main():
        transport = Memory()
        for transport.body, expected in [(b"a\nb", ["a", "b"]), (b"", [])]:
            assert await items(Feeds(BASE, transport=transport).lines()) == expected

    go(main)


def test_stream_must_be_entered_once(mock):
    mock.on("GET", "/x", content=b"a\nb\n")

    async def main():
        api = Feeds(BASE, transport=mock)
        lines, raw, closed = api.lines(), api.raw(), api.lines()
        with pytest.raises(RuntimeError, match="async with"):
            await anext(lines)
        with pytest.raises(RuntimeError, match="async with"):
            _ = lines.response
        for use in (
            lambda: raw.status_code,
            lambda: raw.content,
            lambda: raw.json(),
            raw.describe,
        ):
            with pytest.raises(RuntimeError, match="async with"):
                use()
        assert "not sent" in repr(raw)
        await closed.close()
        assert mock.requests == []
        async with lines, raw:
            assert await raw.read() == b"a\nb\n" and raw.status_code == 200
        for used in (lines, raw, closed):
            with pytest.raises(RuntimeError, match="opened before"):
                await used.__aenter__()
        assert len(mock.requests) == 2

    go(main)


def test_errors_of_streams(mock):
    mock.on("GET", "/x", status=404, content=[b'{"message":', b'"gone"}'])

    async def main():
        api = Feeds(BASE, transport=mock)
        for stream in (api.lines(), api.pets(), api.raw(), api.stream("GET", "/x")):
            with pytest.raises(NotFound) as caught:
                await stream.__aenter__()
            assert caught.value.message == "gone"
        async with api.any_status() as response:
            assert response.status_code == 404 and not response._closed
            assert await response.read() == b'{"message":"gone"}'

    go(main)


def test_streams_that_break(mock):
    async def collect(stream, error):
        found = []
        with pytest.raises(error) as caught:
            async with stream:
                async for item in stream:
                    found.append(item)
        assert stream.response._closed
        with pytest.raises(StopAsyncIteration):
            await anext(stream)
        return found, str(caught.value)

    async def main():
        api = Feeds(BASE, transport=mock, max_line_length=40)
        mock.on("GET", "/x", content=[b"one\ntw", TransportError("cut off")])
        assert (await collect(api.lines(), TransportError))[0] == ["one"]
        mock.on("GET", "/x", content=b"1\n" + b"x" * 41 + b"\n2\n")
        assert (await collect(api.lines(), ResponseTooLarge))[0] == ["1"]
        mock.on("GET", "/x", content=b'{"id":1,"name":"a"}\n{"id":"b"}\n')
        found, text = await collect(api.pets(), DecodeError)
        assert found == [Pet(1, "a")] and "Feeds.pets: line 2: Pet" in text

    go(main)


def test_undeclared_stream(mock):
    mock.on("POST", "/x", content=b"1\n2\n")

    async def main():
        api = Feeds(BASE, transport=mock)
        stream = api.stream(
            "POST",
            "/x",
            returns=AsyncStream[int],
            json={"a": 1},
            query={"q": 2},
            headers={"X-A": "b"},
        )
        assert await items(stream) == [1, 2]
        sent = mock.requests[0]
        assert (sent.content, sent.url[-4:], sent.headers["X-A"]) == (
            b'{"a":1}',
            "?q=2",
            "b",
        )
        async with api.stream("POST", "/x") as response:
            assert [line async for line in response.iter_lines()] == ["1", "2"]
        for tp in (bytes, Stream[int], Pet):
            with pytest.raises(TypeError):
                api.stream("POST", "/x", returns=tp)
        with pytest.raises(TypeError, match="use Stream"):
            Client(BASE, transport=MockTransport()).request(
                "GET", "/x", returns=AsyncStream[int]
            )

    go(main)


def test_stream_deadline_and_retry(mock):
    mock.on("GET", "/x", [MockResponse(503), MockResponse(content=b"a\nb\n")])

    async def main():
        with fake_clock() as clock:
            lines = Feeds(
                BASE, transport=mock, deadline=5, retry=Retry(attempts=2)
            ).lines()
            clock.advance(60)  # before entering, time does not count
            async with lines:
                clock.advance(60)  # nor does it after the response has started
                assert [line async for line in lines] == ["a", "b"]
            assert len(clock.sleeps) == 1

            def slow(request):
                clock.advance(6)
                return MockResponse(503)

            mock.on("GET", "/x", slow)
            response = Feeds(
                BASE, transport=mock, deadline=5, retry=Retry(attempts=9)
            ).raw()
            with pytest.raises(ServerError):
                await response.__aenter__()

    go(main)
    assert len(mock.requests) == 3


# On trio, the HTTP library complains about its own generators.
@pytest.mark.filterwarnings(
    "ignore:Async generator '(httpcore2|httpx2):ResourceWarning"
)
@BACKENDS
def test_lines_arrive_at_once_and_leaving_frees_the_connection(backend):
    release = threading.Event()

    def handler(connection):
        connection.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\none\ntwo\nth"
        )
        release.wait(5)

    async def main():
        with ScriptServer(handler) as server:
            async with AsyncHttpxTransport() as transport:
                api, pool = (
                    Feeds(server.url, transport=transport),
                    transport._client._transport._pool,
                )
                async with api.lines() as lines:
                    assert await anext(lines) == "one"
                assert pool.connections == []
                async with api.raw() as response:
                    async for line in response.iter_lines():
                        break  # leaves an iterator behind, which must not complain
                assert line == "one" and pool.connections == []
                with anyio.move_on_after(0.2) as scope:
                    async with api.lines() as lines:
                        async for line in lines:
                            pass
                assert (
                    scope.cancelled_caught and line == "two" and pool.connections == []
                )
                release.set()

    anyio.run(main, backend=backend)


# -- async uploads ------------------------------------------------------------


class Pieces:
    """An async iterable that can be read again."""

    async def __aiter__(self):
        yield b"ab"
        yield b"cd"


def test_async_uploads(mock, tmp_path):
    mock.on("POST", "/x", content=b"ok")
    path = tmp_path / "x.txt"
    path.write_bytes(b"one\ntwo\n")

    async def main():
        api = Feeds(BASE, transport=mock)
        await api.up(Pieces())
        await api.up(aiter(Pieces()))
        async with await anyio.open_file(path, "rb") as file:
            await api.up(file)
            assert not build_request(api.up, file).replayable
        await api.request("POST", "/x", content=Pieces())
        assert [r.content for r in mock.requests] == [
            b"abcd",
            b"abcd",
            b"one\ntwo\n",
            b"abcd",
        ]
        async with await anyio.open_file(path, "rb") as file:
            with pytest.raises(TypeError, match="pass the path"):
                await Api(BASE, transport=mock).attach(file)

        retry = api.with_options(retry=Retry(attempts=2, unsafe=True))
        with fake_clock():
            mock.on("POST", "/x", [MockResponse(503), MockResponse(content=b"ok")])
            assert await retry.up(Pieces()) == b"ok"
            mock.on("POST", "/x", [MockResponse(503), MockResponse(content=b"ok")])
            with pytest.raises(ServerError):
                await retry.up(aiter(Pieces()))
        mock.on("POST", "/x", status=307, headers={"Location": "/y"})
        with pytest.raises(BodyNotReplayable):
            await api.up(aiter(Pieces()))

    go(main)
    with pytest.raises(TypeError, match="only an AsyncClient"):
        Client(BASE, transport=MockTransport()).request("POST", "/x", content=Pieces())
    with pytest.raises(TypeError, match="only an AsyncClient"):
        Client("http://127.0.0.1:9").request("POST", "/x", content=Pieces())
    with pytest.raises(TypeError, match="needs a marker"):

        class Unmarked(AsyncClient):
            @POST("/x")
            async def up(self, data: AsyncIterator[bytes]) -> None: ...


def test_async_upload_to_a_server():
    async def main():
        with ScriptServer(reply(b"ok")) as server:
            async with Feeds(server.url) as api:
                assert await api.up(Pieces()) == b"ok"
                return server.requests[0]

    head, _, body = go(main).partition(b"\r\n\r\n")
    assert (
        b"transfer-encoding: chunked" in head.lower()
        and body == b"2\r\nab\r\n2\r\ncd\r\n0\r\n\r\n"
    )


# -- tokens -------------------------------------------------------------------


def authorized(*tokens):
    """Answer with 401 unless the request has one of the tokens."""
    allowed = {f"Bearer {token}" for token in tokens}
    return lambda r: (
        MockResponse(content=b"ok")
        if r.headers["Authorization"] in allowed
        else MockResponse(401)
    )


def test_async_token_functions(mock):
    async def token():
        await asyncio.sleep(0)
        return "t"

    class Getter:
        async def __call__(self):
            return "t"

    async def wrong():
        return 5

    mock.on("GET", "/x", authorized("t"))

    async def main():
        for kind in (BearerAuth, RefreshingAuth):
            for source in (token, lambda: token(), Getter(), lambda: "t"):
                assert (
                    await Feeds(BASE, transport=mock, auth=kind(source)).get() == b"ok"
                )
            with pytest.raises(TypeError, match="must be a string, not int"):
                await Feeds(BASE, transport=mock, auth=kind(wrong)).get()

    go(main)
    api = Client(BASE, transport=MockTransport())
    for kind in (BearerAuth, RefreshingAuth):
        for source in (token, Getter()):
            with pytest.raises(TypeError, match="needs an AsyncClient"):
                Client(BASE, auth=kind(source))
            with pytest.raises(TypeError, match="needs an AsyncClient"):
                api.with_options(auth=kind(source))
        with pytest.raises(TypeError, match="needs an AsyncClient"):
            api.with_options(auth=kind(lambda: token())).request("GET", "/x")


@BACKENDS
@pytest.mark.parametrize("is_async", [True, False])
def test_one_task_fetches_the_token(mock, backend, is_async):
    calls, results = [], []
    mock.on("GET", "/x", authorized("t2"))

    def fetch():
        calls.append(1)
        return f"t{len(calls)}"

    async def fetch_async():
        token = fetch()
        await anyio.sleep(0.01)
        return token

    async def main():
        api = Feeds(
            BASE,
            transport=mock,
            auth=RefreshingAuth(fetch_async if is_async else fetch),
        )

        async def work():
            results.append(await api.get())

        async with anyio.create_task_group() as group:
            for _ in range(20):
                group.start_soon(work)

    anyio.run(main, backend=backend)
    assert results == [b"ok"] * 20 and len(calls) == 2


def test_token_through_the_same_client(mock):
    mock.on("POST", "/login", content=b"t").on("GET", "/x", authorized("t"))

    async def main():
        api = Feeds(BASE, transport=mock)
        api.auth = RefreshingAuth(api.login)
        assert await api.get() == b"ok"

        async def wrong():
            return (await asyncio.gather(api.get()))[0].decode()  # in a task of its own

        def wrong_thread():
            return Client(BASE, transport=MockTransport(), auth=api.auth).request(
                "GET", "/x", returns=str
            )

        for source in (wrong, wrong_thread):
            api.auth = RefreshingAuth(source)
            with pytest.raises(WirecallError, match="auth=None"):
                await api.get()

    go(main)


def test_task_that_outlives_a_fetch_is_not_recursion(mock):
    mock.on("GET", "/x", authorized("t"))
    tasks = []

    async def main():
        async def later():
            await asyncio.sleep(0.02)
            auth._kept = None
            return await api.get()

        async def fetch():
            if not tasks:
                tasks.append(asyncio.create_task(later()))
            return "t"

        auth = RefreshingAuth(fetch)
        api = Feeds(BASE, transport=mock, auth=auth)
        await api.get()
        assert await tasks[0] == b"ok"

    go(main)


@pytest.mark.parametrize("is_async", [True, False])
def test_deadline_limits_the_fetch_and_the_wait(mock, is_async):
    mock.on("GET", "/x", authorized("t"))
    release = threading.Event()

    async def slow_async():
        await asyncio.sleep(5)

    async def main():
        auth = RefreshingAuth(slow_async if is_async else lambda: release.wait(5))
        api = Feeds(BASE, transport=mock, auth=auth, deadline=0.1)
        results = await asyncio.gather(api.get(), api.get(), return_exceptions=True)
        release.set()
        assert [type(r) for r in results] == [DeadlineExceeded] * 2
        assert "fetching a token" in str(results[1])
        if is_async:
            with pytest.raises(DeadlineExceeded):
                await api.with_options(auth=BearerAuth(slow_async)).get()

    go(main)
    assert mock.requests == []


@BACKENDS
@pytest.mark.parametrize("is_async", [True, False])
@pytest.mark.parametrize("how", ["deadline", "cancel"])
def test_interrupted_fetch_keeps_its_token(mock, backend, is_async, how):
    """A login service may accept a refresh token only once."""
    mock.on("GET", "/x", authorized("t1"))
    calls, release = [], threading.Event()

    def fetch():
        calls.append(1)
        assert release.wait(5)
        return f"t{len(calls)}"

    async def fetch_async():
        calls.append(1)
        while not release.is_set():
            await anyio.sleep(0.001)
        return f"t{len(calls)}"

    async def main():
        api = Feeds(
            BASE,
            transport=mock,
            auth=RefreshingAuth(fetch_async if is_async else fetch),
        )
        if how == "deadline":
            with pytest.raises(DeadlineExceeded, match="fetching a token"):
                await api.with_options(deadline=0.05).get()
        else:
            with anyio.move_on_after(0.05) as scope:
                await api.get()
            assert scope.cancelled_caught
        results = []

        async def work():
            results.append(await api.get())

        async with anyio.create_task_group() as group:
            group.start_soon(work)  # joins the fetch that still runs
            await anyio.sleep(0.02)
            release.set()
        assert results == [b"ok"] and await api.get() == b"ok"

    anyio.run(main, backend=backend)
    assert len(calls) == 1


@BACKENDS
def test_token_that_arrives_when_nobody_waits(mock, backend):
    mock.on("GET", "/x", authorized("t"))
    calls = []

    async def slow():
        calls.append(1)
        await anyio.sleep(0.05)
        return "t"

    async def main():
        api = Feeds(BASE, transport=mock, auth=RefreshingAuth(slow))
        with pytest.raises(DeadlineExceeded):
            await api.with_options(deadline=0.01).get()
        await anyio.sleep(0.1)
        assert await api.with_options(deadline=0.01).get() == b"ok"

    anyio.run(main, backend=backend)
    assert len(calls) == 1


@BACKENDS
def test_failed_fetch_reaches_every_waiting_call(mock, backend):
    mock.on("GET", "/x", authorized("t"))
    calls, errors = [], []

    async def fetch():
        calls.append(1)
        await anyio.sleep(0.01)
        if len(calls) == 1:
            raise OSError("login is down")
        return "t"

    async def main():
        api = Feeds(BASE, transport=mock, auth=RefreshingAuth(fetch))

        async def work():
            try:
                await api.get()
            except OSError as error:
                errors.append(str(error))

        async with anyio.create_task_group() as group:
            for _ in range(3):
                group.start_soon(work)
        assert await api.get() == b"ok"

    anyio.run(main, backend=backend)
    assert errors == ["login is down"] * 3 and len(calls) == 2


def test_loop_that_ends_during_a_fetch(mock):
    """It must not hang, and the object must work in the next loop."""
    mock.on("GET", "/x", authorized("t"))
    calls, release = [], threading.Event()

    def fetch():
        calls.append(1)
        if len(calls) == 1:
            release.wait(5)
        return "t"

    api = Feeds(BASE, transport=mock, auth=RefreshingAuth(fetch))
    with pytest.raises(DeadlineExceeded):
        go(api.with_options(deadline=0.05).get)
    release.set()
    assert go(api.get) == b"ok"


def test_cancelled_fetch_is_an_error_and_not_a_loop(mock):
    mock.on("GET", "/x", authorized("t"))
    calls = []

    async def fetch():
        calls.append(1)
        if len(calls) == 1:
            raise asyncio.CancelledError  # for example, from a shared task
        return "t"

    async def main():
        api = Feeds(BASE, transport=mock, auth=RefreshingAuth(fetch))
        with pytest.raises(WirecallError, match="cancelled"):
            await asyncio.wait_for(api.get(), 2)
        assert len(calls) == 1
        assert await api.get() == b"ok"

    go(main)


def test_auth_object_works_in_several_loops(mock):
    mock.on("GET", "/x", lambda r: MockResponse(content=b"ok"))
    auth = RefreshingAuth(lambda: "t")
    for _ in range(3):
        auth._kept = None
        assert go(Feeds(BASE, transport=mock, auth=auth).get) == b"ok"


def test_own_async_flow(mock):
    log = []

    class Signed:
        def flow(self, request: Request) -> Generator[Request, BaseResponse, None]:
            raise AssertionError("async_flow() comes first")
            yield

        async def async_flow(
            self, request: Request
        ) -> AsyncGenerator[Request, BaseResponse]:
            try:
                await asyncio.sleep(0)
                response = yield request
                if response.status_code == 401:
                    await asyncio.sleep(0)
                    request.headers["Nonce"] = response.json()["nonce"]
                    yield request
            finally:
                log.append("closed")

    class Silent:
        async def async_flow(self, request):
            return
            yield

    mock.on(
        "GET", "/x", [MockResponse(401, {"nonce": "n"}), MockResponse(content=b"ok")]
    )

    async def main():
        assert await Feeds(BASE, transport=mock, auth=Signed()).get() == b"ok"
        mock.on("GET", "/x", TransportError("down"))
        with pytest.raises(TransportError):
            await Feeds(BASE, transport=mock, auth=Signed()).get()
        with pytest.raises(TypeError, match="must yield the request"):
            await Feeds(BASE, transport=mock, auth=Silent()).get()

    go(main)
    assert mock.requests[1].headers["Nonce"] == "n" and log == ["closed"] * 2


def test_slow_token_function_does_not_block_the_loop(mock):
    import time

    mock.on("GET", "/x", authorized("t"))
    ticks, advanced = [0], []

    def slow():
        before = ticks[0]
        time.sleep(0.1)
        advanced.append(ticks[0] - before)
        return "t"

    async def heartbeat():
        while True:
            await asyncio.sleep(0.001)
            ticks[0] += 1

    async def main():
        beat = asyncio.create_task(heartbeat())
        await Feeds(BASE, transport=mock, auth=RefreshingAuth(slow)).get()
        beat.cancel()

    go(main)
    assert advanced[0] > 0


def test_response_of_a_synchronous_stream():
    mock = MockTransport()
    mock.on("GET", "/x", content=b"a\n", headers={"X-A": "1"})
    with Client(BASE, transport=mock).request("GET", "/x", returns=Lines) as lines:
        assert lines.response.headers["X-A"] == "1" and list(lines) == ["a"]


# -- findings of the review ---------------------------------------------------


def test_interrupted_stream_does_not_look_finished():
    release = threading.Event()

    def handler(connection):
        connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 8\r\n\r\none\n")
        release.wait(5)

    async def main():
        with ScriptServer(handler) as server:
            async with Feeds(server.url) as api:
                async with api.lines() as lines, api.raw() as response:
                    for items in (lines, response.iter_lines(), response.iter_bytes()):
                        if items is lines:
                            assert await anext(items) == "one"
                        with pytest.raises((TimeoutError, TransportError)):
                            async with asyncio.timeout(0.1):
                                while True:
                                    await anext(items)
                        for _ in range(2):
                            with pytest.raises(RuntimeError, match="open a new one"):
                                await anext(items)
                    release.set()
                # An explicit end is not an error.
                assert [line async for line in lines] == []

    go(main)


@pytest.mark.parametrize("kind", ["events", "lines", "iter_bytes", "iter_lines"])
def test_loop_that_catches_stream_errors_ends(mock, kind):
    class Broken(AsyncClient):
        @GET("/x")
        def events(self) -> AsyncStream[int]: ...

        @GET("/x")
        def lines(self) -> AsyncLines: ...

        @GET("/x", stream=True)
        def raw(self) -> AsyncResponse: ...

    mock.on("GET", "/x", content=[b"1\n", TransportError("cut off")])

    async def main():
        api, errors = Broken(BASE, transport=mock), 0
        async with getattr(api, kind, api.raw)() as opened:
            items = getattr(opened, kind)() if kind.startswith("iter") else opened
            with pytest.raises(RuntimeError, match="open a new one"):
                while errors < 100:
                    try:
                        await anext(items)
                    except TransportError:
                        errors += 1
        assert errors == 1

    go(main)


class Tenant(BearerAuth):
    def flow(self, request):
        request.headers["X-Tenant"] = "7"
        yield from super().flow(request)


class RefreshingTenant(RefreshingAuth):
    def flow(self, request):
        request.headers["X-Tenant"] = "7"
        yield from super().flow(request)


class BothTenant(RefreshingTenant):
    async def async_flow(self, request):
        request.headers["X-Tenant"] = "8"
        yield request


class FileToken(BearerAuth):
    def __init__(self, path):
        self.path = path

    def flow(self, request):
        request.headers["Authorization"] = f"Bearer {self.path}"
        yield request


def test_subclasses_that_override_flow(mock):
    mock.on("GET", "/x", content=b"ok")

    async def main():
        await Feeds(BASE, transport=mock, auth=Tenant("k")).get()
        sent = mock.requests[-1].headers
        assert (sent["X-Tenant"], sent["Authorization"]) == ("7", "Bearer k")
        await Feeds(BASE, transport=mock, auth=BothTenant(lambda: "k")).get()
        assert mock.requests[-1].headers["X-Tenant"] == "8"
        await Feeds(BASE, transport=mock, auth=FileToken("p")).get()
        assert mock.requests[-1].headers["Authorization"] == "Bearer p"
        for auth in (RefreshingTenant(lambda: "k"), Tenant(lambda: "k")):
            with pytest.raises(TypeError, match=r"override async_flow\(\) too"):
                await Feeds(BASE, transport=mock, auth=auth).get()

    go(main)


def test_synchronous_subclass_without_the_base_init():
    mock = MockTransport()
    mock.on("GET", "/x", content=b"ok")
    api = Client(BASE, transport=mock, auth=FileToken("p"))
    api.with_options(auth=FileToken("q")).request("GET", "/x")
    assert mock.requests[-1].headers["Authorization"] == "Bearer q"


def test_auth_and_streamed_error_bodies(mock):
    """The caller streams these bodies, so only async_flow() can read them."""

    class Plain:
        def flow(self, request):
            response = yield request
            response.json()

    class Waiting(Plain):
        async def async_flow(self, request):
            response = yield request
            if response.status_code == 401:
                await response.read()
                request.headers["Nonce"] = response.json()["nonce"]
                yield request

    mock.on(
        "GET",
        "/x",
        [MockResponse(401, {"nonce": "n"})] * 2 + [MockResponse(content=[b"o", b"k"])],
    )

    async def main():
        with pytest.raises(RuntimeError, match=r"async_flow\(\)"):
            await Feeds(BASE, transport=mock, auth=Plain()).any_status().__aenter__()
        async with Feeds(BASE, transport=mock, auth=Waiting()).any_status() as response:
            assert await response.read() == b"ok"

    go(main)
    assert mock.requests[-1].headers["Nonce"] == "n"


def test_streamed_redirect_that_is_not_followed(mock):
    class Redirects(AsyncClient):
        @GET("/x", stream=True, follow_redirects=False)
        def get(self) -> AsyncResponse: ...

    async def main():
        api = Redirects(BASE, transport=mock)
        mock.on("GET", "/x", status=302, content=[b"abc", TransportError("cut off")])
        async with api.get() as response:
            pieces = response.iter_bytes()
            assert await anext(pieces) == b"abc"
            with pytest.raises(TransportError, match="cut off"):
                await anext(pieces)
        mock.on("GET", "/x", status=302, content=[b"x" * 1_000_000] * 2)
        async with api.get() as response:
            assert len(await response.read()) == 2_000_000

    go(main)


@BACKENDS
def test_cancelling_an_upload_that_blocks(backend):
    release = threading.Event()

    def body():
        yield b"a"
        release.wait(5)
        yield b"b"

    async def main():
        with ScriptServer(reply()) as server:
            async with AsyncClient(server.url) as api:
                started = anyio.current_time()
                with anyio.move_on_after(0.1) as scope:
                    await api.request("POST", "/", content=body())
                waited = anyio.current_time() - started
                release.set()
                assert scope.cancelled_caught and waited < 3

    anyio.run(main, backend=backend)


def test_custom_reader_on_a_stream_is_an_error():
    with pytest.raises(TypeError, match="custom reader"):

        class Broken(AsyncClient):
            @GET("/x")
            def events(self) -> Annotated[AsyncStream[int], ReadWith(Custom())]: ...
