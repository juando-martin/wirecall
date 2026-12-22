# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""What generated clients need from the library."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Dict, List, Literal, NewType, Optional, Union

import pytest

from wirecall import (
    GET,
    POST,
    UNSET,
    ApiKeyAuth,
    AsyncClient,
    AsyncStream,
    BasicAuth,
    BearerAuth,
    BodyParam,
    Client,
    Conflict,
    Converter,
    File,
    Form,
    FormParam,
    HTTPError,
    Json,
    JsonBody,
    MultiAuth,
    NotFound,
    PathParam,
    QueryParam,
    RefreshingAuth,
    Service,
    Stream,
    StructureError,
    Unset,
    Upload,
    build_request,
    camel_case,
    service,
)
from wirecall.testing import (
    AsyncMockTransport,
    MockResponse,
    MockTransport,
    assert_same_api,
)

from typing import Annotated  # isort: skip

BASE = "https://api.example.com"


# -- styles -------------------------------------------------------------------


@dataclass
class Range:
    gte: Optional[int] = None
    lt: Optional[int] = None


@dataclass
class Item:
    price: str
    tags: List[str]
    size: Optional[Range] = None


class Styles(Client):
    converter = Converter(field_name=camel_case)

    @GET("/x")
    def deep(
        self,
        created: Annotated[Union[Range, int, None], QueryParam(style="deep")] = None,
    ) -> None: ...

    @GET("/x")
    def flat(self, filter_by: Annotated[Range, QueryParam(style="flat")]) -> None: ...

    @GET("/x")
    def json(
        self, filter_by: Annotated[Dict[str, Any], QueryParam(style="json")]
    ) -> None: ...

    @GET("/x")
    def joined(
        self,
        a: Annotated[List[int], QueryParam(style="pipe")],
        b: Annotated[List[int], QueryParam(style="space")],
    ) -> None: ...

    @POST("/x")
    def form(
        self,
        items: Annotated[List[Item], FormParam(style="deep")],
        meta_data: Annotated[Dict[str, str], FormParam(style="deep")],
        note: Annotated[Optional[Range], FormParam(style="json")] = None,
        ids: Annotated[Optional[List[int]], FormParam(style="csv")] = None,
    ) -> None: ...


def query(method, *args, **kwargs):
    from urllib.parse import parse_qsl, urlsplit

    return parse_qsl(
        urlsplit(build_request(method, *args, **kwargs).url).query,
        keep_blank_values=True,
    )


def form(method, *args, **kwargs):
    from urllib.parse import parse_qsl

    return parse_qsl(
        build_request(method, *args, **kwargs).content.decode(), keep_blank_values=True
    )


def test_styles_of_nested_values():
    api = Styles(BASE)
    assert query(api.deep, Range(5, 9)) == [("created[gte]", "5"), ("created[lt]", "9")]
    assert query(api.deep, 5) == [("created", "5")]
    assert query(api.deep) == query(api.deep, Range()) == []
    assert query(api.flat, Range(lt=3)) == [("lt", "3")]
    assert query(api.json, {"a": [1, None]}) == [("filterBy", '{"a":[1,null]}')]
    assert query(api.joined, [1, 2], [3, 4]) == [("a", "1|2"), ("b", "3 4")]
    sent = form(
        api.form,
        [Item("p", ["a", "b"], Range(1)), Item("q", [])],
        {"k y": "v"},
        Range(2),
        [1, 2],
    )
    assert sent == [
        ("items[0][price]", "p"),
        ("items[0][tags][]", "a"),
        ("items[0][tags][]", "b"),
        ("items[0][size][gte]", "1"),
        ("items[1][price]", "q"),
        ("metaData[k y]", "v"),
        ("note", '{"gte":2}'),
        ("ids", "1,2"),
    ]


