# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
# ruff: noqa: F401, F811
"""Bugs that reviews found and design/known-issues.md listed, fixed for 0.6.0."""

import asyncio
import email.utils
from dataclasses import dataclass, field
from typing import Any, List

import pytest
from test_openapi import INT, STR, body, make, obj, ok, ref, spec
from test_openapi_pages import BOOL, CHUNK, note, query, streaming

from wirecall import (
    GET,
    AsyncClient,
    AsyncStream,
    Client,
    Converter,
    Event,
    Response,
    Stream,
    build_request,
)
from wirecall._lines import LineSplitter, LineTooLong
from wirecall._wait import _Loop
from wirecall.testing import AsyncMockTransport, MockTransport, fake_clock

# -- converter ----------------------------------------------------------------


@dataclass
class Computed:
    x: int
    y: int = field(init=False, default=0)


@dataclass(frozen=True)
class FrozenComputed:
    x: int
    y: int = field(init=False, default=0)


@pytest.mark.parametrize("cls", [Computed, FrozenComputed])
def test_fields_outside_the_constructor_are_read(cls):
    converter = Converter(unknown="error")
    found = converter.structure({"x": 1, "y": 5}, cls)
    assert (found.x, found.y) == (1, 5)
    assert converter.structure({"x": 1}, cls).y == 0
    assert converter.structure(converter.unstructure(found), cls) == found


def test_deep_arrays_for_pydantic():
    pytest.importorskip("pydantic")
    from wirecall._pydantic import _to_json

    data: Any = "x" * 1_000_000
    for _ in range(300):
        data = [data]
    # Joining at every level copied the string 300 times. That was fast enough
    # not to fail a timing here, so this only checks the result.
    text = _to_json(data, [Any])
    assert text == "[" * 300 + '"' + "x" * 1_000_000 + '"' + "]" * 300


# -- lines and events ---------------------------------------------------------


@pytest.mark.parametrize(
    ("charset", "unit"), [("utf-16-le", 2), ("utf-16", 2), ("utf-32-le", 4)]
)
def test_wide_lines_count_the_bytes_that_arrived(charset, unit):
    fits = LineSplitter(charset, 2 * unit)
    assert list(fits.feed("ab\r\ncd\n".encode(charset))) == ["ab", "cd"]
    with pytest.raises(LineTooLong):
        list(LineSplitter(charset, 2 * unit).feed("abc\n".encode(charset)))
    with pytest.raises(LineTooLong):
        list(LineSplitter(charset, 2 * unit).feed("abc".encode(charset)))
    pending = LineSplitter(charset, 10 * unit)
    assert list(pending.feed("a\nb".encode(charset))) == ["a"]
    assert list(pending.finish()) == ["b"]


def test_a_character_beyond_ffff_takes_four_bytes_of_utf_16():
    with pytest.raises(LineTooLong):
        list(LineSplitter("utf-16-le", 2).feed("\U0001f600\n".encode("utf-16-le")))
    assert list(
        LineSplitter("utf-16-le", 4).feed("\U0001f600\n".encode("utf-16-le"))
    ) == ["\U0001f600"]


EVENTS = b"id: 1\ndata: a\n\nid: 42\n\n: comment\nid: 7\n"


def test_the_id_of_a_block_without_data():
    class Api(Client):
        base_url = "https://t.example"

        @GET("/e")
        def events(self) -> Stream[Event[str]]: ...

        @GET("/e")
        def lines(self) -> Stream[str]: ...

    mock = MockTransport()
    mock.on("GET", "/e", content=EVENTS, headers={"Content-Type": "text/event-stream"})
    with Api(transport=mock).events() as events:
        assert events.last_event_id is None
        assert next(events).id == "1"
        assert events.last_event_id == "1"
        assert list(events) == []
        # The block with 7 has not ended, so it does not count.
        assert events.last_event_id == "42"
    with Api(transport=mock).lines() as lines:
        list(lines)
        assert lines.last_event_id is None


