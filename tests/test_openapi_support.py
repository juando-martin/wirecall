# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""What generated clients need from the library."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Dict, List, Literal, Optional, Union

import pytest

from wirecall import (
    GET,
    POST,
    UNSET,
    ApiKeyAuth,
    AsyncClient,
    BasicAuth,
    BearerAuth,
    Client,
    Conflict,
    Converter,
    File,
    FormParam,
    HTTPError,
    MultiAuth,
    NotFound,
    PathParam,
    QueryParam,
    RefreshingAuth,
    Service,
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
    def deep(self, created: Annotated[Union[Range, int, None], QueryParam(style="deep")] = None) -> None: ...

    @GET("/x")
    def flat(self, filter_by: Annotated[Range, QueryParam(style="flat")]) -> None: ...

    @GET("/x")
    def json(self, filter_by: Annotated[Dict[str, Any], QueryParam(style="json")]) -> None: ...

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

    return parse_qsl(urlsplit(build_request(method, *args, **kwargs).url).query, keep_blank_values=True)


def form(method, *args, **kwargs):
    from urllib.parse import parse_qsl

    return parse_qsl(build_request(method, *args, **kwargs).content.decode(), keep_blank_values=True)


def test_styles_of_nested_values():
    api = Styles(BASE)
    assert query(api.deep, Range(5, 9)) == [("created[gte]", "5"), ("created[lt]", "9")]
    assert query(api.deep, 5) == [("created", "5")]
    assert query(api.deep) == query(api.deep, Range()) == []
    assert query(api.flat, Range(lt=3)) == [("lt", "3")]
    assert query(api.json, {"a": [1, None]}) == [("filterBy", '{"a":[1,null]}')]
    assert query(api.joined, [1, 2], [3, 4]) == [("a", "1|2"), ("b", "3 4")]
    sent = form(api.form, [Item("p", ["a", "b"], Range(1)), Item("q", [])], {"k y": "v"}, Range(2), [1, 2])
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
        def get(self, f: Annotated[Dict[str, Any], QueryParam(style="deep", secret=True)]) -> None: ...

    request = build_request(Api(BASE).get, {"a": {"b": None, "c": True}, "d": 1.5})
    assert request.url.endswith("?f%5Ba%5D%5Bb%5D=&f%5Ba%5D%5Bc%5D=true&f%5Bd%5D=1.5")
    assert "true" not in repr(request)


def test_wrong_styles():
    with pytest.raises(ValueError, match="style must be"):
        QueryParam(style="other")
    with pytest.raises(ValueError, match="style must be"):
        FormParam(style="other")
    with pytest.raises(TypeError, match="style"):

        class Plain(Client):
            @GET("/x")
            def get(self, f: Annotated[Range, QueryParam()]) -> None: ...

    class Flat(Client):
        @GET("/x")
        def get(self, f: Annotated[Dict[str, Any], QueryParam(style="flat")]) -> None: ...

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
    assert Converter(unions="best").structure({"kind": "cow"}, Union[Cat, Dog]) == Cat("cow")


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
    assert failure(api.things.add, mock, 404, json={"code": 1, "id": 2}).body == Problem(1)
    assert failure(api.things.all, mock, 404, json={"code": 1, "id": 2}).body == Simple(2)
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


@pytest.mark.parametrize("url", ["/relative", "ftp://x.com", "https://u:p@x.com", "https://x.com/?a=1"])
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
        return MockResponse(200 if request.headers["Authorization"] == "Bearer new" else 401)

    mock.on("GET", "/x", answer)
    Errors(BASE, transport=mock, auth=MultiAuth(ApiKeyAuth("X-Id", "i"), RefreshingAuth(lambda: next(tokens)))).get()
    assert len(mock.requests) == 2 and mock.requests[-1].headers["X-Id"] == "i"


def test_several_credentials_in_async_clients():
    async def token():
        return next(tokens)

    tokens = iter(["old", "new"])
    twin = AsyncMockTransport()
    twin.on("GET", "/x", lambda r: MockResponse(200 if r.headers["Authorization"] == "Bearer new" else 401))
    auth = MultiAuth(RefreshingAuth(token), ApiKeyAuth("X-Id", "i"))
    asyncio.run(AsyncErrors(BASE, transport=twin, auth=auth).get())
    assert len(twin.requests) == 2 and twin.requests[-1].headers["X-Id"] == "i"
    with pytest.raises(TypeError, match="AsyncClient"):
        Errors(BASE, auth=auth)
    assert BasicAuth  # imported for the typing of the examples


# -- uploads ------------------------------------------------------------------


def test_upload_type(mock, tmp_path):
    class Files(Client):
        @POST("/x/{path}")
        def put(self, path: Annotated[str, PathParam(multi=True)], *, file: File[Upload], more: File[Optional[List[Upload]]] = None) -> None: ...

    mock.on("POST", "/x/a/b")
    path = tmp_path / "n.txt"
    path.write_bytes(b"text")
    Files(BASE, transport=mock).put("a/b", file=path, more=[b"1", b"2"])
    body = mock.requests[-1].content
    data = body if isinstance(body, bytes) else b"".join(body)
    assert data.count(b'name="more"') == 2 and b"text" in data
    assert UNSET is Unset.UNSET and MockTransport