def test_nested_null_and_secret():
    class Api(Client):
        @GET("/x")
        def get(
            self, f: Annotated[Dict[str, Any], QueryParam(style="deep", secret=True)]
        ) -> None: ...

    request = build_request(Api(BASE).get, {"a": {"b": None, "c": True}, "d": 1.5})
    assert request.url.endswith("?f%5Ba%5D%5Bb%5D=&f%5Ba%5D%5Bc%5D=true&f%5Bd%5D=1.5")
    assert "true" not in repr(request)


def test_wrong_styles():
    with pytest.raises(ValueError, match="style must be"):
        QueryParam(style="other")
    with pytest.raises(ValueError, match="style must be"):
        FormParam(style="other")

    # A model without a style is sent flat, since 0.7.0.
    class Plain(Client):
        @GET("/x")
        def get(self, f: Annotated[Range, QueryParam()]) -> None: ...

    assert build_request(Plain(BASE).get, Range(1, 2)).url.endswith("/x?gte=1&lt=2")

    class Flat(Client):
        @GET("/x")
        def get(
            self, f: Annotated[Dict[str, Any], QueryParam(style="flat")]
        ) -> None: ...

    with pytest.raises(TypeError, match="nested"):
        build_request(Flat(BASE).get, {"a": {"b": 1}})
    with pytest.raises(TypeError, match="object"):
        build_request(Flat(BASE).get, [1])


# -- unions -------------------------------------------------------------------


@dataclass
class Simple:
    id: int
    name: Optional[str] = None


@dataclass
class Full:
    id: int
    name: Optional[str] = None
    email: Optional[str] = None


@dataclass
class Other:
    id: str
    email: Optional[str] = None


def test_best_fit_of_similar_models():
    union = Union[Simple, Full, Other]
    with pytest.raises(TypeError, match='unions="best"'):
        Converter().check(union)
    best = Converter(unions="best")
    best.check(union)
    assert best.structure({"id": 1}, union) == Simple(1)
    assert best.structure({"id": 1, "email": "e"}, union) == Full(1, email="e")
    assert best.structure({"id": "x", "email": "e"}, union) == Other("x", "e")
    assert best.structure([{"id": 1}], List[union]) == [Simple(1)]
    assert best.structure({"id": 1}, Union[Simple, Full, Dict[str, Any]]) == Simple(1)
    assert best.structure({"z": 1}, Union[Simple, Full, Dict[str, Any]]) == {"z": 1}
    # The error is the one of the model that looks most like the data.
    with pytest.raises(ValueError, match=r"\.id: expected int, got array"):
        best.structure({"id": [], "name": "n", "email": "e"}, Union[Simple, Full])
    with pytest.raises(ValueError, match="unions must be"):
        Converter(unions="other")


@dataclass
class Cat:
    kind: Union[Literal["cat", "kitten"], str]
    n: int = 0


@dataclass
class Dog:
    kind: Union[Literal["dog"], str]
    n: int = 0


def test_open_literals_are_tags():
    converter = Converter()
    converter.check(Union[Cat, Dog])
    assert converter.structure({"kind": "dog"}, Union[Cat, Dog]) == Dog("dog")
    with pytest.raises(ValueError):
        converter.structure({"kind": "cow"}, Union[Cat, Dog])
    assert converter.structure({"kind": "lion"}, Cat) == Cat("lion")
    assert Converter(unions="best").structure({"kind": "cow"}, Union[Cat, Dog]) == Cat(
        "cow"
    )


# -- error bodies -------------------------------------------------------------


@dataclass
class Problem:
    code: int


@dataclass
class Clash:
    owner: str


class Things(Service, path="/things"):
    error_models = {"4XX": Simple}

    @POST(error_models={409: Clash, "default": Problem})
    def add(self) -> None: ...

    @GET()
    def all(self) -> None: ...


class Errors(Client):
    error_models = {404: Problem, "default": Problem}
    things = service(Things)

    @GET("/x")
    def get(self) -> None: ...


class AsyncErrors(AsyncClient):
    error_models = {404: Problem}

    @GET("/x")
    async def get(self) -> None: ...


def failure(call, mock, status, **body):
    mock.on("GET", "/x", status=status, **body)
    mock.on("GET", "/things", status=status, **body)
    mock.on("POST", "/things", status=status, **body)
    with pytest.raises(HTTPError) as caught:
        call()
    return caught.value


