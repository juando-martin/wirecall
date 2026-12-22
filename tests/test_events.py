# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Server-sent events, and fixed keys in a JSON body."""

import asyncio
import itertools
import json
import random
from dataclasses import dataclass
from typing import Annotated, Any, Dict, List, Literal, Optional, Union

import pytest

from wirecall import (
    GET,
    PATCH,
    POST,
    AsyncClient,
    AsyncStream,
    Body,
    BodyParam,
    Client,
    DecodeError,
    Event,
    Form,
    Json,
    ResponseTooLarge,
    Stream,
    TransportError,
    WithResponse,
)
from wirecall._lines import EventSplitter, RawEvent
from wirecall.testing import AsyncMockTransport, MockTransport, assert_same_api

HOME = "https://api.test"


@dataclass
class Chunk:
    text: str


def clients(item):
    class Sync(Client):
        base_url = HOME

        @GET("/events")
        def events(self) -> Stream[item]: ...

    class Async(AsyncClient):
        base_url = HOME

        @GET("/events")
        def events(self) -> AsyncStream[item]: ...

    return Sync, Async


@pytest.fixture(params=[0, 1], ids=["sync", "async"])
def form(request):
    return request.param


def connect(form, item, content, media="text/event-stream", status=200, **settings):
    transport = (AsyncMockTransport if form else MockTransport)()
    headers = {"Content-Type": media} if media else {}
    transport.on("GET", "/events", content=content, headers=headers, status=status)
    return clients(item)[form](transport=transport, **settings), transport


def read(api):
    """Return the events, and the error that ended them, in either form."""
    found = []

    async def loop():
        async with api.events() as events:
            async for event in events:
                found.append(event)

    try:
        if isinstance(api, AsyncClient):
            asyncio.run(loop())
        else:
            with api.events() as events:
                for event in events:
                    found.append(event)
    except Exception as error:
        return found, error
    return found, None


def good(api):
    found, error = read(api)
    if error is not None:
        raise error
    return found


# -- the format ---------------------------------------------------------------


def oracle(body):
    """Read events in the simplest way, all at once, by the words of the standard."""
    text = body.decode("utf-8", errors="replace").removeprefix("\ufeff")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")[:-1]
    found, data, kind, last, retry = [], "", "", None, None
    for line in lines:
        if line == "":
            if data != "":
                found.append(RawEvent(data[:-1], kind or "message", last, retry))
            data = kind = ""
            continue
        if line[0] == ":":
            continue
        name, value = line.split(":", 1) if ":" in line else (line, "")
        if value[:1] == " ":
            value = value[1:]
        if name == "data":
            data += value + "\n"
        elif name == "event":
            kind = value
        elif name == "id" and "\0" not in value:
            last = value or None
        elif name == "retry" and value and all(c in "0123456789" for c in value):
            retry = int(value)
    return found


def split(pieces):
    splitter = EventSplitter(None)
    found = [event for piece in pieces for event in splitter.feed(piece)]
    return found + list(splitter.finish())


BODIES = [
    b"data: a\n\ndata: b\r\n\r\ndata: c\r\r",
    b"data\n\ndata\ndata\n\ndata:\n\n",
    b"data:  two spaces\ndata:none\n\n: comment\n\nevent: x\n\ndata: y\n\n",
    b"id: 1\n\ndata: a\n\nid\ndata: b\n\nid: 2\\0\0\ndata: c\n\n",
    (
        b"retry: 10\nretry: x\nretry: 1.5\nretry: -1\n"
        b"data: a\n\nretry: \xc2\xb2\ndata: b\n\n"
    ),
    "\ufeffdata: é\u2028ñ\n\ndata: 😀\n\n\ufeffdata: no\n\n".encode(),
    b"event: e\nid: i\nretry: 5\nfoo: bar\n"
    b"DATA: x\ndata : x\ndata: a:b: c\n\ndata: cut",
    b"data: \xff\xfe\n\ndata: a\n\r\n\r\ndata: b\r\n\r",
    b"\xef\xbb\xbf\n\ndata: a\n\n",
    b"",
]


