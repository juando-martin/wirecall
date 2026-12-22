# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Bugs of published versions, one or more tests for each.

Most were found in a code review of 0.1.1.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import time
from dataclasses import InitVar, dataclass, field
from decimal import Decimal
from enum import Enum
from typing import (
    Annotated,
    Any,
    Dict,
    Generic,
    List,
    Literal,
    NotRequired,
    Optional,
    Required,
    TypedDict,
    TypeVar,
    Union,
)

import pydantic
import pytest
from typing_extensions import TypedDict as PydanticTypedDict

from wirecall import (
    GET,
    POST,
    UNSET,
    ApiKeyAuth,
    BearerAuth,
    Body,
    BodyParam,
    ByteStream,
    Client,
    Converter,
    DeadlineExceeded,
    DecodeError,
    Discriminator,
    File,
    Form,
    Header,
    Headers,
    JsonObject,
    Lines,
    NotFound,
    PathParam,
    RedirectError,
    Request,
    Response,
    Retry,
    ServerError,
    Service,
    Stream,
    TextStream,
    TransportError,
    Unset,
    build_request,
    camel_case,
    service,
)
from wirecall.pydantic import PydanticConverter
from wirecall.testing import MockResponse, MockTransport, ScriptServer

BASE = "https://api.example.com"
BOTH = pytest.mark.parametrize(
    "converter", [Converter(), PydanticConverter()], ids=["builtin", "pydantic"]
)


def read(converter, text, tp):
    """Read JSON text the way a response is read."""
    return converter.structure(converter.load_json(text.encode(), tp), tp)


# -- secrets and origins ------------------------------------------------------


class Plain(Client):
    @GET("/a")
    def get(self) -> JsonObject: ...


def test_query_key_stays_hidden_after_a_redirect(mock, caplog):
    caplog.set_level(logging.DEBUG)
    mock.on("GET", "/a", status=301, headers={"Location": "/b?appid=S3CRET"})
    mock.on("GET", "/b", status=500)
    with pytest.raises(ServerError) as caught:
        Plain(BASE, transport=mock, auth=ApiKeyAuth("appid", "S3CRET", "query")).get()
    assert "S3CRET" not in caplog.text + str(caught.value) + repr(caught.value.response)
    mock.on(
        "GET",
        "/b",
        status=302,
        headers={"Location": "http://api.example.com/c?appid=S3CRET"},
    )
    with pytest.raises(RedirectError) as blocked:
        Plain(BASE, transport=mock, auth=ApiKeyAuth("appid", "S3CRET", "query")).get()
    assert "S3CRET" not in str(blocked.value) + caplog.text


def test_query_key_stays_hidden_in_a_followed_link(mock, caplog):
    caplog.set_level(logging.DEBUG)
    mock.on("GET", "/a", status=500)
    api = Plain(BASE, transport=mock, auth=ApiKeyAuth("appid", "S3CRET", "query"))
    with pytest.raises(ServerError) as caught:
        api.request("GET", f"{BASE}/a?appid=S3CRET")
    assert "S3CRET" not in caplog.text + str(caught.value)


def test_international_host_gets_credentials(mock):
    mock.on("GET", "/a", json={})
    Plain(
        "https://münchen.example",
        transport=mock,
        auth=BearerAuth("t"),
        headers={"X-Tenant": "1"},
    ).get()
    sent = mock.requests[0].headers
    assert sent["Authorization"] == "Bearer t" and sent["X-Tenant"] == "1"


def test_international_origin_may_receive_a_body(mock):
    class Up(Client):
        @POST("/a", resend_body_to={"https://bücher.example"})
        def up(self, data: Body[bytes]) -> None: ...

    mock.on("POST", "/a", status=307, headers={"Location": "https://bücher.example/b"})
    mock.on("POST", "/b")
    Up(BASE, transport=mock).up(b"x")
    assert mock.requests[-1].content == b"x"


def test_explicit_headers_survive_a_redirect_on_the_same_foreign_host(mock):
    mock.on("GET", "https://o.example/a", status=301, headers={"Location": "/b"})
    mock.on(
        "GET",
        "https://o.example/b",
        status=302,
        headers={"Location": "https://third.example/c"},
    )
    mock.on("GET", "https://third.example/c", json={})
    Plain(BASE, transport=mock).request(
        "GET", "https://o.example/a", headers={"X-Key": "k"}
    )
    assert [r.headers.get("X-Key") for r in mock.requests] == ["k", "k", None]


# -- time limits and settings -------------------------------------------------