def test_typed_error_bodies(mock):
    api = Errors(BASE, transport=mock)
    error = failure(api.get, mock, 404, json={"code": 7})
    assert isinstance(error, NotFound) and error.body == Problem(7)
    assert failure(api.get, mock, 500, json={"code": 8}).body == Problem(8)
    error = failure(api.things.add, mock, 409, json={"owner": "Ana"})
    assert isinstance(error, Conflict) and error.body == Clash("Ana")
    # The most specific place decides, and there the most specific key.
    assert failure(
        api.things.add, mock, 404, json={"code": 1, "id": 2}
    ).body == Problem(1)
    assert failure(api.things.all, mock, 404, json={"code": 1, "id": 2}).body == Simple(
        2
    )
    assert failure(api.things.all, mock, 500, json={"code": 1}).body == Problem(1)
    # It never hides the error itself.
    assert failure(api.get, mock, 404, content=b"<html>").body is None
    assert failure(api.get, mock, 404, json={"other": 1}).body is None
    mock.on("GET", "/y", status=404, json={"code": 3})
    with pytest.raises(NotFound) as caught:
        api.request("GET", "/y")
    assert caught.value.body == Problem(3)


def test_typed_error_bodies_in_async_clients():
    mock = AsyncMockTransport()
    mock.on("GET", "/x", status=404, json={"code": 7})

    async def main():
        with pytest.raises(NotFound) as caught:
            await AsyncErrors(BASE, transport=mock).get()
        return caught.value.body

    assert asyncio.run(main()) == Problem(7)

    class Same(Client):
        error_models = {404: Clash}

        @GET("/x")
        def get(self) -> None: ...

    with pytest.raises(AssertionError, match="error_models"):
        assert_same_api(Same, AsyncErrors)


@pytest.mark.parametrize("key", [200, "5xx", "other", True])
def test_wrong_error_models(key):
    with pytest.raises(TypeError, match="error_models"):

        class Wrong(Client):
            @GET("/x", error_models={key: Problem})
            def get(self) -> None: ...

    with pytest.raises(TypeError, match="error_models"):

        class WrongClient(Client):
            error_models = {key: Problem}


def test_error_models_are_checked_early():
    with pytest.raises(TypeError, match="tell"):

        class Wrong(Client):
            @GET("/x", error_models={404: Union[Simple, Full]})
            def get(self) -> None: ...


# -- another server -----------------------------------------------------------


class Uploads(Client):
    base_url = BASE + "/v1"

    @POST("/files", base_url="https://upload.example.com/api")
    def upload(self) -> None: ...

    @GET("/files")
    def files(self) -> None: ...


def test_endpoint_on_another_server(mock):
    mock.on("POST", "/api/files").on("GET", "/v1/files").on("POST", "/files")
    api = Uploads(transport=mock, auth=BearerAuth("secret"))
    api.upload()
    sent = mock.requests[-1]
    assert sent.url == "https://upload.example.com/api/files"
    assert sent.headers["Authorization"] == "Bearer secret"
    api.files()
    assert mock.requests[-1].url == BASE + "/v1/files"
    # With another server for the client, nothing reaches the real one.
    Uploads("http://localhost:1234", transport=mock, auth=BearerAuth("secret")).upload()
    assert mock.requests[-1].url == "http://localhost:1234/files"


def test_credentials_do_not_follow_back_to_the_first_server(mock):
    mock.on("POST", "/api/files", status=303, headers={"Location": BASE + "/v1/files"})
    mock.on("GET", "/v1/files")
    Uploads(transport=mock, auth=BearerAuth("secret")).upload()
    assert "Authorization" not in mock.requests[-1].headers


@pytest.mark.parametrize(
    "url", ["/relative", "ftp://x.com", "https://u:p@x.com", "https://x.com/?a=1"]
)
def test_wrong_base_url_of_an_endpoint(url):
    with pytest.raises(TypeError, match="base_url"):

        class Wrong(Client):
            base_url = BASE

            @GET("/x", base_url=url)
            def get(self) -> None: ...