@pytest.mark.parametrize("body", BODIES)
def test_the_rules_of_the_standard_however_it_is_cut(body):
    expected = oracle(body)
    assert split([body]) == expected
    assert split([bytes([byte]) for byte in body]) == expected
    for one, other in itertools.combinations(range(len(body) + 1), 2):
        assert split([body[:one], body[one:other], b"", body[other:]]) == expected


def test_random_bodies():
    chance = random.Random(7)
    parts = [
        b"data",
        b"id",
        b"event",
        b"retry",
        b":",
        b" ",
        b"\n",
        b"\r",
        b"\r\n",
        b"\n\n",
        b"7",
        b"a",
        b"\0",
        b"\xc3",
        b"\xa9",
        b"\xef\xbb\xbf",
    ]
    for _ in range(20_000):
        pieces = chance.choices(parts, k=chance.randrange(1, 25))
        assert split(pieces) == oracle(b"".join(pieces)), pieces


@pytest.mark.parametrize("ending", [b"\n", b"\r", b"\r\n"])
def test_an_event_is_given_at_its_empty_line(ending):
    splitter = EventSplitter(None)
    body = b"data: a" + ending + ending
    # After a \r, it must not wait for a \n that may never come.
    complete = body.removesuffix(b"\n") if ending == b"\r\n" else body
    assert [e.data for e in splitter.feed(complete)] == ["a"]
    assert list(splitter.feed(body[len(complete) :])) == []
    assert [e.data for e in splitter.feed(b"data: b\n\n")] == ["b"]


# -- streams of events --------------------------------------------------------


def test_json_events(form):
    content = (
        b"event: new\nid: 7\nretry: 100\n"
        b'data: {"text":\ndata: "a"}\n\ndata: {"text": "b"}\n\n'
    )
    api, transport = connect(form, Event[Chunk], content)
    assert good(api) == [
        Event(Chunk("a"), "new", "7", 100),
        Event(Chunk("b"), "message", "7", 100),
    ]
    assert transport.requests[0].headers["Accept"] == "text/event-stream"


@pytest.mark.parametrize(
    ("item", "data", "value"),
    [
        (Event[str], b'"a"', '"a"'),
        (Event[str], b"[DONE]", "[DONE]"),
        (Event[str], b"", ""),
        (Event[Json[str]], b'"a"', "a"),
        (Event[Any], b"[1]", [1]),
        (Event[Optional[Chunk]], b"", None),
        (Event[Optional[Chunk]], b"null", None),
        (Event[Dict[str, int]], b'{"a": 1}', {"a": 1}),
        (Event[Union[Chunk, int]], b"3", 3),
    ],
)
def test_types_of_data(form, item, data, value):
    api, _ = connect(form, item, b"data: " + data + b"\n\n")
    assert good(api) == [Event(value)]


def test_done_ends_the_stream_and_closes_it(form):
    # What follows would raise, as a server that stays open would never answer.
    content = [b'data: {"text": "a"}\n\ndata: [DONE]\n\n', AssertionError("read on")]
    api, _ = connect(form, Event[Chunk], content)
    assert good(api) == [Event(Chunk("a"))]


def test_after_the_end_nothing_comes():
    content = [b"data: 1\n\ndata: [DONE]\n\ndata: 2\n\n"]
    api, _ = connect(0, Event[int], content)
    events = api.events()
    assert [e.data for e in events] == [1]
    assert next(events, None) is None
    api, _ = connect(1, Event[int], content)

    async def main():
        async with api.events() as events:
            assert [e.data async for e in events] == [1]
            assert await anext(events, None) is None
            assert events.response._closed

    asyncio.run(main())