class Slow(Client):
    @GET("/n")
    def none(self) -> None: ...

    @GET("/n")
    def headers_only(self) -> Headers: ...

    @GET("/n")
    def stream(self) -> Stream[bytes]: ...


@pytest.mark.parametrize(
    "name, status", [("none", 200), ("headers_only", 200), ("stream", 500)]
)
def test_deadline_covers_bodies_that_are_not_handed_over(name, status):
    done = threading.Event()

    def stalls(connection):
        connection.sendall(
            b"HTTP/1.1 %d Any\r\nContent-Length: 100\r\n\r\nhalf" % status
        )
        done.wait(4)

    with (
        ScriptServer(stalls) as server,
        Slow(server.url, deadline=0.3, timeout=(2, 3)) as api,
    ):
        started = time.monotonic()
        try:
            getattr(api, name)()
        except (DeadlineExceeded, ServerError):
            pass
        elapsed = time.monotonic() - started
        done.set()
    assert elapsed < 1.5


def test_direct_send_uses_the_settings_of_the_client(mock):
    mock.on("GET", "/a", json={"a": "1"})
    api = Plain(BASE, transport=mock, timeout=7, deadline=9)
    request = Request("GET", f"{BASE}/a")
    api.send(request, stream=False), api.send(request, stream=False)
    assert [(r.timeout, r.deadline) for r in mock.requests] == [((7, 7), 9)] * 2
    api.send(Request("GET", f"{BASE}/a", timeout=3), stream=False)
    assert mock.requests[-1].timeout == (3, 3)


def test_arguments_of_request_win_over_with_options(mock):
    mock.on("GET", "/a", json={})
    api = Plain(BASE, transport=mock).with_options(timeout=5, deadline=3)
    api.request("GET", "/a", timeout=60, deadline=None)
    assert mock.requests[0].timeout == 60 and mock.requests[0].deadline is None
    api.request("GET", "/a")
    assert mock.requests[1].deadline == 3


# -- broken responses ---------------------------------------------------------


@pytest.mark.parametrize(
    "failure", [TransportError("cut off"), DecodeError("bad gzip", Response(200))]
)
def test_status_survives_a_broken_error_body(mock, clock, failure):
    class Api(Client):
        @GET("/a")
        def get(self) -> JsonObject: ...

        @GET("/a")
        def stream(self) -> Stream[bytes]: ...

        @GET("/a", none_on=404)
        def maybe(self) -> Optional[JsonObject]: ...

    api = Api(BASE, transport=mock, retry=Retry(3))
    mock.on("GET", "/a", status=404, content=[b"par", failure])
    for call in (api.get, api.stream):
        mock.requests.clear()
        with pytest.raises(NotFound):
            call()
        assert len(mock.requests) == 1
    assert api.maybe() is None
    mock.on(
        "GET", "/a", [MockResponse(503, content=[failure]), MockResponse(json={"a": 1})]
    )
    assert api.get().a == 1


def test_broken_body_of_a_redirect_does_not_matter(mock):
    broken = [DecodeError("bad gzip", Response(200))]
    mock.on("GET", "/a", status=302, headers={"Location": "/b"}, content=broken).on(
        "GET", "/b", json={"a": 1}
    )
    assert Plain(BASE, transport=mock).get().a == 1


def test_unchecked_status_still_reports_a_broken_body(mock):
    class Api(Client):
        @GET("/a", raise_for_status=False)
        def get(self) -> Response: ...

    mock.on("GET", "/a", status=400, content=[b"par", TransportError("cut off")])
    with pytest.raises(TransportError):
        Api(BASE, transport=mock).get()


@pytest.mark.parametrize("charset", ["hex", "base64", "undefined", "idna", "nope"])
def test_impossible_charsets_mean_utf8(mock, charset):
    class Api(Client):
        @GET("/a")
        def text(self) -> str: ...

        @GET("/a")
        def file(self) -> TextStream: ...

    mock.on(
        "GET",
        "/a",
        content="ñ".encode(),
        headers={"Content-Type": f"text/plain; charset={charset}"},
    )
    api = Api(BASE, transport=mock)
    assert api.text() == "ñ"
    with api.file() as file:
        assert file.read() == "ñ"


# -- building requests --------------------------------------------------------


class Bodies(Client):
    @POST("/f")
    def file(self, file: File[bytes]) -> None: ...

    @POST("/f", headers={"Content-Type": "text/plain"})
    def file_with_header(self, file: File[bytes]) -> None: ...

    @POST("/f")
    def form(self, name: Form[str]) -> None: ...

    @POST(
        "/f",
        headers={"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"},
    )
    def form_with_header(self, name: Form[str]) -> None: ...

    @POST("/f")
    def csv(
        self, data: Annotated[bytes, BodyParam(content_type="text/csv")]
    ) -> None: ...

    @POST("/f")
    def own(self, data: Body[bytes], content_type: Header[str]) -> None: ...

    @POST("/f")
    def model(self, data: Dict[str, int]) -> None: ...


