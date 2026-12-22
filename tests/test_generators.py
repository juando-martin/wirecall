# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Generator endpoints: what they see, and what they clean up."""

from dataclasses import dataclass
from typing import Dict, Generator, Optional

import pytest

from wirecall import (
    GET,
    INJECTED,
    POST,
    Body,
    BodyNotReplayable,
    Client,
    ConnectError,
    DeadlineExceeded,
    HTTPError,
    NotFound,
    Request,
    Response,
    Stream,
    endpoint_of,
)
from wirecall.testing import MockResponse


@dataclass
class Pet:
    id: int


class Api(Client):
    @GET("/pets/{pet_id}")
    def find(
        self, pet_id: int, *, request: Request = INJECTED
    ) -> Generator[Request, Response, Optional[Pet]]:
        """Find a pet."""
        response = yield request
        if response.status_code == 404:
            return None
        return response.parse(Pet)

    @GET("/inventory")
    def inventory(
        self, *, request: Request = INJECTED
    ) -> Generator[Request, Response, Dict[str, int]]:
        request.headers["X-Trace-Id"] = "t1"
        request.set_query("a b", "c&d")
        return (yield request).parse(Dict[str, int])

    @GET("/report", deadline=300)
    def report(
        self, *, request: Request = INJECTED
    ) -> Generator[Request, Response, Pet]:
        response = yield request
        while response.status_code == 202:
            response.wait(default=1)
            response = yield request
        return response.parse(Pet)

    @GET("/cached")
    def cached(
        self, *, request: Request = INJECTED
    ) -> Generator[Request, Response, str]:
        return "from the cache"
        yield request

    @GET("/raw")
    def raw(self, *, request: Request = INJECTED) -> Generator[Request, Response, Pet]:
        return (yield request)

    @GET("/fallback")
    def fallback(
        self, *, request: Request = INJECTED
    ) -> Generator[Request, Response, Pet]:
        try:
            response = yield request
        except ConnectError:
            request.url = request.url.replace("/fallback", "/mirror")
            response = yield request
        return response.parse(Pet)

    @GET("/items")
    def items(
        self, *, request: Request = INJECTED
    ) -> Generator[Request, Response, Stream[Pet]]:
        return (yield request).parse(Stream[Pet])

    @POST("/twice")
    def twice(
        self, data: Body[Generator[bytes, None, None]], *, request: Request = INJECTED
    ) -> Generator[Request, Response, None]:
        yield request
        yield request

    @POST("/upload", follow_redirects=False)
    def upload(
        self, data: Body[bytes], *, request: Request = INJECTED
    ) -> Generator[Request, Response, Pet]:
        return (yield request).parse(Pet)

    @GET("/wrong")
    def wrong(
        self, *, request: Request = INJECTED
    ) -> Generator[Request, Response, None]:
        yield "a string"

    @GET("/own")
    def own(
        self, *, request: Request = INJECTED
    ) -> Generator[Request, Response, bytes]:
        return (yield Request("GET", "http://api/other")).parse(bytes)


@pytest.fixture
def api(mock):
    return Api("http://api", transport=mock)


def test_sees_the_response_before_the_check(api, mock):
    mock.on("GET", "/pets/1", json={"id": 1}).on("GET", "/pets/2", status=404).on(
        "GET", "/pets/3", status=500
    )
    assert api.find(1) == Pet(1)
    assert api.find(pet_id=2) is None
    with pytest.raises(HTTPError):
        api.find(3)


def test_changes_the_request(api, mock):
    mock.on("GET", "/inventory", json={"sold": 3})
    assert api.inventory() == {"sold": 3}
    assert mock.requests[0].headers["x-trace-id"] == "t1"
    assert mock.requests[0].url == "http://api/inventory?a%20b=c%26d"


def test_polls(api, mock, clock):
    wait = MockResponse(202, headers={"Retry-After": "7"})
    mock.on("GET", "/report", [wait, MockResponse(202), MockResponse(json={"id": 5})])
    assert api.report() == Pet(5)
    assert clock.sleeps == [7, 1]


