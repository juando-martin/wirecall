# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""How responses become results, and what streams promise."""

import copy
import gc
import io
import json
import pickle
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any, Dict, List, Optional

import pytest

from wirecall import (
    DELETE,
    GET,
    HEAD,
    ByteStream,
    Client,
    DecodeError,
    Headers,
    HTTPError,
    JsonObject,
    Lines,
    NotFound,
    PartialError,
    ReadWith,
    Response,
    ResponseTooLarge,
    Stream,
    TextStream,
    TokenError,
    TransportError,
    WaitTimeout,
    WirecallError,
    WithResponse,
)
from wirecall.testing import MockResponse

JSON = {"Content-Type": "application/json; charset=utf-8"}


@dataclass
class Pet:
    id: int
    name: str = ""


class Upper:
    stream = False
    accept = "text/x-upper"

    def read(self, response, context):
        return response.text.upper() + context.request.method


class Feed(list):
    @classmethod
    def __reader__(cls, args):
        class Reader:
            stream = True
            accept = "text/x-feed"

            def read(self, response, context):
                return Stream(
                    response, (args[0](line) for line in response.iter_lines())
                )

        return Reader()

    def __class_getitem__(cls, item):
        import types

        return types.GenericAlias(cls, item)


def endpoint(tp, **options):
    class Api(Client):
        @GET("/x", **options)
        def get(self) -> tp: ...

    return Api


def get(mock, tp, options=None, client=None, **response):
    mock.on("GET", "/x", **response)
    return endpoint(tp, **(options or {}))(
        "http://api", transport=mock, **(client or {})
    ).get()


@pytest.mark.parametrize(
    "tp, response, value",
    [
        (None, dict(content=b"ignored"), None),
        (bytes, dict(content=b"\x00"), b"\x00"),
        (bytes, dict(), b""),
        (Optional[bytes], dict(), None),
        (str, dict(content="ñ".encode()), "ñ"),
        (
            str,
            dict(
                content="ñ".encode("latin-1"),
                headers={"Content-Type": "text/plain; charset=latin-1"},
            ),
            "ñ",
        ),
        (str, dict(json="quoted"), "quoted"),
        (str, dict(json={"a": 1}), '{"a": 1}'),
        (str, dict(content=b'"kept"'), '"kept"'),
        (str, dict(), ""),
        (Optional[str], dict(), None),
        (int, dict(content=b"5", headers={"Content-Type": "text/plain"}), 5),
        (bool, dict(json=True), True),
        (Decimal, dict(content=b"1.10"), Decimal("1.10")),
        (
            dict,
            dict(content=b'{"a": 1}', headers={"Content-Type": "text/html"}),
            {"a": 1},
        ),
        (Pet, dict(json={"id": 1}), Pet(1)),
        (List[Pet], dict(json=[{"id": 1}]), [Pet(1)]),
        (Dict[str, Pet], dict(json={"a": {"id": 1}}), {"a": Pet(1)}),
        (Optional[Pet], dict(), None),
        (Optional[Pet], dict(json=None, content=b"null"), None),
        (Annotated[str, ReadWith(Upper())], dict(content=b"abc"), "ABCGET"),
    ],
)
def test_result(mock, tp, response, value):
    assert get(mock, tp, **response) == value


def test_no_annotation(mock):
    class Api(Client):
        @GET("/x")
        def get(self): ...

    api = Api("http://api", transport=mock)
    for response, value in [
        (dict(json={"a": 1}), {"a": 1}),
        (dict(content=b"{}", headers={"Content-Type": "application/problem+json"}), {}),
        (dict(content=b"hi", headers={"Content-Type": "text/plain"}), "hi"),
        (dict(content=b"hi"), b"hi"),
        (dict(), None),
    ]:
        mock.on("GET", "/x", **response)
        assert api.get() == value


def test_json_object(mock):
    assert get(mock, JsonObject, json={"a": {"b": 1}}).a.b == 1


def test_errors_name_the_endpoint_and_field(mock):
    with pytest.raises(
        DecodeError, match=r"^Api\.get: Pet\.id: expected int, got str$"
    ) as caught:
        get(mock, Pet, json={"id": "x"})
    assert caught.value.response.status_code == 200
    with pytest.raises(DecodeError, match="not JSON"):
        get(mock, Pet, content=b"<html>")
    with pytest.raises(DecodeError, match="body is empty"):
        get(mock, Pet)


def test_with_response(mock):
    result = get(
        mock, WithResponse[Pet], json={"id": 1}, status=201, headers={"X-A": "b"}
    )
    assert (result.data, result.status_code, result.headers["x-a"], result.url) == (
        Pet(1),
        201,
        "b",
        "http://api/x",
    )


def test_none_on(mock):
    assert get(mock, Optional[Pet], {"none_on": 404}, status=404) is None
    assert get(mock, None, {"none_on": (404, 410)}, status=410) is None
    result = get(mock, WithResponse[Optional[Pet]], {"none_on": 304}, status=304)
    assert (result.data, result.status_code) == (None, 304)
    with pytest.raises(NotFound):
        get(mock, Optional[Pet], status=404)