def test_media_type_follows_the_body(mock):
    api = Bodies(
        BASE, transport=mock, headers={"content-type": "application/vnd.api+json"}
    )

    def sent(method, *args):
        return build_request(method, *args).headers["Content-Type"]

    assert sent(api.file, b"x").startswith("multipart/form-data; boundary=")
    assert sent(api.file_with_header, b"x").startswith("multipart/form-data; boundary=")
    assert sent(api.form, "x") == "application/x-www-form-urlencoded"
    assert sent(api.form_with_header, "x").endswith("; charset=utf-8")
    assert sent(api.csv, b"x") == "text/csv"
    assert sent(api.own, b"x", "image/png") == "image/png"
    # A default may still name a flavour of JSON.
    assert sent(api.model, {"a": 1}) == "application/vnd.api+json"


def test_query_is_added_before_a_fragment(mock):
    mock.on("GET", "/j", json={})
    api = Plain(BASE, transport=mock)
    for path in ("/j#frag", "/j?b=2#frag", "/j?", f"{BASE}/j#a?b"):
        api.request("GET", path, query={"a": 1})
    assert [r.url.removeprefix(BASE) for r in mock.requests] == [
        "/j?a=1",
        "/j?b=2&a=1",
        "/j?a=1",
        "/j?a=1",
    ]


def test_marker_for_a_placeholder_of_the_enclosing_service():
    class Repos(Service, path="/repos"):
        @GET("/{repo}")
        def get(
            self, user: Annotated[str, PathParam(multi=True)], repo: str
        ) -> None: ...

        @GET("/{repo}/owner")
        def renamed(
            self, owner: Annotated[str, PathParam("user")], repo: str
        ) -> None: ...

    class User(Service, path="/users/{user}"):
        repos = service(Repos)

    class Api(Client):
        user = service(User)

    api = Api(BASE)
    assert (
        build_request(api.user.repos.get, "a/b", "r").url == f"{BASE}/users/a/b/repos/r"
    )
    assert (
        build_request(api.user.repos.renamed, "me", "r").url
        == f"{BASE}/users/me/repos/r/owner"
    )
    api.close()
    with pytest.raises(TypeError, match="no placeholder {user}"):

        class Wrong(Client):
            repos = service(Repos)


@pytest.mark.parametrize(
    "name, key",
    [
        ("_id", "_id"),
        ("__a_b", "__aB"),
        ("photo_urls", "photoUrls"),
        ("id_", "id"),
        ("a__b", "aB"),
        ("x_1", "x1"),
        ("_", "_"),
    ],
)
def test_camel_case(name, key):
    assert camel_case(name) == key


# -- models -------------------------------------------------------------------


class Base(TypedDict):
    id: int
    nick: NotRequired[str]


class Derived(Base, total=False):
    size: int
    kind: Required[Annotated[str, "note"]]


def test_optional_keys_with_postponed_annotations():
    converter = Converter()
    converter.check(Derived)
    assert converter.structure({"id": 1}, Base) == {"id": 1}
    assert converter.structure({"id": 1, "kind": "k"}, Derived) == {
        "id": 1,
        "kind": "k",
    }
    for data, key in (({"nick": "x"}, "id"), ({"id": 1}, "kind")):
        with pytest.raises(ValueError, match=f"{key}: missing"):
            converter.structure(data, Derived if "id" in data else Base)


class Color(Enum):
    RED = "red"