@pytest.mark.parametrize(
    "media", ["application/json", "text/html; charset=utf-8", "application/x-ndjson"]
)
def test_another_media_type_is_an_error(form, media):
    api, _ = connect(form, Event[Chunk], b'{"text": "a"}', media)
    found, error = read(api)
    assert found == []
    assert isinstance(error, DecodeError)
    assert error.response._closed
    assert media.split(";")[0] in str(error)


@pytest.mark.parametrize(
    ("media", "status"),
    [("", 200), ("Text/Event-Stream; charset=latin-1", 200), ("text/plain", 204)],
)
def test_media_types_that_are_accepted(form, media, status):
    content = b"" if status == 204 else "data: é\n\n".encode()
    api, _ = connect(form, Event[str], content, media, status)
    assert [e.data for e in good(api)] == ([] if status == 204 else ["é"])


def test_wrong_data_names_the_event(form):
    api, _ = connect(
        form, Event[Chunk], b'data: {"text": "a"}\n\ndata: {"text": 1}\n\n'
    )
    found, error = read(api)
    assert len(found) == 1
    assert isinstance(error, DecodeError)
    assert "event 2: Chunk.text" in str(error)


def test_empty_data_is_no_json(form):
    api, _ = connect(form, Event[Chunk], b"data:\n\n")
    assert isinstance(read(api)[1], DecodeError)


def test_a_broken_stream_does_not_look_complete(form):
    api, _ = connect(form, Event[int], [b"data: 1\n\nda", TransportError("cut")])
    found, error = read(api)
    assert found == [Event(1)]
    assert isinstance(error, TransportError)


@pytest.mark.parametrize(
    "content",
    [
        b"data: " + b"x" * 100 + b"\n\n",
        b": " + b"x" * 100,
        [b"x" * 10] * 10,
        b"data: 123456789\n" * 10 + b"\n",
        b"data\n" * 52 + b"\n",
    ],
)
def test_limits(form, content):
    api, _ = connect(form, Event[str], content, max_line_length=50)
    found, error = read(api)
    assert found == []
    assert isinstance(error, ResponseTooLarge)


def test_the_limit_is_for_each_event(form):
    api, _ = connect(form, Event[str], b"data: 1234567890\n\n" * 20, max_line_length=16)
    assert len(good(api)) == 20


def test_unions_of_events(form):
    @dataclass
    class Text:
        type: Literal["text"]
        text: str

    @dataclass
    class End:
        type: Literal["end"]

    api, _ = connect(form, Event[Union[Text, End]], b'data: {"type":"end"}\n\n')
    assert good(api) == [Event(End("end"))]


@pytest.mark.parametrize(
    ("result", "message"),
    [
        (Event[Chunk], "item of a stream"),
        (List[Event[Chunk]], "item of a stream|List"),
        (Stream[Optional[Event[Chunk]]], "item of a stream"),
        (Stream[Union[Event[Chunk], Event[int]]], "item of a stream"),
        (Stream[Event[Event[int]]], "item of a stream"),
        (Stream[Event], "needs the type"),
        (Stream[Event[bytes]], r"use Event\[str\]"),
        (Stream[Event[object()]], "Api"),
    ],
)
def test_wrong_declarations(result, message):
    def events(self): ...

    events.__annotations__["return"] = result
    with pytest.raises(TypeError, match=message):
        type("Api", (Client,), {"events": GET("/x")(events), "base_url": HOME})


def test_with_the_response(mock):
    class Api(Client):
        base_url = HOME

        @GET("/events")
        def events(self) -> WithResponse[Stream[Event[int]]]: ...

    mock.on(
        "GET",
        "/events",
        content=b"data: 1\n\n",
        headers={"Content-Type": "text/event-stream", "X": "y"},
    )
    result = Api(transport=mock).events()
    assert result.headers["X"] == "y"
    assert [e.data for e in result.data] == [1]