def test_base_url_of_an_endpoint_needs_one_in_the_client():
    with pytest.raises(TypeError, match="base_url"):

        class Wrong(Client):
            @GET("/x", base_url=BASE)
            def get(self) -> None: ...


# -- several credentials ------------------------------------------------------


def test_several_credentials(mock):
    mock.on("GET", "/x")
    auth = MultiAuth(ApiKeyAuth("X-Id", "i"), ApiKeyAuth("X-Secret", "s"))
    api = Errors(BASE, transport=mock, auth=auth)
    api.get()
    headers = mock.requests[-1].headers
    assert (headers["X-Id"], headers["X-Secret"]) == ("i", "s")
    request = mock.requests[-1]
    assert "'s'" not in repr(request)
    with pytest.raises(TypeError):
        MultiAuth()


def test_several_credentials_with_a_refreshed_token(mock):
    tokens = iter(["old", "new"])

    def answer(request):
        return MockResponse(
            200 if request.headers["Authorization"] == "Bearer new" else 401
        )

    mock.on("GET", "/x", answer)
    Errors(
        BASE,
        transport=mock,
        auth=MultiAuth(ApiKeyAuth("X-Id", "i"), RefreshingAuth(lambda: next(tokens))),
    ).get()
    assert len(mock.requests) == 2 and mock.requests[-1].headers["X-Id"] == "i"


def test_several_credentials_in_async_clients():
    async def token():
        return next(tokens)

    tokens = iter(["old", "new"])
    twin = AsyncMockTransport()
    twin.on(
        "GET",
        "/x",
        lambda r: MockResponse(
            200 if r.headers["Authorization"] == "Bearer new" else 401
        ),
    )
    auth = MultiAuth(RefreshingAuth(token), ApiKeyAuth("X-Id", "i"))
    asyncio.run(AsyncErrors(BASE, transport=twin, auth=auth).get())
    assert len(twin.requests) == 2 and twin.requests[-1].headers["X-Id"] == "i"
    with pytest.raises(TypeError, match="AsyncClient"):
        Errors(BASE, auth=auth)
    assert BasicAuth  # imported for the typing of the examples


class Signing:
    """Yields copies, unlike the classes of the library."""

    def flow(self, request):
        first = request.copy()
        first.headers["Sign"] = "1"
        response = yield first
        if response.status_code == 401:
            second = request.copy()
            second.headers["Sign"] = "2"
            yield second


@pytest.mark.parametrize("is_async", [False, True])
@pytest.mark.parametrize("last", [False, True])
def test_several_credentials_with_copies(last, is_async):
    """The other credentials stay, also if each round has a new request."""
    others = [ApiKeyAuth("X-Id", "i"), ApiKeyAuth("key", "q", location="query")]
    auth = MultiAuth(*others, Signing()) if last else MultiAuth(Signing(), *others)
    transport = AsyncMockTransport() if is_async else MockTransport()
    transport.on(
        "GET", "/x", lambda r: MockResponse(200 if r.headers["Sign"] == "2" else 401)
    )
    if is_async:
        asyncio.run(AsyncErrors(BASE, transport=transport, auth=auth).get())
    else:
        Errors(BASE, transport=transport, auth=auth).get()
    assert len(transport.requests) == 2
    for request in transport.requests:
        assert request.headers["X-Id"] == "i" and request.url.endswith("?key=q")
        assert "'i'" not in repr(request) and "key=q" not in repr(request)


# -- findings of a code review -------------------------------------------------


@dataclass
class First:
    x: int
    kind: Optional[Literal["a"]] = None


@dataclass
class Second:
    y: int
    kind: Optional[Literal["b"]] = None


def test_optional_tags_do_not_replace_required_keys():
    read = Converter().structure
    assert read({"x": 1}, Union[First, Second]) == First(1)
    assert read({"y": 1}, Union[First, Second]) == Second(1)
    assert read({"y": 1, "kind": "b"}, Union[First, Second]) == Second(1, "b")