def test_accept_headers(mock):
    for tp, accept in [
        (Pet, "application/json, */*;q=0.1"),
        (Stream[Pet], "application/x-ndjson, */*;q=0.1"),
        (bytes, "*/*"),
        (WithResponse[Pet], "application/json, */*;q=0.1"),
        (Annotated[str, ReadWith(Upper())], "text/x-upper"),
    ]:
        get(mock, tp, json={"id": 1})
        assert mock.requests[-1].headers["Accept"] == accept


def test_response_result(mock):
    response = get(
        mock,
        Response,
        {"raise_for_status": False},
        status=500,
        content=b"x" * 2_000_000,
    )
    assert response.status_code == 500 and len(response.content) == 2_000_000
    with pytest.raises(HTTPError):
        get(mock, Response, status=500)
    streamed = get(mock, Response, {"stream": True}, content=[b"a", b"b"])
    with streamed:
        assert list(streamed.iter_bytes()) == [b"a", b"b"]


def test_redirect_is_returned_when_not_followed(mock):
    class Api(Client):
        @GET("/x", follow_redirects=False)
        def response(self) -> Response: ...

        @GET("/x", follow_redirects=False)
        def info(self) -> Headers: ...

    mock.on("GET", "/x", status=302, headers={"Location": "/y"})
    api = Api("http://api", transport=mock)
    assert api.response().status_code == 302
    assert api.info()["location"] == "/y"


def test_head(mock):
    class Api(Client):
        @HEAD("/x")
        def info(self): ...

        @HEAD("/x", none_on=404)
        def maybe(self) -> Optional[Headers]: ...

    mock.on("HEAD", "/x", headers={"X-Size": "5"})
    api = Api("http://api", transport=mock)
    assert api.info()["x-size"] == "5" and api.maybe()["x-size"] == "5"
    mock.on("HEAD", "/x", status=404)
    assert api.maybe() is None


def test_size_limit(mock):
    with pytest.raises(ResponseTooLarge):
        get(mock, bytes, client={"max_response_size": 3}, content=[b"ab", b"cd"])
    assert (
        get(mock, bytes, client={"max_response_size": 4}, content=[b"ab", b"cd"])
        == b"abcd"
    )


# -- streams ------------------------------------------------------------------


def test_lines(mock):
    pieces = [b"a\r", b"\nb", b"b\n\n", "c\u2028d\re\n".encode(), b"last"]
    with get(mock, Lines, content=pieces) as lines:
        assert isinstance(lines, Stream)
        assert list(lines) == ["a", "bb", "", "c\u2028d\re", "last"]


def test_wide_charset_lines(mock):
    text = "uno\nd\u010as\n"
    lines = get(
        mock,
        Lines,
        content=text.encode("utf-16"),
        headers={"Content-Type": "text/plain; charset=utf-16"},
    )
    assert list(lines) == ["uno", "d\u010as"]


def test_line_limit(mock):
    lines = get(
        mock, Lines, client={"max_line_length": 5}, content=[b"12345\n", b"123", b"456"]
    )
    assert next(lines) == "12345"
    with pytest.raises(ResponseTooLarge, match="5 bytes"):
        next(lines)
    with pytest.raises(ResponseTooLarge):
        list(get(mock, Lines, client={"max_line_length": 5}, content=b"1\n123456\n2\n"))


def test_ndjson(mock):
    body = [b'{"id": 1}\n\n{"id', b'": 2}\n{"id": "x"}\n{"id": 4}\n']
    pets = get(mock, Stream[Pet], content=body)
    assert [next(pets), next(pets)] == [Pet(1), Pet(2)]
    with pytest.raises(DecodeError, match=r"Api\.get: line 4: Pet\.id"):
        next(pets)
    with pytest.raises(RuntimeError, match="open a new one"):
        next(pets)  # the last pet is lost, so this is not the end


def test_broken_stream(mock):
    lines = get(mock, Lines, content=[b"one\ntw", TransportError("cut off")])
    assert next(lines) == "one"
    with pytest.raises(TransportError):
        next(lines)


def test_files(mock):
    with get(mock, ByteStream, content=[b"ab", b"c\nd"]) as file:
        assert isinstance(file, io.BufferedReader)
        assert (
            file.read(1) == b"a" and file.readline() == b"bc\n" and file.read() == b"d"
        )
    with get(mock, TextStream, content="ñ\r\nx".encode()) as file:
        assert file.readlines() == ["ñ\r\n", "x"]


def test_custom_reader_on_a_type(mock):
    with get(mock, Feed[int], content=b"1\n2\n") as feed:
        assert list(feed) == [1, 2]
    assert mock.requests[-1].headers["Accept"] == "text/x-feed"


