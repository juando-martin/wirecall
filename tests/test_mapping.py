# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Where parameters go, how they are encoded, and what is rejected at import."""

import datetime as dt
import decimal
import enum
import io
import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import (
    Annotated,
    Any,
    Dict,
    Generic,
    Iterator,
    List,
    Literal,
    NewType,
    Optional,
    TypeVar,
    Union,
)

import pytest

import wirecall as w
from wirecall import (
    DELETE,
    GET,
    HEAD,
    HTTP,
    PATCH,
    POST,
    UNSET,
    Body,
    BodyParam,
    Client,
    Converter,
    File,
    FilePart,
    Form,
    Header,
    HeaderParam,
    PathParam,
    Query,
    QueryParam,
    Response,
    Service,
    Unset,
    build_request,
    camel_case,
    endpoint_of,
    service,
)


class Color(enum.Enum):
    RED = "red"


UserId = NewType("UserId", int)


@dataclass
class Pet:
    id: int
    photo_urls: Optional[List[str]] = None


class Money:
    def __init__(self, text):
        self.text = text


def money_converter():
    converter = Converter(field_name=camel_case)
    converter.register_unstructure_hook(Money, lambda m: m.text)
    converter.register_structure_hook(Money, lambda data, tp: Money(data))
    return converter


class Api(Client):
    converter = money_converter()

    @GET("/q")
    def query(
        self, a: Query[Any] = None, page_size: Union[int, List[str], None] = None
    ): ...

    @GET("/q")
    def typed(
        self,
        ids: List[int],
        color: Color,
        when: dt.datetime,
        user: UserId,
        kind: Literal["x"] = "x",
        limit: int = 20,
    ) -> None: ...

    @GET("/q")
    def csv(
        self, ids: Annotated[List[int], QueryParam("the ids", style="csv")]
    ) -> None: ...

    @GET("/q")
    def money(self, price: Query[Money]) -> None: ...

    @GET("/p/{a}/{b}", query={"format": "json", "n": 1})
    def path(self, a: str, b: Any) -> None: ...

    @GET("/k/{a}..")
    def dotted(self, a: str) -> None: ...

    @GET("/f/{path}")
    def multi(self, path: Annotated[str, PathParam(multi=True)]) -> None: ...

    @GET("/h")
    def headers_(
        self,
        x_api_key: Header[Optional[str]] = None,
        tags: Header[List[str]] = [],
        renamed: Annotated[bool, HeaderParam("X-Flag")] = True,
    ) -> None: ...

    @POST("/b")
    def body(self, pet: Pet) -> None: ...

    @POST("/b")
    def body_list(self, ids: Body[List[int]]) -> None: ...

    @POST("/b")
    def two(
        self,
        store_id: Body[int],
        reason: Body[Optional[str]] = None,
        note: Body[Optional[str]] = "n",
        gone: Body[Union[str, None, Unset]] = UNSET,
    ) -> None: ...

    @POST("/b")
    def embedded(
        self, name: Annotated[str, BodyParam("theName", embed=True)]
    ) -> None: ...

    @POST("/b")
    def xml(
        self, doc: Annotated[str, BodyParam(content_type="application/xml")]
    ) -> None: ...

    @POST("/b")
    def raw(
        self, data: Body[Union[bytes, io.BytesIO, Path, Iterator[bytes]]]
    ) -> None: ...

    @POST("/b")
    def text(self, data: Body[str]) -> None: ...

    @POST("/b")
    def maybe(self, data: Body[Optional[Pet]] = None) -> None: ...

    @POST("/b")
    def form(
        self,
        name: Form[str],
        page_size: Form[Optional[int]] = None,
        tags: Optional[Form[List[str]]] = None,
    ) -> None: ...

    @POST("/b")
    def upload(self, title: Form[str], files: File[Any]) -> None: ...

    @POST("/b")
    def simple_post(self, name: str) -> None: ...


api = Api("http://api/v1/")


def url(method, *args, **kwargs):
    return build_request(method, *args, **kwargs).url.removeprefix("http://api/v1")


def content(method, *args, **kwargs):
    request = build_request(method, *args, **kwargs)
    return request.content, request.headers.get("content-type")


def test_query_values():
    when = dt.datetime(2026, 12, 19, 10, 0, tzinfo=dt.UTC)
    assert url(api.typed, [1, 2], Color.RED, when, UserId(7)) == (
        "/q?ids=1&ids=2&color=red&when=2026-12-19T10%3A00%3A00%2B00%3A00&user=7&kind=x&limit=20"
    )
    assert (
        url(api.query, a=True, page_size=["x y", "&="])
        == "/q?a=true&pageSize=x%20y&pageSize=%26%3D"
    )
    assert url(api.query, a=UNSET) == "/q"
    assert url(api.query, a=decimal.Decimal("1.50")) == "/q?a=1.50"
    assert (
        url(api.query, a=uuid.UUID(int=1))
        == "/q?a=00000000-0000-0000-0000-000000000001"
    )
    assert url(api.csv, [1, 2]) == "/q?the%20ids=1%2C2"
    assert url(api.csv, []) == "/q"
    assert url(api.money, Money("10 EUR")) == "/q?price=10%20EUR"
    assert url(api.simple_post, "x") == "/b?name=x"


