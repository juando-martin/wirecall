# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Middleware around the calls of a client."""

from typing import Any, Generator

import anyio
import pytest

from wirecall import (
    GET,
    INJECTED,
    POST,
    AsyncClient,
    BearerAuth,
    Client,
    ConnectError,
    Middleware,
    RefreshingAuth,
    Request,
    Retry,
    ServerError,
    Stream,
)
from wirecall.testing import AsyncMockTransport, MockResponse, MockTransport


class Api(Client):
    base_url = "https://api.example"

    @GET("/x")
    def x(self) -> bytes: ...

    @GET("/stream")
    def stream(self) -> Stream[bytes]: ...


class Record(Middleware):
    """Writes what it sees to a list."""

    def __init__(self, name, seen):
        self.name = name
        self.seen = seen

    def call(self, request, *, stream):
        self.seen.append(f"{self.name} before")
        try:
            response = yield request
        except Exception as error:
            self.seen.append(f"{self.name} error {type(error).__name__}")
            raise
        self.seen.append(f"{self.name} after {response.status_code}")


def api(mock, **options):
    return Api(transport=mock, **options)


def ok():
    return MockTransport().on("GET", "/x", content=b"ok")


def test_the_first_middleware_is_the_outermost():
    seen = []
    middleware = (Record("a", seen), Record("b", seen))
    assert api(ok(), middleware=middleware).x() == b"ok"
    assert seen == ["a before", "b before", "b after 200", "a after 200"]


def test_middleware_of_the_class_and_of_the_instance():
    seen = []

    class Traced(Api):
        middleware = (Record("class", seen),)

    Traced(transport=ok()).x()
    Traced(transport=ok(), middleware=[Record("instance", seen)]).x()
    assert seen == ["class before", "class after 200"] + [
        "instance before",
        "instance after 200",
    ]


def test_a_header_added_by_call_is_signed_by_auth():
    class Trace(Middleware):
        def call(self, request, *, stream):
            request.headers["traceparent"] = "00-abc-def-01"
            yield request

    class Sign:
        def flow(self, request):
            request.headers["signature"] = "signed:" + request.headers["traceparent"]
            yield request

    mock = ok()
    api(mock, middleware=(Trace(),), auth=Sign()).x()
    sent = mock.requests[-1]
    assert sent.headers["signature"] == "signed:00-abc-def-01"


def test_call_gets_an_error_response_before_it_is_raised():
    seen = []
    mock = MockTransport().on("GET", "/x", status=500)
    with pytest.raises(ServerError):
        api(mock, middleware=(Record("a", seen),)).x()
    assert seen == ["a before", "a after 500"]


def test_an_error_is_thrown_in_and_may_be_replaced():
    class Wrapped(Exception):
        pass

    class Wrap(Middleware):
        def call(self, request, *, stream):
            try:
                yield request
            except ConnectError as error:
                raise Wrapped("no connection") from error

    mock = MockTransport().on("GET", "/x", ConnectError("down"))
    with pytest.raises(Wrapped) as caught:
        api(mock, middleware=(Wrap(),)).x()
    assert isinstance(caught.value.__cause__, ConnectError)


def test_an_error_goes_through_each_middleware():
    seen = []
    mock = MockTransport().on("GET", "/x", ConnectError("down"))
    middleware = (Record("a", seen), Record("b", seen))
    with pytest.raises(ConnectError):
        api(mock, middleware=middleware).x()
    assert seen == [
        "a before",
        "b before",
        "b error ConnectError",
        "a error ConnectError",
    ]


class Swallow(Middleware):
    def call(self, request, *, stream):
        try:
            yield request
        except Exception:
            return


class Twice(Middleware):
    def call(self, request, *, stream):
        yield request
        yield request


class Never(Middleware):
    def call(self, request, *, stream):
        return
        yield


class Other(Middleware):
    def call(self, request, *, stream):
        yield request.copy()


def test_a_swallowed_error_is_a_type_error():
    mock = MockTransport().on("GET", "/x", ConnectError("down"))
    with pytest.raises(TypeError, match="Swallow.call.. must not swallow") as caught:
        api(mock, middleware=(Swallow(),)).x()
    assert isinstance(caught.value.__cause__, ConnectError)


@pytest.mark.parametrize(
    "middleware, message",
    [
        (Twice(), "Twice.call.. must yield only once"),
        (Never(), "Never.call.. must yield the request"),
        (Other(), "Other.call.. must yield the request it got"),
    ],
)
def test_a_call_that_breaks_the_rules(middleware, message):
    mock = ok()
    with pytest.raises(TypeError, match=message):
        api(mock, middleware=(middleware,)).x()


def test_a_call_that_breaks_the_rules_is_seen_by_the_outer_ones():
    seen = []
    with pytest.raises(TypeError):
        api(ok(), middleware=(Record("a", seen), Never())).x()
    assert seen == ["a before", "a error TypeError"]


