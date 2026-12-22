# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Example responses of endpoints, which a mock transport gives without setup."""

import asyncio
from dataclasses import dataclass
from typing import Any, Generator, List, Optional

import pytest

from wirecall import (
    GET,
    HEAD,
    INJECTED,
    AsyncClient,
    AsyncService,
    Client,
    Converter,
    CursorPages,
    Headers,
    HTTPError,
    MockResponse,
    Paginated,
    Problem,
    Request,
    Response,
    Retry,
    Service,
    Stream,
    service,
)
from wirecall.testing import AsyncMockTransport, MockTransport, check_examples


@dataclass
class Pet:
    id: int
    name: str
    photo_urls: List[str]


@dataclass
class Missing:
    title: str


REX = {"id": 1, "name": "Rex", "photoUrls": []}
GONE = MockResponse(
    404,
    content=b'{"type": "https://api.example/gone", "title": "gone"}',
    headers={"Content-Type": "application/problem+json"},
)


class Pets(Service, path="/pet"):
    @GET("/{pet_id}", examples={200: REX, 404: GONE, 201: {**REX, "id": 2}})
    def get(self, pet_id: int) -> Pet: ...

    @GET("/plain")
    def plain(self) -> Pet: ...


class Gone(HTTPError):
    pass


class Store(Client):
    base_url = "https://api.example/v2"
    converter = Converter(
        field_name=lambda n: n.split("_")[0] + "Urls" if "_" in n else n
    )
    errors = {"https://api.example/gone": Gone}
    pets = service(Pets)


def test_without_examples_true_a_request_still_fails_the_test():
    with pytest.raises(AssertionError, match=r"MockTransport\(examples=True\)"):
        Store(transport=MockTransport()).pets.get(7)


def test_the_lowest_2xx_example_answers_with_wire_names():
    pet = Store(transport=MockTransport(examples=True)).pets.get(7)
    assert pet == Pet(1, "Rex", [])


def test_a_route_wins_over_an_example():
    mock = MockTransport(examples=True).on("GET", "/v2/pet/7", json={**REX, "id": 7})
    api = Store(transport=mock)
    assert api.pets.get(7).id == 7
    assert api.pets.get(8).id == 1


def test_use_example_picks_another_status():
    mock = MockTransport(examples=True)
    api = Store(transport=mock)
    mock.use_example(api.pets.get, 404)
    with pytest.raises(Gone) as caught:
        api.pets.get(7)
    assert caught.value.problem == Problem("https://api.example/gone", "gone")
    mock.use_example("GET /pet/{pet_id}", 201)
    assert api.pets.get(7).id == 2


def test_use_example_rejects_a_class_endpoint_and_unknown_statuses():
    mock = MockTransport(examples=True)
    api = Store(transport=mock)
    with pytest.raises(TypeError, match="of an instance"):
        mock.use_example(Pets.get, 404)
    with pytest.raises(KeyError, match="500"):
        mock.use_example(api.pets.get, 500)
    mock.use_example("GET /pet/{pet_id}", 500)
    with pytest.raises(AssertionError, match="no example with the status 500"):
        api.pets.get(7)


def test_the_examples_of_the_transport_win_over_the_decorator():
    table = {
        "GET /pet/{pet_id}": {200: {**REX, "name": "Max"}},
        "GET /pet/plain": {200: REX},
    }
    api = Store(transport=MockTransport(examples=table))
    assert api.pets.get(7).name == "Max"
    assert api.pets.plain().name == "Rex"


def test_an_endpoint_without_an_example_fails_the_test_and_says_so():
    with pytest.raises(AssertionError, match=r"GET /pet/plain has no 2xx example"):
        Store(transport=MockTransport(examples=True)).pets.plain()


def test_a_none_example_is_json_null():
    class Api(Client):
        base_url = "https://api.example"

        @GET("/maybe", examples={200: None})
        def maybe(self) -> Optional[Pet]: ...

    mock = MockTransport(examples=True)
    assert Api(transport=mock).maybe() is None


def test_an_undeclared_request_gets_no_example():
    api = Store(transport=MockTransport(examples=True))
    with pytest.raises(AssertionError, match="no route"):
        api.request("GET", "/pet/7")


def test_a_retry_gets_the_same_example():
    class Api(Client):
        base_url = "https://api.example"
        retry = Retry(attempts=3, backoff=0)

        @GET("/busy", examples={503: MockResponse(503)})
        def busy(self) -> None: ...

    mock = MockTransport(examples=True)
    api = Api(transport=mock)
    mock.use_example(api.busy, 503)
    with pytest.raises(HTTPError):
        api.busy()
    assert len(mock.requests) == 3


def test_a_redirect_gets_no_example():
    class Api(Client):
        base_url = "https://api.example"

        @GET("/old", examples={301: MockResponse(301, headers={"Location": "/new"})})
        def old(self) -> None: ...

    mock = MockTransport(examples=True)
    api = Api(transport=mock)
    mock.use_example(api.old, 301)
    with pytest.raises(AssertionError, match="only the first request"):
        api.old()


def test_a_paginated_example_gives_one_page_and_never_loops():
    page = {"data": [{"id": "a"}], "has_more": True}

    @dataclass
    class Item:
        id: str

    class Api(Client):
        base_url = "https://api.example"

        @GET(
            "/items",
            pagination=CursorPages(
                "after", next="data[-1].id", more="has_more", items="data"
            ),
            examples={200: page},
        )
        def items(self) -> Paginated[Item]: ...

    loop = iter(Api(transport=MockTransport(examples=True)).items())
    assert next(loop) == Item("a")
    with pytest.raises(AssertionError, match="only the first request"):
        next(loop)