def test_the_id_of_a_block_without_data_in_an_async_stream():
    class Api(AsyncClient):
        base_url = "https://t.example"

        @GET("/e")
        def events(self) -> AsyncStream[Event[str]]: ...

    async def main():
        mock = AsyncMockTransport()
        mock.on(
            "GET", "/e", content=EVENTS, headers={"Content-Type": "text/event-stream"}
        )
        stream = Api(transport=mock).events()
        assert stream.last_event_id is None
        async with stream as events:
            assert [event.id async for event in events] == ["1"]
            return events.last_event_id

    assert asyncio.run(main()) == "42"


# -- waiters ------------------------------------------------------------------


def test_a_date_in_retry_after_is_read_with_the_clock_of_the_wait():
    with fake_clock() as clock:
        loop = _Loop(1.0, None, None)
        when = email.utils.formatdate(clock.time() + 30, usegmt=True)
    # The condition left the fake clock; the wait still counts on it.
    response = Response(200, headers={"Retry-After": when})
    assert loop.next_sleep(response) == pytest.approx(30, abs=1)


# -- generator ----------------------------------------------------------------


def test_an_error_body_that_is_not_json_is_noted(make):
    xml = {"description": "", "content": {"application/xml": {"schema": STR}}}
    text = {"description": "", "content": {"text/plain": {"schema": STR}}}
    responses = {**ok(INT), "400": xml, "404": text}
    make(spec({"/x": {"get": {"operationId": "get", "responses": responses}}}))
    assert note(make.result, "error body that is not JSON") == ["GET /x 400"]


def test_a_relative_server_of_an_operation(make):
    operation = {
        "operationId": "get",
        "servers": [{"url": "/v2"}],
        "responses": ok(INT),
    }
    definition = spec({"/x": {"get": operation}})
    definition["servers"] = [{"url": "https://api.example/v1"}]
    make(definition)
    assert 'base_url="https://api.example/v2"' in make.result.files["client.py"]
    assert note(make.result, "relative server") == ["GET /x"]


def test_a_stream_key_that_cannot_ask_for_events(make):
    only_false = {"type": "boolean", "enum": [False]}
    api = make(spec(streaming(CHUNK, parameters=query(stream=only_false), answer=None)))
    assert not hasattr(api.items, "create_stream")
    assert "stream=true" not in build_request(api.items.create).url


def test_all_parts_of_allof_limit_the_stream_key(make):
    never = {"allOf": [BOOL, {"const": False}]}
    api = make(spec(streaming(CHUNK, body(obj([], stream=never)))))
    assert not hasattr(api.items, "create_stream")


def test_data_with_a_property_called_data(make):
    data = obj([], data={"const": "[DONE]"}, count=INT)
    make(spec(streaming(data, answer=None)), '[operations.createItem]\nevents = "data"')
    assert "Stream[Event[str]]" not in make.result.files["client.py"]


def test_null_as_a_member_of_a_union(make):
    schemas = {"M": obj(p={"anyOf": [ref("A"), {"const": None}]}), "A": obj(a=STR)}
    make(
        spec(
            {"/x": {"get": {"operationId": "get", "responses": ok(ref("M"))}}}, schemas
        )
    )
    assert "    p: Optional[A] = None" in make.result.files["models.py"].splitlines()


def test_a_tuple_in_a_union(make):
    pair = {"type": "array", "prefixItems": [INT, STR], "items": False, "minItems": 2}
    api = make(
        spec(
            {
                "/x": {
                    "get": {
                        "operationId": "get",
                        "responses": ok({"anyOf": [pair, STR]}),
                    }
                }
            }
        )
    )
    assert "Union[Tuple[int, str], str]" in make.result.files["client.py"]
    make.mock.on("GET", "/x", json=[1, "a"])
    assert api.x.get() == (1, "a")


# -- found by the second review of these fixes --------------------------------


def test_a_split_crlf_in_utf_16_is_one_ending():
    lines = LineSplitter("utf-16-le", 2)
    assert list(lines.feed("a\r".encode("utf-16-le"))) == []
    assert list(lines.feed(b"\n")) == []
    assert list(lines.feed(b"\x00")) == ["a"]
    plain = LineSplitter("utf-8", 1)
    assert [*plain.feed(b"a\r"), *plain.feed(b""), *plain.feed(b"\n")] == ["a"]