@dataclass
class Order:
    number: int
    status: Union[Literal["open", "closed"], str]


@dataclass
class Refund:
    amount: int
    status: Union[Literal["pending", "failed"], str]


@pytest.mark.parametrize("unions", ["strict", "best"])
def test_open_tags_are_only_a_hint(unions):
    read = Converter(unions=unions).structure
    assert read({"amount": 5, "status": "closed"}, Union[Order, Refund]) == Refund(
        5, "closed"
    )
    assert read({"number": 5, "status": "new"}, Union[Order, Refund]) == Order(5, "new")
    with pytest.raises(StructureError, match="number: missing"):
        read({"status": "open"}, Union[Order, Refund])


@dataclass
class LateProblem:
    detail: Detail


class Late(Client):
    error_models = {"default": LateProblem}

    @GET("/x")
    def get(self) -> None: ...


@dataclass
class Detail:
    text: str


def test_error_model_that_needs_a_later_class(mock):
    mock.on("GET", "/x", status=400, json={"detail": {"text": "no"}})
    with pytest.raises(HTTPError) as caught:
        Late(BASE, transport=mock).get()
    assert caught.value.body == LateProblem(Detail("no"))

    class Broken(Client):
        error_models = {"default": Missing}

        @GET("/x")
        def get(self) -> None: ...

    with pytest.raises(TypeError, match="Nowhere"):
        Broken(BASE, transport=mock).get()


@dataclass
class Missing:
    detail: Nowhere  # noqa: F821


class Texts(AsyncClient):
    @POST("/x")
    async def add(self, value: Json[str]) -> Json[Optional[str]]: ...

    @GET("/x")
    def lines(self) -> AsyncStream[Json[bytes]]: ...


def test_json_marker_in_async_clients():
    twin = AsyncMockTransport()
    twin.on("POST", "/x", json=None)
    twin.on("GET", "/x", content=b'"aGk="\n')

    async def run():
        api = Texts(BASE, transport=twin)
        assert await api.add("a") is None
        async with api.lines() as stream:
            return [item async for item in stream]

    assert asyncio.run(run()) == [b"hi"]
    assert twin.requests[0].content == b'"a"'


@dataclass
class Branch:
    kind: Union[Literal["branch"], str]
    nodes: List[Union[Branch, Twig]]
    size: int


@dataclass
class Twig:
    kind: Union[Literal["twig"], str]
    nodes: List[Union[Branch, Twig]]
    name: str


@pytest.mark.parametrize(
    "options", [{}, {"unions": "best"}, {"unions": "best", "coerce": True}]
)
def test_nested_unions_do_not_multiply_the_work(options):
    """Each level used to be read several times, for wrong and for misleading data."""

    class Counting(Converter):
        reads = 0

        def _read_model(self, *args):
            self.reads += 1
            assert self.reads < 2000
            return super()._read_model(*args)

    def nest(leaf, **fields):
        for _ in range(40):
            leaf = {**fields, "nodes": [leaf]}
        return leaf

    wrong = nest({"kind": "twig", "nodes": [], "name": {}}, kind="branch", size=1)
    with pytest.raises(StructureError):
        Counting(**options).structure(wrong, Union[Branch, Twig])
    # The kind suggests the other model at every level.
    tree = Counting(**options).structure(
        nest({"kind": "twig", "nodes": [], "name": "n"}, kind="branch", name="n"),
        Union[Branch, Twig],
    )
    for _ in range(40):
        assert type(tree) is Twig
        tree = tree.nodes[0]


def test_shared_data_gives_separate_objects():
    data = {"kind": "new", "nodes": [], "name": "n"}
    one, two = Converter().structure([data, data], List[Union[Branch, Twig]])
    assert one == two and one is not two