class Strict(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(strict=True)

    when: dt.datetime
    day: dt.date
    color: Color
    pair: tuple[int, int]
    price: Decimal
    ratio: float


@BOTH
def test_strict_pydantic_model(converter):
    text = (
        '{"when": "2026-01-01T00:00:00Z", "day": "2026-01-02", "color": "red", '
        '"pair": [1, 2], "price": 12345678901234567.8910, "ratio": 0.5}'
    )
    value = read(converter, text, Strict)
    assert value.when.year == 2026 and value.color is Color.RED and value.pair == (1, 2)
    assert value.price == Decimal("12345678901234567.8910") and value.ratio == 0.5
    with pytest.raises(ValueError, match="ratio"):
        read(converter, text.replace("0.5", '"0.5"'), Strict)


LONG = "12345678901234567.8910"
BIG = "123456789012345678901234567890"
ItemT = TypeVar("ItemT")


class Inner(pydantic.BaseModel):
    price: Annotated[Decimal, pydantic.Field(alias="unitPrice")]


class Box(pydantic.BaseModel, Generic[ItemT]):
    item: ItemT


class PydanticDict(PydanticTypedDict):
    d: Decimal


class Root(pydantic.RootModel[List[Decimal]]):
    pass


class Money(pydantic.BaseModel):
    d: Decimal
    maybe: Optional[Decimal] = None
    rows: List[Dict[str, Inner]] = []
    pair: Optional[tuple[str, Decimal]] = None
    root: Optional[Root] = None
    typed: Optional[PydanticDict] = None
    either: Union[float, Decimal, None] = None
    free: Any = None


@BOTH
def test_pydantic_decimals_keep_their_digits(converter):
    text = (
        '{"d": L, "maybe": L, "rows": [{"k": {"unitPrice": L}}], "pair": ["a", L], '
        '"root": [L], "typed": {"d": L}, "either": 1.5, "free": [1.5]}'
    ).replace("L", LONG)
    value, exact = read(converter, text, Money), Decimal(LONG)
    assert (value.d, value.maybe, value.rows[0]["k"].price) == (exact,) * 3
    assert (
        value.pair == ("a", exact)
        and value.root.root == [exact]
        and value.typed == {"d": exact}
    )
    assert value.either == 1.5 and value.free == [1.5] and type(value.free[0]) is float
    assert read(converter, f'{{"d": {BIG}}}', Money).d == Decimal(BIG)
    assert (
        read(converter, f'{{"item": {{"unitPrice": {LONG}}}}}', Box[Inner]).item.price
        == exact
    )
    assert read(converter, f'[{{"d": {LONG}}}]', List[Money])[0].d == exact


@dataclass
class Amount:
    value: Decimal


@dataclass
class Page(Generic[ItemT]):
    items: List[ItemT]
    first: Optional[ItemT] = None


@dataclass
class AmountPage(Page[Amount]):
    total: int = 0


@dataclass
class Keyed(Page[ItemT], Generic[ItemT]):
    key: str = ""


def test_model_derived_from_a_filled_in_generic():
    converter = Converter()
    for tp in (AmountPage, Keyed[Amount]):
        converter.check(tp)
        value = read(converter, f'{{"items": [{{"value": {LONG}}}]}}', tp)
        assert value.items == [Amount(Decimal(LONG))] and type(value).__name__ in str(
            tp
        )


class Patch(pydantic.BaseModel):
    status: Union[str, None, Unset] = UNSET
    name: Optional[str] = None


class Wrapper(pydantic.BaseModel):
    patches: List[Patch] = []
    by_name: Dict[str, Patch] = {}


@BOTH
def test_unset_pydantic_fields_are_left_out(converter):
    assert "status" not in converter.unstructure(Patch())
    assert converter.unstructure(Patch(status=None))["status"] is None
    assert converter.unstructure(Patch(status=UNSET, name="x"), partial=True) == {
        "name": "x"
    }
    nested = Wrapper(patches=[Patch(), Patch(status="s")], by_name={"k": Patch()})
    for partial in (False, True):
        assert "UNSET" not in json.dumps(converter.unstructure(nested, partial=partial))
        assert "UNSET" not in json.dumps(
            converter.unstructure([nested], partial=partial)
        )
    assert converter.unstructure(nested)["patches"][1]["status"] == "s"


def test_none_defaults_inside_a_root_model():
    assert Converter().unstructure(pydantic.RootModel[List[Patch]]([Patch()])) == [{}]


class K(Enum):
    CAT = "cat"
    DOG = "dog"


@dataclass
class Cat:
    kind: Literal[K.CAT]
    name: str = ""


@dataclass
class Dog:
    kind: Literal[K.DOG]
    name: str = ""


class RC(TypedDict, total=False):
    k: Required[Literal["c"]]


class RD(TypedDict, total=False):
    k: NotRequired[Literal["d"]]


class VC(pydantic.BaseModel):
    pet_type: Literal["cat"] = pydantic.Field(validation_alias="petType")


class VD(pydantic.BaseModel):
    pet_type: Literal["dog"] = pydantic.Field(
        validation_alias=pydantic.AliasChoices("petType", "type")
    )


@pytest.mark.parametrize(
    "first, second, key, tags",
    [
        (Cat, Dog, "kind", ("cat", "dog")),
        (RC, RD, "k", ("c", "d")),
        (VC, VD, "petType", ("cat", "dog")),
    ],
)
def test_tagged_unions(first, second, key, tags):
    converter = Converter()
    for tp in (
        Union[first, second],
        Annotated[Union[first, second], Discriminator(key)],
    ):
        converter.check(tp)
        values = [converter.structure({key: tag}, tp) for tag in tags]
        if first is RC:
            assert values == [{"k": "c"}, {"k": "d"}]
        else:
            assert [type(v) for v in values] == [first, second]


@dataclass
class NeedsMore:
    a: int
    b: InitVar[int]


@dataclass
class HasDefault:
    a: int
    b: InitVar[int] = 5
    c: int = field(init=False, default=0)


def test_required_initvar_is_reported_early():
    converter = Converter()
    with pytest.raises(TypeError, match="NeedsMore.*'b'"):
        converter.check(NeedsMore)
    converter.check_send(NeedsMore)
    assert converter.unstructure(NeedsMore(1, 2)) == {"a": 1}
    converter.check(HasDefault)
    assert converter.structure({"a": 1}, HasDefault) == HasDefault(1)


# -- 0.2.1: a broken stream looked finished after its first error -----------------


class Streams(Client):
    @GET("/x")
    def lines(self) -> Lines: ...

    @GET("/x")
    def data(self) -> Stream[bytes]: ...

    @GET("/x")
    def text(self) -> Stream[str]: ...

    @GET("/x")
    def numbers(self) -> Stream[int]: ...

    @GET("/x")
    def byte_file(self) -> ByteStream: ...

    @GET("/x")
    def text_file(self) -> TextStream: ...

    @GET("/x", stream=True)
    def response(self) -> Response: ...


def broken_streams(*pieces):
    mock = MockTransport()
    mock.on("GET", "/x", content=[*pieces])
    return Streams("https://api.example.com", transport=mock)


BROKEN_READS = {
    "lines": lambda api: api.lines().__next__,
    "data": lambda api: api.data().__next__,
    "text": lambda api: api.text().__next__,
    "numbers": lambda api: api.numbers().__next__,
    "iter_bytes": lambda api: api.response().iter_bytes().__next__,
    "iter_lines": lambda api: api.response().iter_lines().__next__,
    "byte_file.read": lambda api: api.byte_file().read,
    "byte_file.readline": lambda api: api.byte_file().readline,
    "text_file.read": lambda api: api.text_file().read,
    "text_file.readline": lambda api: api.text_file().readline,
}


@pytest.mark.parametrize("name", BROKEN_READS)
def test_broken_stream_never_looks_finished(name):
    read = BROKEN_READS[name](broken_streams(b"1\n", TransportError("cut off")))
    if not name.endswith(".read"):
        assert read() in ("1", b"1\n", "1\n", 1)
    with pytest.raises(TransportError, match="cut off"):
        read()
    for _ in range(3):
        with pytest.raises(RuntimeError, match="open a new one"):
            read()


@pytest.mark.parametrize("name", BROKEN_READS)
def test_loop_that_catches_stream_errors_ends(name):
    """It must neither run forever nor take lost data for complete data."""
    read = BROKEN_READS[name](broken_streams(b"1\n", TransportError("cut off")))
    errors = 0
    with pytest.raises(RuntimeError, match="open a new one"):
        while errors < 100:
            try:
                read()
            except TransportError:
                errors += 1
    assert errors == 1


def test_bad_item_does_not_look_like_the_end():
    numbers = broken_streams(b"1\nx\n3\n").numbers()
    assert next(numbers) == 1
    with pytest.raises(DecodeError):
        next(numbers)
    for _ in range(2):
        with pytest.raises(RuntimeError, match="open a new one"):
            next(numbers)


def test_real_or_explicit_end_of_a_stream_is_not_an_error():
    for name in ("lines", "data", "text", "numbers"):
        whole = getattr(broken_streams(b"1\n", b"2\n"), name)()
        assert len(list(whole)) == 2
        assert list(whole) == list(whole) == []
        with getattr(broken_streams(b"1\n", b"2\n"), name)() as closed:
            next(closed)
        assert list(closed) == []
        with getattr(
            broken_streams(b"1\n", TransportError("cut off")), name
        )() as broken:
            next(broken)
            with pytest.raises(TransportError):
                next(broken)
        assert list(broken) == []
    pieces = broken_streams(b"1\n").response().iter_bytes()
    assert list(pieces) == [b"1\n"] and list(pieces) == []


def test_stream_made_by_a_custom_reader_remembers_its_error():
    def items():
        yield 1
        raise ValueError("bad")

    stream = Stream(Response(200), items())
    assert next(stream) == 1
    with pytest.raises(ValueError, match="bad"):
        next(stream)
    with pytest.raises(RuntimeError, match="open a new one"):
        next(stream)