def test_a_null_field_that_is_sent(make):
    schemas = {"M": obj(n={"enum": [None]})}
    operation = {
        "operationId": "post",
        "requestBody": body(ref("M"), required=True),
        "responses": ok(INT),
    }
    make(spec({"/x": {"post": operation}}, schemas))
    assert (
        "    n: Union[None, Unset] = UNSET"
        in make.result.files["models.py"].splitlines()
    )


def test_a_tuple_in_the_query(make):
    pair = {"type": "array", "prefixItems": [INT, STR], "items": False, "minItems": 2}
    parameter = {"name": "p", "in": "query", "required": True, "schema": pair}
    api = make(
        spec(
            {
                "/x": {
                    "get": {
                        "operationId": "get",
                        "parameters": [parameter],
                        "responses": ok(INT),
                    }
                }
            }
        )
    )
    assert "p=1&p=a" in build_request(api.x.get, p=(1, "a")).url


def test_a_stream_key_limited_inside_allof(make):
    never = {"allOf": [BOOL, {"anyOf": [{"const": False}]}]}
    api = make(spec(streaming(CHUNK, body(obj([], stream=never)))))
    assert not hasattr(api.items, "create_stream")


@pytest.mark.parametrize(
    ("url", "expected"),
    [("https://[bad", None), ("//other.example/v2", "https://other.example/v2")],
)
def test_servers_of_an_operation_that_are_odd(make, url, expected):
    operation = {"operationId": "get", "servers": [{"url": url}], "responses": ok(INT)}
    definition = spec({"/x": {"get": operation}})
    definition["servers"] = [{"url": "https://api.example/v1"}]
    make.run(definition)
    client = make.result.files["client.py"]
    if expected is None:
        assert note(make.result, "server without a complete address")
    else:
        assert f'base_url="{expected}"' in client


def test_an_open_list_in_the_query(make):
    open_pair = {"type": "array", "prefixItems": [INT, STR]}
    parameter = {"name": "p", "in": "query", "required": True, "schema": open_pair}
    api = make(
        spec(
            {
                "/x": {
                    "get": {
                        "operationId": "get",
                        "parameters": [parameter],
                        "responses": ok(INT),
                    }
                }
            }
        )
    )
    assert "p=1&p=a" in build_request(api.x.get, p=["1", "a"]).url


# -- open risks, fixed for 0.6.1 ------------------------------------------------


def test_token_functions_do_not_take_the_threads_of_the_loop():
    import anyio
    import anyio.from_thread
    import anyio.to_thread

    from wirecall import RefreshingAuth

    class Api(AsyncClient):
        base_url = "https://t.example"

        @GET("/x")
        async def get(self) -> bytes: ...

    async def save_elsewhere():
        # Work of the loop that itself needs a thread of anyio.
        return await anyio.to_thread.run_sync(lambda: "tok")

    def fetch():
        return anyio.from_thread.run(save_elsewhere)

    async def main():
        anyio.to_thread.current_default_thread_limiter().total_tokens = 1
        mock = AsyncMockTransport()
        mock.on("GET", "/x", content=b"ok")
        api = Api(transport=mock, auth=RefreshingAuth(fetch))
        with anyio.fail_after(5):
            return await api.get(), mock.requests[0].headers["Authorization"]

    assert anyio.run(main) == (b"ok", "Bearer tok")


def test_a_cancelled_task_still_releases_its_response():
    import anyio

    from wirecall import AsyncResponse

    released = []

    async def body():
        yield b"a"
        await anyio.sleep(10)
        yield b"b"

    async def close():
        await anyio.sleep(0.01)  # a transport of one's own that awaits
        released.append(True)

    async def main():
        response = AsyncResponse(200, content=body(), close=close)
        with anyio.move_on_after(0.05):
            await response.read()
        # The release goes on in a task of its own.
        await anyio.sleep(0.05)
        return released

    assert anyio.run(main) == [True]