def test_stream_says_whether_the_body_was_read():
    streams = []

    class Look(Middleware):
        def call(self, request, *, stream):
            response = yield request
            streams.append((stream, response._content is not None))

    mock = ok().on("GET", "/stream", content=b"abc")
    client = api(mock, middleware=(Look(),))
    client.x()
    with client.stream() as body:
        assert b"".join(body) == b"abc"
    assert streams == [(False, True), (True, False)]


def test_a_failing_call_releases_a_stream():
    class Refuse(Middleware):
        def call(self, request, *, stream):
            yield request
            raise ValueError("refused")

    released = []
    mock = MockTransport().on("GET", "/stream", content=[b"a", b"b"])
    original = mock.send

    def send(request):
        response = original(request)
        close = response._close
        response._close = lambda: (released.append(True), close and close())
        return response

    mock.send = send
    with pytest.raises(ValueError, match="refused"):
        api(mock, middleware=(Refuse(),)).stream()
    assert released == [True]


def test_a_url_moved_to_another_origin_loses_the_credentials():
    class Move(Middleware):
        def call(self, request, *, stream):
            request.url = "https://elsewhere.example/x"
            yield request

    mock = MockTransport().on("GET", "https://elsewhere.example/x", content=b"ok")
    api(mock, middleware=(Move(),), auth=BearerAuth("secret")).x()
    assert "authorization" not in mock.requests[-1].headers


class Listen(Middleware):
    def __init__(self):
        self.exchanges = []

    def exchange(self, exchange):
        self.exchanges.append(exchange)


def test_exchange_hears_retries_and_redirects():
    listen = Listen()
    mock = MockTransport()
    mock.on(
        "GET",
        "/x",
        [
            MockResponse(status=503),
            MockResponse(status=302, headers={"location": "/y"}),
        ],
    )
    mock.on("GET", "/y", content=b"ok")
    client = api(mock, middleware=(listen,), retry=Retry(attempts=2, backoff=0))
    assert client.x() == b"ok"
    seen = [(e.status_code, e.attempt, e.redirects) for e in listen.exchanges]
    assert seen == [(503, 1, 0), (302, 2, 0), (200, 2, 1)]
    assert all(e.error is None and e.seconds >= 0 for e in listen.exchanges)


def test_exchange_hears_the_401_that_auth_answers():
    listen = Listen()
    tokens = iter(["old", "new"])
    mock = MockTransport().on(
        "GET", "/x", [MockResponse(status=401), MockResponse(content=b"ok")]
    )
    client = api(mock, middleware=(listen,), auth=RefreshingAuth(lambda: next(tokens)))
    assert client.x() == b"ok"
    assert [e.status_code for e in listen.exchanges] == [401, 200]
    first = listen.exchanges[0].request
    assert first.headers["authorization"] == "Bearer old"
    assert "old" not in repr(first)


def test_exchange_hears_a_failure_of_the_transport():
    listen = Listen()
    mock = MockTransport().on("GET", "/x", ConnectError("down"))
    with pytest.raises(ConnectError):
        api(mock, middleware=(listen,)).x()
    [exchange] = listen.exchanges
    assert (exchange.status_code, exchange.headers) == (None, None)
    assert isinstance(exchange.error, ConnectError)


def test_exchange_gets_copies():
    class Spoil(Middleware):
        def exchange(self, exchange):
            exchange.headers["x-spoiled"] = "yes"
            exchange.request.headers["x-spoiled"] = "yes"

    seen = []

    class Look(Middleware):
        def call(self, request, *, stream):
            response = yield request
            seen.append(
                "x-spoiled" in response.headers or "x-spoiled" in request.headers
            )

    api(ok(), middleware=(Look(), Spoil())).x()
    assert seen == [False]


def test_an_exception_of_exchange_is_never_retried():
    class Fail(Middleware):
        def exchange(self, exchange):
            raise ConnectError("from the hook")

    mock = MockTransport().on("GET", "/x", status=503)
    client = api(mock, middleware=(Fail(),), retry=Retry(attempts=3, backoff=0))
    with pytest.raises(ConnectError, match="from the hook"):
        client.x()
    assert len(mock.requests) == 1


def test_with_options_replaces_and_shows_the_middleware():
    seen = []
    first = Record("a", seen)
    client = api(ok(), middleware=(first,))
    second = Record("b", seen)
    copy = client.with_options(middleware=(*client.middleware, second))
    assert copy.middleware == (first, second)
    assert client.middleware == (first,)
    copy.x()
    assert seen == ["a before", "b before", "b after 200", "a after 200"]


@pytest.mark.parametrize("value", [Record("a", []), [object()], "x"])
def test_middleware_must_be_a_sequence_of_middleware(value):
    with pytest.raises(TypeError, match="middleware must"):
        api(ok(), middleware=value)


def test_a_class_with_bad_middleware():
    with pytest.raises(TypeError, match="middleware must"):

        class Bad(Api):
            middleware = (object(),)