def test_wait_respects_the_deadline(api, mock, clock):
    mock.on("GET", "/report", status=202, headers={"Retry-After": "86400"})
    with pytest.raises(DeadlineExceeded):
        api.report()
    assert clock.sleeps == []


def test_deadline_ends_the_loop(api, mock, clock):
    mock.on("GET", "/report", status=202, headers={"Retry-After": "40"})
    with pytest.raises(DeadlineExceeded):
        api.report()
    assert sum(clock.sleeps) <= 300


def test_can_skip_the_call(api, mock):
    assert api.cached() == "from the cache"
    assert mock.requests == []


def test_returning_the_response_is_an_error(api, mock):
    mock.on("GET", "/raw", json={})
    with pytest.raises(TypeError, match="parse"):
        api.raw()


def test_transport_errors_arrive_at_the_yield(api, mock):
    mock.on("GET", "/fallback", ConnectError("down")).on(
        "GET", "/mirror", json={"id": 2}
    )
    assert api.fallback() == Pet(2)


def test_uncaught_transport_error_reaches_the_caller(api, mock):
    mock.on("GET", "/pets/1", ConnectError("down"))
    with pytest.raises(ConnectError):
        api.find(1)


def test_stream_outlives_the_generator(api, mock):
    mock.on("GET", "/items", content=[b'{"id": 1}\n{"id"', b": 2}\n"])
    with api.items() as items:
        assert list(items) == [Pet(1), Pet(2)]


def test_body_that_cannot_be_sent_twice(api, mock):
    mock.on("POST", "/twice")
    with pytest.raises(BodyNotReplayable):
        api.twice(piece for piece in [b"a"])


def test_unfollowed_redirect_is_not_a_result(api, mock):
    mock.on(
        "POST",
        "/upload",
        status=302,
        headers={"Location": "/elsewhere"},
        json={"id": 1},
    )
    with pytest.raises(HTTPError) as caught:
        api.upload(b"x")
    assert caught.value.status_code == 302


def test_must_yield_a_request(api):
    with pytest.raises(TypeError, match="must yield a Request"):
        api.wrong()


def test_own_request(api, mock):
    mock.on("GET", "/other", content=b"ok")
    assert api.own() == b"ok"
    assert mock.requests[0].endpoint.name == "Api.own"


def test_request_cannot_be_passed(api):
    with pytest.raises(TypeError, match="request"):
        api.find(1, request=Request("GET", "http://api/"))


def test_check_false_reads_an_error_body(api, mock):
    mock.on("GET", "/pets/1", status=404, json={"id": 8})

    class Other(Client):
        @GET("/pets/1")
        def get(
            self, *, request: Request = INJECTED
        ) -> Generator[Request, Response, Pet]:
            return (yield request).parse(Pet, check=False)

    assert Other("http://api", transport=mock).get() == Pet(8)


def test_callers_see_the_result_type():
    import inspect

    signature = inspect.signature(Api.find)
    assert list(signature.parameters) == ["self", "pet_id"]
    assert signature.return_annotation == Optional[Pet]
    assert Api.find.__annotations__["return"] == Optional[Pet]
    assert "request" in endpoint_of(Api.find).signature.parameters
    assert Api.find.__doc__ == "Find a pet."


def test_responses_are_closed(mock):
    closed = []

    class Watching:
        def send(self, request):
            number = len(closed) + 1
            return Response(
                202 if number < 3 else 200,
                {},
                iter([b"{}"]),
                request=request,
                close=lambda: closed.append(number),
            )

        def close(self):
            pass

    class Poll(Client):
        @GET("/x")
        def get(
            self, *, request: Request = INJECTED
        ) -> Generator[Request, Response, None]:
            while (yield request).status_code == 202:
                pass

    Poll("http://api", transport=Watching()).get()
    assert closed == [1, 2, 3]


def test_not_found_inside_except():
    class Api2(Client):
        @GET("/x")
        def get(
            self, *, request: Request = INJECTED
        ) -> Generator[Request, Response, str]:
            try:
                (yield request).raise_for_status()
            except NotFound:
                return "missing"
            return "there"

    from wirecall.testing import MockTransport

    assert (
        Api2("http://api", transport=MockTransport().on("GET", "/x", status=404)).get()
        == "missing"
    )