def test_errors_of_stream_endpoints(mock):
    with pytest.raises(NotFound) as caught:
        get(mock, Lines, status=404, content=[b'{"message":', b'"no"}'])
    assert caught.value.message == "no"


class Counting:
    """A transport that counts the responses that are still open."""

    def __init__(self, status=200, content=(b"a\n", b"b\n")):
        self.open = 0
        self.status, self.content = status, content

    def send(self, request):
        self.open += 1

        def close():
            self.open -= 1

        return Response(
            self.status, {}, iter(self.content), request=request, close=close
        )

    def close(self):
        pass


def test_every_response_is_closed():
    for tp in (
        None,
        bytes,
        Headers,
        Pet,
        Lines,
        Stream[bytes],
        ByteStream,
        TextStream,
        WithResponse[Lines],
    ):
        transport = Counting()
        api = endpoint(tp)("http://api", transport=transport)
        try:
            result = api.get()
        except DecodeError:
            result = None
        result = getattr(result, "data", result)
        if hasattr(result, "close"):
            assert transport.open == 1
            result.close()
        assert transport.open == 0, tp
        transport.status = 500
        with pytest.raises(HTTPError):
            api.get()
        assert transport.open == 0, tp


@pytest.mark.parametrize("finish", ["exhaust", "with", "collect", "fail"])
def test_stream_releases_the_connection(finish):
    content = (b"a\n", b"b\n") if finish != "fail" else (b"a\n", b"{")
    transport = Counting(content=content)
    tp = Stream[Dict[str, Any]] if finish == "fail" else Lines
    stream = endpoint(tp)("http://api", transport=transport).get()
    if finish == "exhaust":
        assert len(list(stream)) == 2
    elif finish == "with":
        with stream:
            next(stream)
    elif finish == "fail":
        with pytest.raises(DecodeError):
            next(stream)
    else:
        del stream
        gc.collect()
    assert transport.open == 0


def test_long_ignored_body_is_not_read():
    seen = []

    def body():
        for _ in range(1000):
            seen.append(1)
            yield b"x" * 10_000

    transport = Counting(content=body())
    assert endpoint(None)("http://api", transport=transport).get() is None
    assert transport.open == 0 and len(seen) < 10


def test_delete_of_something_gone(mock):
    class Api(Client):
        @DELETE("/x", none_on=404)
        def delete(self) -> None: ...

    mock.on("DELETE", "/x", [MockResponse(204), MockResponse(404)])
    api = Api("http://api", transport=mock)
    api.delete(), api.delete()


def test_partial_error():
    error = PartialError({"all": 1}, (item for item in ("secret", "b")))
    assert (error.result, error.failures) == ({"all": 1}, ["secret", "b"])
    assert str(error) == "2 parts failed"
    for same in (copy.copy(error), pickle.loads(pickle.dumps(error))):
        assert (same.result, same.failures, str(same)) == (
            error.result,
            error.failures,
            str(error),
        )
    for wrong in ({"table": [1, 2]}, "abc"):
        with pytest.raises(TypeError, match="an item for each part"):
            PartialError(None, wrong)


class OwnError(WirecallError):
    """An exception of a user, with a constructor of its own."""

    def __init__(self, *, code: int) -> None:
        super().__init__(f"code {code}")
        self.code = code


@pytest.mark.parametrize(
    "error",
    [
        WaitTimeout("late", last={"a": 1}, calls=3, seconds=2.5),
        TokenError("no", error="invalid_grant", description="gone"),
        DecodeError("bad"),
        OwnError(code=5),
    ],
)
def test_errors_can_be_copied_and_pickled(error):
    error.add_note("a note")
    for same in (copy.copy(error), pickle.loads(pickle.dumps(error))):
        assert type(same) is type(error) and str(same) == str(error)
        assert vars(same) == vars(error)


def test_an_error_with_a_response_can_be_copied():
    error = HTTPError(Response(404, content=b"no"))
    assert copy.copy(error).response is error.response
    assert str(copy.copy(error)) == str(error)


def test_errors_that_lead_back_to_themselves_or_have_another_base():
    error = OwnError(code=5)
    error.job = {"error": error}
    for same in (copy.deepcopy(error), pickle.loads(pickle.dumps(error))):
        assert same.job["error"] is same and same.code == 5

    class FileError(WirecallError, OSError): ...

    same = copy.copy(FileError(2, "nope", "f.txt"))
    assert same.filename == "f.txt" and "f.txt" in str(same)


def test_errors_with_other_ways_to_be_made_can_be_copied():
    class BadJson(WirecallError, json.JSONDecodeError): ...

    @dataclass(frozen=True)
    class Quota(WirecallError):
        left: int

    error = BadJson("bad", "doc", 1)
    error.extra = 3
    same = copy.copy(error)
    assert (same.msg, same.pos, same.extra, str(same)) == ("bad", 1, 3, str(error))
    assert copy.copy(Quota(1)).left == 1