def test_a_plain_asyncio_cancel_does_not_stop_a_release():
    from wirecall import AsyncResponse

    released = []

    async def close():
        await asyncio.sleep(0.05)
        released.append(True)

    async def main():
        response = AsyncResponse(200, content=b"x", close=close)
        task = asyncio.create_task(response.close())
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.1)
        return released

    assert asyncio.run(main()) == [True]


def test_a_cancelled_scope_waits_for_the_release():
    import anyio

    from wirecall import AsyncResponse

    released = []

    async def close():
        await anyio.sleep(0.1)
        released.append(True)

    async def main():
        response = AsyncResponse(200, content=b"x", close=close)
        with anyio.CancelScope() as scope:
            scope.cancel()
            await response.close()
        # The release has ended before the caller goes on, and a second close
        # finds it done.
        assert released == [True]
        await response.close()
        return released

    assert anyio.run(main) == [True]


def test_a_second_close_waits_for_the_first():
    import anyio

    from wirecall import AsyncResponse

    released = []

    async def close():
        await anyio.sleep(0.1)
        released.append(True)

    async def main():
        response = AsyncResponse(200, content=b"x", close=close)
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(response.close)
            await anyio.sleep(0.01)
            await response.close()
            assert released == [True]

    anyio.run(main)


def test_a_release_that_hangs_goes_on_alone(monkeypatch, caplog):
    import anyio

    from wirecall import AsyncResponse, _messages

    monkeypatch.setattr(_messages, "RELEASE_TIMEOUT", 0.05)
    released = []

    async def close():
        await anyio.sleep(0.2)
        released.append(True)

    async def main():
        start = anyio.current_time()
        with anyio.move_on_after(0.01):
            await AsyncResponse(200, content=b"x", close=close).close()
        waited = anyio.current_time() - start
        assert released == []
        await anyio.sleep(0.3)
        return waited

    assert anyio.run(main) < 0.15
    assert released == [True]
    assert "it goes on alone" in caplog.text


def test_a_body_generator_is_closed_in_the_task_that_read_it():
    import contextvars

    import anyio

    from wirecall import AsyncResponse

    var = contextvars.ContextVar("var")
    cleaned = []

    async def body():
        token = var.set(1)
        try:
            with anyio.fail_after(10):
                yield b"a"
                yield b"b"
        finally:
            var.reset(token)
            cleaned.append(True)

    async def close():
        pass

    async def main():
        response = AsyncResponse(200, content=body(), close=close)
        async for _ in response.iter_bytes():
            break
        await response.close()

    anyio.run(main)
    assert cleaned == [True]


def test_an_error_of_a_release_reaches_the_caller():
    import anyio

    from wirecall import AsyncResponse

    async def close():
        raise OSError("broken")

    async def main():
        with pytest.raises(OSError, match="broken"):
            await AsyncResponse(200, content=b"x", close=close).close()

    anyio.run(main)


def _peak(work):
    """Return the most memory that some work took, in bytes."""
    import tracemalloc

    tracemalloc.start()
    try:
        work()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_one_huge_piece_is_not_copied_past_the_limit():
    from wirecall import ResponseTooLarge
    from wirecall._messages import Limits

    huge = b"x" * 20_000_000

    def read():
        response = Response(200, content=iter([huge]))
        response._limits = Limits(max_response_size=1000)
        with pytest.raises(ResponseTooLarge):
            response.read()

    assert _peak(read) < 2_000_000


def test_one_huge_piece_of_lines_is_split_as_it_is_read():
    endings = b"\n" * 10_000_000

    def first_line():
        assert next(iter(LineSplitter("utf-8", 1).feed(endings))) == ""

    assert _peak(first_line) < 2_000_000
    with pytest.raises(LineTooLong):
        list(LineSplitter("utf-8", 10).feed(b"x" * 20_000_000))


def test_token_functions_of_many_auths_run_at_once():
    import threading

    import anyio

    from wirecall import RefreshingAuth

    class Api(AsyncClient):
        base_url = "https://t.example"

        @GET("/x")
        async def get(self) -> bytes: ...

    together = threading.Barrier(10, timeout=5)

    def fetch():
        # Each waits for the others, so all ten must run at the same time.
        together.wait()
        return "tok"

    async def main():
        mock = AsyncMockTransport()
        mock.on("GET", "/x", content=b"ok")
        apis = [Api(transport=mock, auth=RefreshingAuth(fetch)) for _ in range(10)]
        async with anyio.create_task_group() as tasks:
            for api in apis:
                tasks.start_soon(api.get)
        return len(mock.requests)

    assert anyio.run(main) == 10


