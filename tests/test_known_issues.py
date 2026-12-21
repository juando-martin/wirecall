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


@pytest.mark.parametrize(("charset", "unit"), [("utf-16-le", 2), ("utf-16", 2), ("utf-32-le", 4)])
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
    assert list(LineSplitter("utf-16-le", 4).feed("\U0001f600\n".encode("utf-16-le"))) == ["\U0001f600"]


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
        mock.on("GET", "/e", content=EVENTS, headers={"Content-Type": "text/event-stream"})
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
    operation = {"operationId": "get", "servers": [{"url": "/v2"}], "responses": ok(INT)}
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
    make(spec({"/x": {"get": {"operationId": "get", "responses": ok(ref("M"))}}}, schemas))
    assert "    p: Optional[A] = None" in make.result.files["models.py"].splitlines()


def test_a_tuple_in_a_union(make):
    pair = {"type": "array", "prefixItems": [INT, STR], "items": False, "minItems": 2}
    api = make(spec({"/x": {"get": {"operationId": "get", "responses": ok({"anyOf": [pair, STR]})}}}))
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
    operation = {"operationId": "post", "requestBody": body(ref("M"), required=True), "responses": ok(INT)}
    make(spec({"/x": {"post": operation}}, schemas))
    assert "    n: Union[None, Unset] = UNSET" in make.result.files["models.py"].splitlines()


def test_a_tuple_in_the_query(make):
    pair = {"type": "array", "prefixItems": [INT, STR], "items": False, "minItems": 2}
    parameter = {"name": "p", "in": "query", "required": True, "schema": pair}
    api = make(spec({"/x": {"get": {"operationId": "get", "parameters": [parameter], "responses": ok(INT)}}}))
    assert "p=1&p=a" in build_request(api.x.get, p=(1, "a")).url


def test_a_stream_key_limited_inside_allof(make):
    never = {"allOf": [BOOL, {"anyOf": [{"const": False}]}]}
    api = make(spec(streaming(CHUNK, body(obj([], stream=never)))))
    assert not hasattr(api.items, "create_stream")


@pytest.mark.parametrize(("url", "expected"), [("https://[bad", None), ("//other.example/v2", "https://other.example/v2")])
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
    api = make(spec({"/x": {"get": {"operationId": "get", "parameters": [parameter], "responses": ok(INT)}}}))
    assert "p=1&p=a" in build_request(api.x.get, p=["1", "a"]).url