def test_model_in_a_query_fails_on_the_call():
    with pytest.raises(TypeError, match="Api.query.*Pet"):
        build_request(api.query, Pet(1))
    with pytest.raises(TypeError, match="None"):
        build_request(api.query, [None])


def test_path_values():
    assert (
        url(api.path, "docs/a.txt", "ñ?") == "/p/docs%2Fa.txt/%C3%B1%3F?format=json&n=1"
    )
    assert url(api.path, "50%", False) == "/p/50%25/false?format=json&n=1"


@pytest.mark.parametrize(
    "value", ["", ".", "..", "../admin", "a/../b", "a\\..\\b", None, UNSET]
)
def test_unsafe_path_values(value):
    with pytest.raises(ValueError, match="Api.path"):
        build_request(api.path, value, 1)


def test_dots_made_by_substitution():
    assert url(api.dotted, "v1") == "/k/v1.."
    with pytest.raises(ValueError):
        build_request(api.dotted, "v1/")


def test_list_in_a_path():
    with pytest.raises(ValueError, match="single value"):
        build_request(api.path, "a", ["x"])


def test_multi_segment_path():
    assert url(api.multi, "a b/c/") == "/f/a%20b/c/"
    for bad in ("/a", "a//b", "a/../b", "/", "./a"):
        with pytest.raises(ValueError):
            build_request(api.multi, bad)


def test_headers():
    request = build_request(api.headers_, "k", ["a", "b"])
    assert request.headers["X-Api-Key"] == "k"
    assert request.headers["Tags"] == "a,b"
    assert request.headers["X-Flag"] == "true"
    assert "X-Api-Key" not in build_request(api.headers_).headers
    with pytest.raises(ValueError, match="line break"):
        build_request(api.headers_, "a\r\nX-Evil: 1")


def test_json_bodies():
    assert content(api.body, Pet(1)) == (b'{"id":1}', "application/json")
    assert content(api.body, Pet(1, ["ñ"])) == (
        '{"id":1,"photoUrls":["ñ"]}'.encode(),
        "application/json",
    )
    assert content(api.body_list, [1, 2])[0] == b"[1,2]"
    assert content(api.two, 7)[0] == b'{"storeId":7,"note":"n"}'
    assert (
        content(api.two, 7, None, None, None)[0]
        == b'{"storeId":7,"note":null,"gone":null}'
    )
    assert content(api.embedded, "Rex")[0] == b'{"theName":"Rex"}'
    assert content(api.text, "x") == (b'"x"', "application/json")
    assert content(api.maybe) == (None, None)


def test_raw_bodies(tmp_path):
    path = tmp_path / "f"
    path.write_bytes(b"from a path")
    assert content(api.raw, b"x") == (b"x", "application/octet-stream")
    assert content(api.xml, "<a/>") == (b"<a/>", "application/xml")
    for value, replayable in [
        (path, True),
        (io.BytesIO(b"file"), True),
        (iter([b"a"]), False),
    ]:
        request = build_request(api.raw, value)
        assert request.replayable is replayable
        first = b"".join(request.content)
        if replayable:
            assert b"".join(request.iter_content()) == first
        else:
            with pytest.raises(w.BodyNotReplayable):
                list(request.content)


def test_signing_needs_a_replayable_body():
    with pytest.raises(w.BodyNotReplayable):
        list(build_request(api.raw, iter([b"a"])).iter_content())


def test_forms():
    assert content(api.form, "a b&", 3, ["x", "y"]) == (
        b"name=a+b%26&pageSize=3&tags=x&tags=y",
        "application/x-www-form-urlencoded",
    )
    assert content(api.form, "a")[0] == b"name=a"


def test_multipart(tmp_path):
    path = tmp_path / "photo.png"
    path.write_bytes(b"PNG")
    files = [path, b"bytes", FilePart(b"z", "z.bin", "application/x-z")]
    request = build_request(api.upload, "ñ", files)
    first = b"".join(request.content)
    assert first == b"".join(request.iter_content())
    assert request.content.length == len(first)
    boundary = request.headers["content-type"].split("boundary=")[1].encode()
    assert first.count(boundary) == 5
    assert b'filename="photo.png"\r\nContent-Type: image/png\r\n\r\nPNG' in first
    assert b'filename="z.bin"\r\nContent-Type: application/x-z' in first
    assert 'name="title"\r\n\r\nñ'.encode() in first