def test_a_plain_asyncio_cancel_logs_that_the_release_goes_on_alone(caplog):
    from wirecall import AsyncResponse

    async def close():
        await asyncio.sleep(0.05)
        raise OSError("broken")

    async def main():
        response = AsyncResponse(200, content=b"x", close=close)
        task = asyncio.create_task(response.close())
        await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.sleep(0.001)
        task.cancel()  # a second cancel ends the shielded wait too
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.1)

    asyncio.run(main())
    assert "it goes on alone" in caplog.text
    assert "OSError('broken')" in caplog.text


def test_a_second_close_waits_while_the_body_is_closed():
    import anyio

    from wirecall import AsyncResponse

    events = []

    async def body():
        try:
            yield b"a"
            yield b"b"
        finally:
            await anyio.sleep(0.05)
            events.append("body")

    async def close():
        await anyio.sleep(0.05)
        events.append("close")

    async def main():
        response = AsyncResponse(200, content=body(), close=close)
        await response._next_raw()
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(response.close)
            await anyio.sleep(0.01)
            await response.close()
            events.append("second")

    anyio.run(main)
    assert events == ["body", "close", "second"]


def test_an_error_of_a_release_is_raised_once():
    import anyio

    from wirecall import AsyncResponse

    async def close():
        raise OSError("broken")

    async def main():
        response = AsyncResponse(200, content=b"x", close=close)
        with pytest.raises(OSError):
            await response.close()
        await response.close()
        async with response:
            pass

    anyio.run(main)


def test_a_release_given_up_is_not_waited_for_again(monkeypatch):
    import anyio

    from wirecall import AsyncResponse, _messages

    monkeypatch.setattr(_messages, "RELEASE_TIMEOUT", 0.05)

    async def close():
        await anyio.sleep(10)

    async def main():
        response = AsyncResponse(200, content=b"x", close=close)
        start = anyio.current_time()
        with anyio.move_on_after(0.01):
            try:
                await response.close()
            finally:
                await response.close()
                await response.close()
        return anyio.current_time() - start

    assert anyio.run(main) < 0.15


def test_a_release_that_is_not_cancelled_has_no_time_limit(monkeypatch):
    import anyio

    from wirecall import AsyncResponse, _messages

    monkeypatch.setattr(_messages, "RELEASE_TIMEOUT", 0.05)

    async def close():
        await anyio.sleep(0.2)
        raise OSError("broken")

    async def main():
        with pytest.raises(OSError):
            await AsyncResponse(200, content=b"x", close=close).close()

    anyio.run(main)


def test_an_error_of_a_release_does_not_replace_a_cancellation(caplog):
    import anyio

    from wirecall import AsyncResponse

    async def body():
        yield b"a"
        await anyio.sleep(10)

    async def close():
        await anyio.sleep(0.01)
        raise OSError("broken")

    async def main():
        response = AsyncResponse(200, content=body(), close=close)
        with anyio.move_on_after(0.05) as scope:
            await response.read()
        return scope.cancelled_caught

    assert anyio.run(main) is True
    assert "OSError('broken')" in caplog.text


def test_an_asyncio_timeout_of_a_read_waits_for_the_release_for_a_while(
    monkeypatch, caplog
):
    from wirecall import AsyncResponse, _messages

    monkeypatch.setattr(_messages, "RELEASE_TIMEOUT", 0.05)

    async def body():
        yield b"a"
        await asyncio.sleep(10)

    async def close():
        await asyncio.sleep(10)

    async def main():
        response = AsyncResponse(200, content=body(), close=close)
        start = asyncio.get_running_loop().time()
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.01):
                await response.read()
        return asyncio.get_running_loop().time() - start

    assert asyncio.run(main()) < 1
    assert "it goes on alone" in caplog.text