def test_without_an_endpoint(form):
    api, _ = connect(form, Event[int], b"data: 1\n\n")
    if not form:
        assert [
            e.data for e in api.request("GET", "/events", returns=Stream[Event[int]])
        ] == [1]
        return

    async def main():
        async with api.stream(
            "GET", "/events", returns=AsyncStream[Event[int]]
        ) as events:
            return [e.data async for e in events]

    assert asyncio.run(main()) == [1]


def test_the_forms_are_compared():
    assert_same_api(*clients(Event[Chunk]))
    with pytest.raises(AssertionError, match="result"):
        assert_same_api(clients(Event[Chunk])[0], clients(Event[str])[1])


# -- fixed keys of the body ---------------------------------------------------


class Chat(Client):
    base_url = HOME

    @POST("/a", json={"stream": True})
    def model(self, body: Chunk) -> None: ...

    @POST("/a", json={"stream": True})
    def optional(self, body: Optional[Dict[str, Any]] = None) -> None: ...

    @POST("/a", json={"stream": True})
    def keys(self, *, a: Body[int], stream: Body[Optional[bool]] = None) -> None: ...

    @POST("/a", json={"stream": True, "chunk": Chunk("x")})
    def alone(self) -> None: ...

    @PATCH("/a", json={"stream": True})
    def merge(
        self,
        body: Annotated[
            Dict[str, Any], BodyParam(content_type="application/merge-patch+json")
        ],
    ) -> None: ...

    @POST("/a", json={"stream": True})
    def anything(self, body: Body[Any]) -> None: ...


@pytest.mark.parametrize(
    ("call", "body"),
    [
        (lambda api: api.model(Chunk("a")), {"text": "a", "stream": True}),
        (lambda api: api.optional(), {"stream": True}),
        (lambda api: api.optional({"stream": False, "n": 1}), {"stream": True, "n": 1}),
        (lambda api: api.keys(a=1), {"a": 1, "stream": True}),
        (lambda api: api.keys(a=1, stream=False), {"a": 1, "stream": True}),
        (lambda api: api.alone(), {"stream": True, "chunk": {"text": "x"}}),
        (lambda api: api.merge({"a": None}), {"a": None, "stream": True}),
    ],
)
def test_fixed_keys(mock, call, body):
    for method in ("POST", "PATCH"):
        mock.on(method, "/a", status=204)
    call(Chat(transport=mock))
    sent = mock.requests[0]
    assert json.loads(sent.content) == body
    wanted = (
        "application/merge-patch+json" if sent.method == "PATCH" else "application/json"
    )
    assert sent.headers["Content-Type"] == wanted


def test_fixed_keys_do_not_change_the_argument(mock):
    mock.on("POST", "/a", status=204)
    given = {"stream": False}
    Chat(transport=mock).optional(given)
    assert given == {"stream": False}


@pytest.mark.parametrize("value", [[1], 3, b"x"])
def test_a_body_that_is_no_object(mock, value):
    with pytest.raises(TypeError, match="option json"):
        Chat(transport=mock).anything(value)


@pytest.mark.parametrize(
    ("method", "hints", "keys", "message"),
    [
        (GET, {}, {"a": 1}, "use query"),
        (POST, {"x": Form[str]}, {"a": 1}, "raw body or form of 'x'"),
        (POST, {"x": Body[bytes]}, {"a": 1}, "raw body or form of 'x'"),
        (POST, {"x": Body[str]}, {"a": 1}, "needs a body that is a JSON object"),
        (POST, {"x": Body[List[int]]}, {"a": 1}, "needs a body that is a JSON object"),
        (POST, {}, [1], "must be a dict"),
        (POST, {}, {1: 1}, "must be a dict"),
        (POST, {}, {"a": object()}, "Api|object"),
    ],
)
def test_wrong_fixed_keys(method, hints, keys, message):
    def call(self, x=None): ...

    def alone(self): ...

    function = call if hints else alone
    function.__annotations__.update(hints, **{"return": None})
    with pytest.raises(TypeError, match=message):
        type(
            "Api",
            (Client,),
            {"call": method("/x", json=keys)(function), "base_url": HOME},
        )