def test_multipart_with_a_pipe():
    class Pipe:
        def __init__(self):
            self.rest = [b"a", b"b"]

        def read(self, size=-1):
            return self.rest.pop(0) if self.rest else b""

    request = build_request(api.upload, "t", Pipe())
    assert not request.replayable and request.content.length is None
    assert b"\r\n\r\nab\r\n" in b"".join(request.content)


def test_missing_argument_names_the_endpoint():
    with pytest.raises(TypeError, match="Api.body"):
        api.body()


# -- declarations that are rejected -------------------------------------------


def reject(match, make):
    with pytest.raises(TypeError, match=match):
        make()


def declare(decorator, **annotations):
    """Return a function that declares a service with one endpoint."""
    result = annotations.pop("returns", None)
    names = ", ".join(annotations)
    scope: Dict[str, Any] = {}
    exec(f"def method(self, {names}): ...", scope)
    method = scope["method"]
    method.__annotations__ = {**annotations, "return": result}
    return lambda: type("S", (Service,), {"method": decorator(method)})


@pytest.mark.parametrize(
    "match, make",
    [
        ("needs a parameter for {id}", lambda: declare(GET("/{id}"))),
        ("malformed", lambda: declare(GET("/{id"))),
        ("use query=", lambda: declare(GET("/x?y=1"))),
        ("repeats", lambda: declare(GET("/{a}/{a}"), a=int)),
        ("body of a GET", lambda: declare(GET("/"), pet=Pet)),
        ("has no marker", lambda: declare(POST("/"), pet=Pet, other=Body[int])),
        ("has no marker", lambda: declare(POST("/"), a=Pet, b=Pet)),
        (
            "cannot be combined with a form",
            lambda: declare(POST("/"), a=Form[str], b=Body[int]),
        ),
        (
            "raw body",
            lambda: declare(
                POST("/"),
                a=Body[int],
                b=Annotated[bytes, BodyParam(content_type="x/y")],
            ),
        ),
        ("needs a marker", lambda: declare(POST("/"), data=bytes)),
        ("needs a marker", lambda: declare(POST("/"), data=io.BytesIO)),
        (
            "several markers",
            lambda: declare(POST("/"), a=Annotated[str, QueryParam(), HeaderParam()]),
        ),
        ("placeholder of the path", lambda: declare(GET("/{a}"), a=Query[str])),
        ("Stream", lambda: declare(GET("/"), returns=Iterator[bytes])),
        (
            "result type Response",
            lambda: declare(GET("/", raise_for_status=False), returns=str),
        ),
        ("result type Response", lambda: declare(GET("/", stream=True), returns=str)),
        (
            "follow_redirects",
            lambda: declare(GET("/", follow_redirects=False), returns=str),
        ),
        ("allows None", lambda: declare(GET("/", none_on=404), returns=str)),
        ("4xx", lambda: declare(GET("/", none_on=500), returns=None)),
        ("HEAD has no body", lambda: declare(HEAD("/"), returns=str)),
        ("chunk_size", lambda: declare(GET("/", chunk_size=0))),
        ("origins", lambda: declare(POST("/", resend_body_to={"uploads.example.com"}))),
        ("not a string", lambda: declare(POST("/", resend_body_to="https://a"))),
        ("not a valid HTTP method", lambda: declare(HTTP("BAD METHOD"))),
        ("unknown endpoint options", lambda: declare(GET("/", nope=1))),
        ("parentheses", lambda: declare(GET)),
    ],
)
def test_rejected_at_import(match, make):
    reject(match, lambda: make()())


def test_var_arguments_are_rejected():
    def make():
        class S(Service):
            @GET("/")
            def a(self, **filters: str) -> None: ...

    reject("client.request", make)


def test_request_in_a_stub_is_rejected():
    def make():
        class S(Service):
            @GET("/")
            def a(self, *, request: w.Request = w.INJECTED) -> None: ...

    reject("use a generator", make)


def test_body_with_code_is_rejected():
    def make():
        class S(Service):
            @GET("/")
            def a(self) -> int:
                return 5

    reject("S.a: the body", make)


@pytest.mark.parametrize("name", ["client", "headers", "timeout"])
def test_reserved_names(name):
    reject(
        "used by the library", lambda: type("S", (Service,), {name: service(Service)})
    )


def test_reserved_names_of_a_client():
    reject(
        "used by the library", lambda: type("C", (Client,), {"auth": service(Service)})
    )
    type("S", (Service,), {"auth": service(Service)})


def test_parameter_types_are_checked_with_the_converter():
    class Prices(Service):
        @GET("/")
        def find(self, price: Query[Money]) -> None: ...

    class Good(Client):
        converter = money_converter()
        prices = service(Prices)

    reject(
        "Prices.find.*Money",
        lambda: type("Bad", (Client,), {"prices": service(Prices)}),
    )