def test_head_gets_the_headers_and_no_body():
    class Api(Client):
        base_url = "https://api.example"

        @HEAD("/x", examples={200: MockResponse(headers={"ETag": '"1"'}, content=b"x")})
        def x(self) -> Headers: ...

    assert Api(transport=MockTransport(examples=True)).x()["ETag"] == '"1"'


def test_a_stream_of_pieces():
    class Api(Client):
        base_url = "https://api.example"

        @GET("/lines", examples={200: MockResponse(content=[b"a\n", b"b\n"])})
        def lines(self) -> Stream[str]: ...

    with Api(transport=MockTransport(examples=True)).lines() as lines:
        assert "".join(lines) == "a\nb\n"


def test_async_clients_get_examples():
    class Pets2(AsyncService, path="/pet"):
        @GET("/{pet_id}", examples={200: REX})
        async def get(self, pet_id: int) -> Pet: ...

    class Api(AsyncClient):
        base_url = "https://api.example"
        converter = Store.converter
        pets = service(Pets2)

    async def main():
        mock = AsyncMockTransport(examples=True)
        api = Api(transport=mock)
        mock.use_example(api.pets.get, 200)
        return await api.pets.get(1)

    assert asyncio.run(main()) == Pet(1, "Rex", [])


@pytest.mark.parametrize(
    ("examples", "message"),
    [
        ([], "must map statuses"),
        ({"200": {}}, "is not a status"),
        ({True: {}}, "is not a status"),
        ({600: {}}, "from 100 to 599"),
        ({200: MockResponse(404)}, "has the status 404"),
        ({200: {"when": object()}}, "neither JSON data nor"),
        ({200: {1: "x"}}, "neither JSON data nor"),
    ],
)
def test_wrong_examples_are_rejected(examples, message):
    with pytest.raises(TypeError, match=message):

        class Api(Client):
            @GET("/x", examples=examples)
            def x(self) -> bytes: ...


def test_wrong_tables_are_rejected():
    with pytest.raises(TypeError, match="GET /x: examples"):
        MockTransport(examples={"GET /x": {"200": {}}})
    with pytest.raises(TypeError, match="True, False or a mapping"):
        MockTransport(examples=[])


def test_sending_ignores_examples():
    mock = MockTransport().on("GET", "/v2/pet/7", json={**REX, "id": 7})
    assert Store(transport=mock).pets.get(7).id == 7


def test_check_examples():
    @dataclass
    class Fault:
        code: int

    class Bad(Service, path="/bad"):
        @GET(examples={200: {"id": "x"}, 404: {"code": "x"}}, error_models={404: Fault})
        def get(self) -> Pet: ...

        @GET("/raw", examples={200: {"id": 1}})
        def raw(self) -> Response: ...

        @GET("/text", examples={200: MockResponse(content=b"hi")})
        def text(self) -> Pet: ...

    class Api(Store):
        bad = service(Bad)

    assert check_examples(Store) == []
    with pytest.raises(AssertionError) as caught:
        check_examples(Api, {"GET /nowhere": {200: {}}})
    text = str(caught.value)
    assert "GET /bad 200:" in text
    assert "GET /bad 404:" in text
    assert "GET /nowhere: no endpoint" in text

    class Fine(Store):
        bad = service(Bad)

    skipped = check_examples(Fine, {"GET /bad": {200: {**REX}, 404: {"code": 1}}})
    assert skipped == [
        "GET /bad/raw 200: the result is not read from JSON",
        "GET /bad/text 200: the example is not JSON",
    ]


def test_endpoint_key():
    from wirecall import endpoint_of

    api = Store()
    assert endpoint_of(api.pets.get).key == "GET /pet/{pet_id}"


def test_check_examples_makes_the_plans_of_late_models():
    class Late(Client):
        base_url = "https://api.example"

        @GET("/later", examples={200: {"name": 5}})
        def later(self) -> "Later": ...

    @dataclass
    class Later:
        name: str

    globals()["Later"] = Later
    try:
        with pytest.raises(AssertionError, match=r"GET /later 200: .*name"):
            check_examples(Late)
        with pytest.raises(AssertionError, match=r"GET /later 200"):
            check_examples(Late, {"GET /later": {200: {"name": 6}}})
    finally:
        del globals()["Later"]


def test_check_examples_checks_each_endpoint_of_one_key():
    @dataclass
    class A:
        a: str

    @dataclass
    class B:
        b: int

    class Api(Client):
        base_url = "https://api.example"

        @GET("/x", query={"kind": "a"}, examples={200: {"a": "x"}})
        def a(self) -> A: ...

        @GET("/x", query={"kind": "b"}, examples={200: {"b": "not an int"}})
        def b(self) -> B: ...

    with pytest.raises(AssertionError, match=r"GET /x 200: .*\.b"):
        check_examples(Api)


def test_only_the_first_request_of_a_generator_gets_an_example():
    class Jobs(Client):
        base_url = "https://x.test"

        @GET("/job", examples={200: {"done": False}})
        def wait(self, *, request: Request = INJECTED) -> Generator[Any, Any, None]:
            while not (yield request).json()["done"]:
                pass

    mock = MockTransport(examples=True)
    with pytest.raises(AssertionError, match="only the first request"):
        Jobs(transport=mock).wait()
    assert len(mock.requests) <= 2