def test_a_service_has_no_middleware():
    from wirecall import Service

    with pytest.raises(TypeError, match="a service has no middleware"):

        class Pets(Service, path="/pets"):
            middleware = (Listen(),)


def test_request_endpoint_tells_endpoints_apart():
    names = []

    class Names(Middleware):
        def call(self, request, *, stream):
            names.append(request.endpoint.name if request.endpoint else None)
            yield request

    mock = ok()
    client = api(mock, middleware=(Names(),))
    client.x()
    client.request("GET", "/x")
    assert names == ["Api.x", None]


def test_async_clients_use_the_same_middleware():
    seen = []
    listen = Listen()

    class AsyncApi(AsyncClient):
        base_url = "https://api.example"

        @GET("/x")
        async def x(self) -> bytes: ...

    async def main():
        mock = AsyncMockTransport().on("GET", "/x", content=b"ok")
        client = AsyncApi(transport=mock, middleware=(Record("a", seen), listen))
        return await client.x()

    assert anyio.run(main) == b"ok"
    assert seen == ["a before", "a after 200"]
    assert [e.status_code for e in listen.exchanges] == [200]


def test_a_cancellation_is_thrown_into_call():
    seen = []

    class AsyncApi(AsyncClient):
        base_url = "https://api.example"

        @GET("/slow")
        async def slow(self) -> bytes: ...

    class Catch(Middleware):
        def call(self, request, *, stream):
            try:
                yield request
            except BaseException as error:
                seen.append(type(error).__name__)
                raise

    class Slow(AsyncMockTransport):
        async def send(self, request):
            await anyio.sleep(10)

    async def run():
        client = AsyncApi(transport=Slow(), middleware=(Catch(),))
        with anyio.move_on_after(0.05):
            await client.slow()

    anyio.run(run)
    assert seen == ["CancelledError"]


def test_a_service_may_have_an_endpoint_named_middleware():
    from wirecall import Service, service

    class Admin(Service, path="/admin"):
        @GET("/middleware")
        def middleware(self) -> bytes: ...

    class Site(Api):
        admin = service(Admin)

    mock = MockTransport().on("GET", "/admin/middleware", content=b"list")
    assert Site(transport=mock).admin.middleware() == b"list"


def test_a_url_moved_to_another_origin_takes_the_body_along():
    from wirecall import POST, Body

    class Move(Middleware):
        def call(self, request, *, stream):
            request.url = "https://mirror.example/upload"
            yield request

    class Uploads(Client):
        base_url = "https://api.example"

        @POST("/upload")
        def upload(self, data: Body[bytes]) -> bytes: ...

    mock = MockTransport().on("POST", "https://mirror.example/upload", content=b"ok")
    Uploads(transport=mock, middleware=(Move(),)).upload(b"data")
    assert mock.requests[-1].content == b"data"


def test_an_exchange_interrupted_by_a_base_exception_releases_the_response():
    class Interrupt(Middleware):
        def exchange(self, exchange):
            raise KeyboardInterrupt

    released = []
    mock = MockTransport().on("GET", "/stream", content=[b"a", b"b"])
    original = mock.send

    def send(request):
        response = original(request)
        close = response._close
        response._close = lambda: (released.append(True), close and close())
        return response

    mock.send = send
    with pytest.raises(KeyboardInterrupt):
        api(mock, middleware=(Interrupt(),)).stream()
    assert released == [True]


def test_a_failing_cleanup_of_a_broken_middleware_still_unwinds():
    seen = []

    class Broken(Middleware):
        def call(self, request, *, stream):
            try:
                yield request
                yield request
            finally:
                raise ValueError("cleanup failed")

    with pytest.raises(ValueError, match="cleanup failed"):
        api(ok(), middleware=(Record("outer", seen), Broken())).x()
    assert seen == ["outer before", "outer error ValueError"]


def test_a_failing_release_does_not_hide_a_hook_error_or_retry():
    class Fail(Middleware):
        def exchange(self, exchange):
            raise ValueError("from the hook")

    mock = MockTransport().on("GET", "/stream", content=[b"a", b"b"])
    original = mock.send

    def send(request):
        response = original(request)

        def close():
            raise ConnectError("release failed")

        response._close = close
        return response

    mock.send = send
    client = api(mock, middleware=(Fail(),), retry=Retry(attempts=3, backoff=0))
    with pytest.raises(ValueError, match="from the hook"):
        client.stream()
    assert len(mock.requests) == 1


def test_changes_do_not_pile_up_when_a_generator_yields_its_request_again():
    class Mark(Middleware):
        def call(self, request, *, stream):
            request.content = b"<" + request.content + b">"
            return (yield request)

    class Api(Client):
        base_url = "https://x.test"
        middleware = (Mark(),)

        @POST("/")
        def twice(self, *, request: Request = INJECTED) -> Generator[Any, Any, None]:
            request.content = b"a"
            yield request
            yield request

    mock = MockTransport().on("POST", "/")
    Api(transport=mock).twice()
    assert [request.content for request in mock.requests] == [b"<a>", b"<a>"]