def test_endpoint_outside_a_service():
    class Loose:
        @GET("/")
        def get(self) -> None: ...

    reject("must derive from Service", lambda: Loose().get())


# -- services -----------------------------------------------------------------

T = TypeVar("T")


class Crud(Service, Generic[T]):
    @GET("/{id}", none_on=404)
    def get(self, id: int) -> Optional[T]: ...

    @POST()
    def add(self, item: Body[T]) -> T: ...


class Pets(Crud[Pet], path="/pet"):
    @DELETE("/{id}")
    def delete(self, id: int) -> None: ...


class SpecialPets(Pets):
    @GET("/special/{id}")
    def get(self, id: int) -> Optional[Pet]: ...

    def both(self, id: int):
        return self.get(id), super().get(id)


class Orders(Service, path="/orders/{order_id}"):
    @GET()
    def get(self, user_id: int, order_id: int) -> "LaterOrder": ...


class Users(Service, path="/users/{user_id}/"):
    orders = service(Orders)

    @GET()
    def one(self, user_id: int) -> None: ...

    @GET("/")
    def slash(self, user_id: int) -> None: ...


@dataclass
class LaterOrder:
    id: int


class Store(Client):
    pets = service(Pets)
    special = service(SpecialPets)
    users = service(Users)


@pytest.fixture
def store(mock):
    return Store("http://api", transport=mock)


def test_generic_service(store, mock):
    mock.on("GET", "/pet/1", json={"id": 1}).on("GET", "/pet/2", status=404)
    mock.on("POST", "/pet", json={"id": 3})
    assert store.pets.get(1) == Pet(1)
    assert store.pets.get(2) is None
    assert store.pets.add(Pet(3)) == Pet(3)
    assert endpoint_of(Pets.get).signature.return_annotation == Optional[T]
    assert Pets.get.__annotations__["return"] == Optional[Pet]
    assert endpoint_of(Pets.get).name == "Pets.get"


def test_super_reaches_the_parent_endpoint(store, mock):
    mock.on("GET", "/pet/special/1", json={"id": 10}).on(
        "GET", "/pet/1", json={"id": 1}
    )
    assert store.special.both(1) == (Pet(10), Pet(1))


def test_open_generic_service_cannot_be_attached():
    reject("open type variables", lambda: service(Crud))


def test_nested_paths(store):
    assert (
        build_request(store.users.orders.get, 5, 6).url == "http://api/users/5/orders/6"
    )
    assert build_request(store.users.one, 5).url == "http://api/users/5/"
    assert build_request(store.users.slash, 5).url == "http://api/users/5/"
    assert (
        endpoint_of(store.users.orders.get).path == "/users/{user_id}/orders/{order_id}"
    )
    assert store.users.orders is store.users.orders
    assert store.users.orders.client is store


def test_enclosing_placeholder_is_required():
    class Items(Service, path="/items"):
        @GET()
        def all(self) -> None: ...

    outer = type("Outer", (Service,), {"items": service(Items)}, path="/o/{outer_id}")
    reject(
        "Items.all.*outer_id", lambda: type("C", (Client,), {"outer": service(outer)})
    )


def test_same_service_at_two_places(mock):
    class Items(Service, path="/items"):
        @GET("/{id}")
        def get(self, id: int) -> int: ...

    a = type("A", (Service,), {"items": service(Items)}, path="/a")
    b = type("B", (Service,), {"items": service(Items)}, path="/b")
    api = type("C", (Client,), {"a": service(a), "b": service(b)})(
        "http://api", transport=mock
    )
    mock.on("GET", "/a/items/1", json=1).on("GET", "/b/items/1", json=2)
    assert (api.a.items.get(1), api.b.items.get(1)) == (1, 2)


def test_name_that_never_exists():
    class C(Client):
        @GET("/")
        def get(self) -> "Missing": ...  # noqa: F821

    with pytest.raises(TypeError, match="Missing"):
        C("http://api").get()


def test_base_url_is_checked():
    for bad in ("", "/x", "ftp://h", "http://h?x=1"):
        with pytest.raises(ValueError):
            Client(bad)


def test_patch_is_partial():
    class C(Client):
        @PATCH("/")
        def patch(self, pet: Pet) -> None: ...

    assert json.loads(build_request(C("http://api").patch, Pet(1)).content) == {"id": 1}


def test_undeclared_response(store, mock):
    mock.on("GET", "/x", status=200, json={"a": [1]})
    assert store.request("GET", "/x") == {"a": [1]}
    assert store.request(
        "GET", "/x", returns=Dict[str, List[int]], query={"s": ["a", "b"], "n": None}
    ) == {"a": [1]}
    assert mock.requests[-1].url == "http://api/x?s=a&s=b"
    assert isinstance(store.request("GET", "/x", returns=Response), Response)