@pytest.mark.parametrize("backend", ["asyncio", "trio"])
def test_closing_a_released_response_in_a_cancelled_scope_does_nothing(backend):
    import anyio

    from wirecall import AsyncResponse

    async def close():
        pass

    async def main():
        response = AsyncResponse(200, content=b"x", close=close)
        await response.close()
        seen = []
        with anyio.CancelScope() as scope:
            scope.cancel()
            try:
                async with response:
                    raise ValueError
            except ValueError:
                seen.append("ValueError")
        return seen

    assert anyio.run(main, backend=backend) == ["ValueError"]


@pytest.mark.parametrize("backend", ["asyncio", "trio"])
def test_a_close_from_inside_the_release_does_not_wait_for_itself(backend):
    import anyio

    from wirecall import AsyncResponse

    events = []
    held = []

    async def body():
        try:
            yield b"a"
            yield b"b"
        finally:
            await held[0].close()  # from the close of the body
            events.append("body")

    async def close():
        await held[0].close()  # from the close of the transport
        events.append("close")

    async def main():
        response = AsyncResponse(200, content=body(), close=close)
        held.append(response)
        await response._next_raw()
        with anyio.fail_after(2):
            await response.close()

    anyio.run(main, backend=backend)
    assert events == ["body", "close"]


def test_a_close_that_cannot_start_does_not_hang_later_closes(monkeypatch):
    import anyio

    from wirecall import AsyncResponse, _auth

    def broken(*args):
        raise RuntimeError("shutting down")

    async def close():
        pass

    async def main():
        response = AsyncResponse(200, content=b"x", close=close)
        monkeypatch.setattr(_auth, "_start_task", broken)
        with pytest.raises(RuntimeError):
            await response.close()
        with anyio.fail_after(2):
            await response.close()

    anyio.run(main)


def test_a_second_close_stops_waiting_when_the_first_gives_up(monkeypatch):
    import anyio

    from wirecall import AsyncResponse, _messages

    monkeypatch.setattr(_messages, "RELEASE_TIMEOUT", 0.05)

    async def close():
        await anyio.sleep(10)

    async def main():
        response = AsyncResponse(200, content=b"x", close=close)
        start = anyio.current_time()
        async with anyio.create_task_group() as tasks:

            async def first():
                with anyio.move_on_after(0.01):
                    await response.close()

            tasks.start_soon(first)
            await anyio.sleep(0.005)
            await response.close()
            waited = anyio.current_time() - start
            tasks.cancel_scope.cancel()
        return waited

    assert anyio.run(main) < 1


def test_a_cancelled_second_close_waits_only_a_while(monkeypatch):
    from wirecall import AsyncResponse, _messages

    monkeypatch.setattr(_messages, "RELEASE_TIMEOUT", 0.05)

    async def close():
        await asyncio.sleep(10)

    async def main():
        response = AsyncResponse(200, content=b"x", close=close)
        first = asyncio.create_task(response.close())  # waits, not cancelled
        await asyncio.sleep(0.01)

        async def second():
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                await response.close()
                raise

        task = asyncio.create_task(second())
        await asyncio.sleep(0.01)
        start = asyncio.get_running_loop().time()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        waited = asyncio.get_running_loop().time() - start
        first.cancel()
        return waited

    assert asyncio.run(main()) < 1


def test_an_error_closing_the_body_does_not_replace_a_cancellation(caplog):
    from wirecall import AsyncResponse

    class Body:
        def __aiter__(self):
            return self

        async def __anext__(self):
            await asyncio.sleep(10)

        async def aclose(self):
            raise OSError("body broken")

    async def close():
        pass

    async def main():
        response = AsyncResponse(200, content=Body(), close=close)
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.01):
                await response.read()

    asyncio.run(main())
    assert "OSError('body broken')" in caplog.text


def test_a_close_task_that_is_cancelled_is_logged(caplog):
    from wirecall import AsyncResponse

    async def close():
        raise asyncio.CancelledError

    async def main():
        await AsyncResponse(200, content=b"x", close=close).close()

    asyncio.run(main())
    assert "releasing the connection was cancelled" in caplog.text