class JsonTexts(Client):
    headers = {"Content-Type": "application/json"}

    @POST("/a")
    def text(
        self, value: Annotated[str, JsonBody(content_type="application/vnd.x+json")]
    ) -> None: ...

    @POST("/b")
    def model(
        self,
        value: Annotated[
            Dict[str, int], BodyParam(content_type="application/vnd.x+json")
        ],
    ) -> None: ...

    @GET("/c")
    def blob(self) -> Blob: ...

    @GET("/c")
    def blobs(self) -> Stream[Blob]: ...


Blob = NewType("Blob", Json[bytes])


def test_json_marker_keeps_its_type_and_works_behind_a_name(mock):
    api = JsonTexts(BASE, transport=mock)
    for request in (build_request(api.text, "a"), build_request(api.model, {"a": 1})):
        assert request.headers["Content-Type"] == "application/vnd.x+json"
    mock.on("GET", "/c", content=b'"aGk="\n')
    assert api.blob() == b"hi"
    with api.blobs() as stream:
        assert list(stream) == [b"hi"]


def test_late_error_models_with_threads(mock):
    mock.on("GET", "/x")
    for _ in range(20):

        class Shared(Client):
            error_models = {"default": LateProblem}

            @GET("/x")
            def get(self) -> None: ...

        Shared._unchecked.append(Shared)
        api = Shared(BASE, transport=mock)
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda _, call=api.get: call(), range(16)))
        assert not Shared._unchecked


@dataclass
class Number:
    id: int


@dataclass
class Text:
    id: str


def test_best_member_without_coercion_first():
    converter = Converter(coerce=True, unions="best")
    assert converter.structure({"id": "5"}, Union[Number, Text]) == Text("5")


class Forms(Client):
    base_url = BASE
    headers = {"X-Key": "secret"}

    @POST("/a", multipart=True)
    def text(
        self,
        *,
        name: Form[Optional[str]] = None,
        meta: Annotated[
            Any, FormParam(style="json", content_type="application/json")
        ] = None,
    ) -> None: ...

    @POST("/b", base_url="https://other.example.com", auth=None, headers={"X-Own": "1"})
    def other(self) -> None: ...

    @POST("/c")
    def mixed(
        self, *, value: Annotated[Any, FormParam(style="mixed")] = None
    ) -> None: ...


def test_multipart_without_files():
    request = build_request(Forms().text, name="é", meta={"a": 1})
    data = b"".join(request.content)
    assert request.headers["Content-Type"].startswith("multipart/form-data")
    assert 'name="name"\r\n\r\né\r\n'.encode() in data
    assert b'name="meta"\r\nContent-Type: application/json\r\n\r\n{"a":1}\r\n' in data
    assert build_request(Forms().text).content is None
    with pytest.raises(TypeError, match="multipart needs"):

        class Wrong(Client):
            @POST("/a", multipart=True)
            def get(self) -> None: ...


def test_mixed_style():
    def send(value):
        return build_request(Forms().mixed, value=value).content

    assert send("a b") == b"value=a+b"
    assert send([1, True]) == b"value=1&value=true"
    assert send([{"a": 1}]) == b"value=%5B%7B%22a%22%3A1%7D%5D"
    assert send(None) is None


def test_other_server_without_credentials():
    headers = build_request(Forms().other).headers
    assert headers["X-Own"] == "1" and "X-Key" not in headers
    # A client for a test server sends everything there.
    assert build_request(Forms("http://localhost").other).headers["X-Key"] == "secret"


# -- uploads ------------------------------------------------------------------


def test_upload_type(mock, tmp_path):
    class Files(Client):
        @POST("/x/{path}")
        def put(
            self,
            path: Annotated[str, PathParam(multi=True)],
            *,
            file: File[Upload],
            more: File[Optional[List[Upload]]] = None,
        ) -> None: ...

    mock.on("POST", "/x/a/b")
    path = tmp_path / "n.txt"
    path.write_bytes(b"text")
    Files(BASE, transport=mock).put("a/b", file=path, more=[b"1", b"2"])
    body = mock.requests[-1].content
    data = body if isinstance(body, bytes) else b"".join(body)
    assert data.count(b'name="more"') == 2 and b"text" in data
    assert UNSET is Unset.UNSET and MockTransport
