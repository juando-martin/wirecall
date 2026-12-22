# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Authentication, redirects, retries, errors, settings and redaction."""

import logging
import threading
from typing import Annotated, Generator, Iterator, Optional

import pytest
from forms import blocking_client

from wirecall import (
    DELETE,
    GET,
    INJECTED,
    POST,
    PUT,
    ApiKeyAuth,
    BasicAuth,
    BearerAuth,
    Body,
    BodyNotReplayable,
    Client,
    ConnectError,
    ConnectTimeout,
    DeadlineExceeded,
    Header,
    HeaderParam,
    Headers,
    HTTPError,
    Lines,
    Middleware,
    NotFound,
    PoolTimeout,
    QueryParam,
    RedirectError,
    RefreshingAuth,
    Request,
    RequestTimeout,
    Response,
    Retry,
    ServerError,
    Service,
    TooManyRequests,
    TransportError,
    Unauthorized,
    WirecallError,
    build_request,
    service,
)
from wirecall.testing import MockResponse, MockTransport


def to(url, status=302):
    return MockResponse(status, headers={"Location": url})


OK = MockResponse(content=b"ok")


class Things(Service, path="/things"):
    headers = {"X-Level": "service", "X-Service": "1", "X-Drop": None}
    timeout = 7

    @GET()
    def get(self) -> bytes: ...

    @GET("/fast", timeout=(1, 2), headers={"x-level": "decorator"})
    def fast(self) -> bytes: ...

    @GET("/never", retry=None, auth=None)
    def never(self) -> bytes: ...


class Api(Client):
    headers = {"X-Level": "class", "X-Class": "1"}
    things = service(Things)

    @GET("/x")
    def get(self) -> bytes: ...

    @GET("/x")
    def lines(self) -> Lines: ...

    @GET("/secret")
    def secret(
        self,
        pin: Annotated[str, QueryParam(secret=True)],
        x_pass: Annotated[str, HeaderParam(secret=True)],
    ) -> bytes: ...

    @GET("/login", auth=None)
    def login(self) -> str: ...

    @POST("/x")
    def post(self, data: Body[bytes]) -> bytes: ...

    @POST("/x")
    def stream_up(self, data: Body[Iterator[bytes]]) -> bytes: ...

    @POST("/x", resend_body_to={"https://uploads.example.com"})
    def upload(self, data: Body[bytes]) -> bytes: ...

    @POST("/x", idempotency_key=True)
    def keyed(
        self,
        data: Body[bytes],
        key: Annotated[Optional[str], HeaderParam("Idempotency-Key")] = None,
    ) -> bytes: ...

    @POST("/x", idempotent=True)
    def search(self, data: Body[bytes]) -> bytes: ...

    @PUT("/x")
    def put(self, data: Body[bytes]) -> bytes: ...

    @DELETE("/x")
    def delete(self) -> None: ...


BASE = "https://api.example.com"


SYNC_ONLY = {
    "test_only_one_thread_refreshes": "each event loop fetches its own token",
    "test_cut_off_body_is_retried_unless_streamed": "a stream needs `async with`",
    "test_with_options_leaves_the_original_alone": "compares the objects themselves",
    "test_shared_between_threads": "an async client belongs to one event loop",
}
form = "sync"


def pytest_generate_tests(metafunc):
    """Run each test that uses `make` with both kinds of client."""
    if "make" in metafunc.function.__code__.co_names:
        both = (
            ["sync"] if metafunc.function.__name__ in SYNC_ONLY else ["sync", "async"]
        )
        metafunc.parametrize("client_form", both, indirect=True)


@pytest.fixture(autouse=True)
def client_form(request, monkeypatch):
    monkeypatch.setitem(globals(), "form", getattr(request, "param", "sync"))


def make(mock, **options):
    if form == "async":
        return blocking_client(Api, BASE, transport=mock, **options)
    return Api(BASE, transport=mock, **options)


# -- authentication -----------------------------------------------------------


def test_auth_kinds(mock):
    mock.on("GET", "/x", OK)
    make(mock, auth=BearerAuth("t")).get()
    make(mock, auth=BearerAuth(lambda: "u")).get()
    make(mock, auth=BasicAuth("user", "pw")).get()
    make(mock, auth=ApiKeyAuth("X-Key", "k")).get()
    make(mock, auth=ApiKeyAuth("key", "k&", location="query")).get()
    sent = [r.headers.get("Authorization") for r in mock.requests]
    assert sent == ["Bearer t", "Bearer u", "Basic dXNlcjpwdw==", None, None]
    assert mock.requests[3].headers["X-Key"] == "k"
    assert mock.requests[4].url == f"{BASE}/x?key=k%26"


def test_base_url_login(mock):
    mock.on("GET", "/x", OK).on("GET", "/login", OK)
    api = Api("https://user:p%40w@api.example.com", transport=mock)
    api.get(), api.login()
    assert mock.requests[0].headers["Authorization"] == "Basic dXNlcjpwQHc="
    assert "Authorization" not in mock.requests[1].headers
    assert "user" not in repr(api)


def test_auth_none_always_holds(mock):
    mock.on("GET", "/login", OK)
    make(mock).with_options(auth=BearerAuth("t")).login()
    assert "Authorization" not in mock.requests[0].headers


def test_refreshing_auth(mock):
    tokens = iter(["old", "new"])
    auth = RefreshingAuth(lambda: next(tokens))
    mock.on(
        "GET",
        "/x",
        lambda r: (
            OK if r.headers["Authorization"] == "Bearer new" else MockResponse(401)
        ),
    )
    api = make(mock, auth=auth)
    assert api.get() == b"ok" and api.get() == b"ok"
    assert len(mock.requests) == 3


def test_refreshing_auth_gives_up_after_one_refresh(mock):
    mock.on("GET", "/x", status=401)
    with pytest.raises(Unauthorized):
        make(mock, auth=RefreshingAuth(lambda: "t")).get()
    assert len(mock.requests) == 2


def test_refresh_with_a_body_that_cannot_be_replayed(mock):
    mock.on("POST", "/x", status=401)
    with pytest.raises(Unauthorized):
        make(mock, auth=RefreshingAuth(lambda: "t")).stream_up(iter([b"a"]))
    assert len(mock.requests) == 1


def test_refresh_through_the_same_client(mock):
    mock.on("GET", "/login", content=b"tok").on("GET", "/x", OK)
    api = make(mock)
    api.auth = RefreshingAuth(api.login)
    assert api.get() == b"ok"
    assert mock.requests[-1].headers["Authorization"] == "Bearer tok"
    api.auth = RefreshingAuth(lambda: api.get().decode())
    with pytest.raises(WirecallError, match="auth=None"):
        api.get()


def test_only_one_thread_refreshes(mock):
    calls = []
    barrier = threading.Barrier(8)

    def fetch():
        calls.append(1)
        return f"t{len(calls)}"

    mock.on(
        "GET",
        "/x",
        lambda r: (
            MockResponse(401) if r.headers["Authorization"] == "Bearer t1" else OK
        ),
    )
    api = make(mock, auth=RefreshingAuth(fetch))
    results = []

    def work():
        barrier.wait()
        results.append(api.get())

    threads = [threading.Thread(target=work) for _ in range(8)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert results == [b"ok"] * 8 and len(calls) == 2


def test_waiting_for_a_refresh_respects_the_deadline(mock):
    started, release = threading.Event(), threading.Event()

    def slow():
        started.set()
        release.wait(5)
        return "t"

    mock.on("GET", "/x", OK)
    auth = RefreshingAuth(slow)
    thread = threading.Thread(target=make(mock, auth=auth).get)
    thread.start()
    started.wait(5)
    with pytest.raises(DeadlineExceeded, match="fetching a token"):
        make(mock, auth=auth, deadline=0.05).get()
    release.set()
    thread.join()


def test_generators_never_see_credentials(mock):
    seen = []

    class G(Client):
        @GET("/x")
        def get(
            self, *, request: Request = INJECTED
        ) -> Generator[Request, Response, None]:
            response = yield request
            seen.append("authorization" in request.headers)
            seen.append("S3CRET" in repr(response.request))

    mock.on("GET", "/x", OK)
    G(BASE, transport=mock, auth=BearerAuth("S3CRET")).get()
    assert seen == [False, False]
    assert mock.requests[0].headers["Authorization"] == "Bearer S3CRET"


# -- redirects ----------------------------------------------------------------


def test_same_origin_redirect_runs_auth_again(mock):
    mock.on("GET", "/x", to("/y?a=1#frag")).on("GET", "/y", OK)
    assert make(mock, auth=BearerAuth("t")).get() == b"ok"
    last = mock.requests[-1]
    assert last.url == f"{BASE}/y?a=1" and last.headers["Authorization"] == "Bearer t"
    assert last.headers["X-Class"] == "1"


def test_other_origin_gets_only_safe_headers(mock):
    class Download(Client):
        @GET("/x", headers={"Range": "bytes=5-", "If-Range": "e", "X-Api-Key": "k"})
        def get(self) -> bytes: ...

    mock.on("GET", f"{BASE}/x", to("https://user:pw@cdn.example.com/f")).on(
        "GET", "https://cdn.example.com/f", OK
    )
    Download(BASE, transport=mock, auth=BearerAuth("t")).get()
    headers = mock.requests[-1].headers
    assert sorted(name.lower() for name in headers) == [
        "accept",
        "if-range",
        "range",
        "user-agent",
    ]
    assert mock.requests[-1].url == "https://cdn.example.com/f"


@pytest.mark.parametrize(
    "status, method, expected",
    [
        (301, "POST", "GET"),
        (302, "POST", "GET"),
        (303, "PUT", "GET"),
        (307, "POST", "POST"),
        (308, "PUT", "PUT"),
        (302, "PUT", "PUT"),
    ],
)
def test_method_after_a_redirect(mock, status, method, expected):
    mock.on(method, "/x", to("/y", status)).on(expected, "/y", OK)
    api = make(mock)
    (api.post if method == "POST" else api.put)(b"data")
    last = mock.requests[-1]
    assert last.method == expected
    assert last.content == (None if expected == "GET" else b"data")
    assert ("Content-Type" in last.headers) == (expected != "GET")


def test_body_is_not_sent_to_another_origin(mock):
    mock.on("POST", "/x", to("https://evil.example.com/x", 307)).on(
        "POST", "https://uploads.example.com/u", OK
    )
    with pytest.raises(
        RedirectError, match="evil.example.com.*resend_body_to"
    ) as caught:
        make(mock).upload(b"data")
    assert caught.value.response.status_code == 307
    mock.on("POST", "/x", to("https://uploads.example.com/u", 307))
    assert make(mock, auth=BearerAuth("t")).upload(b"data") == b"ok"
    assert (
        mock.requests[-1].content == b"data"
        and "Authorization" not in mock.requests[-1].headers
    )
    with pytest.raises(RedirectError):
        make(mock).post(b"data")
    assert (
        make(mock, resend_body_to=lambda url: "uploads" in url).post(b"data") == b"ok"
    )


def test_https_to_http_is_blocked(mock):
    mock.on("GET", "/x", to("http://api.example.com/x"))
    with pytest.raises(RedirectError, match="HTTPS"):
        make(mock).get()


def test_too_many_redirects(mock):
    mock.on("GET", "/x", to("/x"))
    with pytest.raises(RedirectError, match="more than 10"):
        make(mock).get()
    assert len(mock.requests) == 11


def test_redirect_to_nonsense(mock):
    for target in ("ftp://h/x", "mailto:a@b"):
        mock.on("GET", "/x", to(target))
        with pytest.raises(RedirectError, match="no valid HTTP URL"):
            make(mock).get()


def test_redirect_needs_a_replayable_body(mock):
    mock.on("POST", "/x", to("/y", 307))
    with pytest.raises(BodyNotReplayable):
        make(mock).stream_up(iter([b"a"]))


def test_unfollowed_redirect_is_an_error(mock):
    mock.on("GET", "/x", status=304)
    with pytest.raises(HTTPError) as caught:
        make(mock).get()
    assert caught.value.status_code == 304


def test_absolute_url(mock):
    mock.on("GET", "https://other.example.com/a", OK).on("GET", "/next", OK)
    api = make(mock, auth=BearerAuth("t"))
    api.request("GET", "https://other.example.com/a", headers={"X-Mine": "1"})
    assert (
        "Authorization" not in mock.requests[0].headers
        and "X-Class" not in mock.requests[0].headers
    )
    assert mock.requests[0].headers["X-Mine"] == "1"
    response = api.request("GET", f"{BASE}/next?p=2", returns=Response)
    assert mock.requests[1].headers["Authorization"] == "Bearer t"
    assert response.resolve("/v2/pet?page=2") == f"{BASE}/v2/pet?page=2"


# -- retries ------------------------------------------------------------------

THREE = Retry(attempts=3)


def test_retries_idempotent_requests(mock, clock):
    mock.on("GET", "/x", [MockResponse(503), RequestTimeout("slow"), OK])
    assert make(mock, retry=THREE).get() == b"ok"
    assert len(clock.sleeps) == 2 and clock.sleeps[0] <= 0.5 and clock.sleeps[1] <= 1


def test_no_retries_by_default(mock):
    mock.on("GET", "/x", [MockResponse(503), OK])
    with pytest.raises(ServerError):
        make(mock).get()


def test_gives_up_with_the_last_failure(mock, clock):
    mock.on("GET", "/x", status=503)
    with pytest.raises(ServerError):
        make(mock, retry=THREE).get()
    assert len(mock.requests) == 3


def test_post_is_not_repeated(mock, clock):
    for failure in (MockResponse(503), RequestTimeout("slow"), TransportError("cut")):
        mock.on("POST", "/x", [failure, OK])
        with pytest.raises((HTTPError, TransportError)):
            make(mock, retry=THREE).post(b"a")


@pytest.mark.parametrize("failure", [ConnectError("refused"), ConnectTimeout("slow")])
def test_post_that_was_never_sent_is_retried(mock, clock, failure):
    mock.on("POST", "/x", [failure, OK])
    assert make(mock, retry=THREE).post(b"a") == b"ok"


def test_post_is_not_repeated_when_the_redirect_fails(mock, clock):
    mock.on("POST", "/x", to("/y", 303)).on("GET", "/y", ConnectError("refused"))
    with pytest.raises(ConnectError):
        make(mock, retry=THREE).post(b"a")
    assert [r.method for r in mock.requests] == ["POST", "GET"]


def test_ways_to_retry_a_post(mock, clock):
    api = make(mock, retry=THREE)
    for call in (api.search, api.keyed, make(mock, retry=Retry(unsafe=True)).post):
        mock.on("POST", "/x", [MockResponse(503), OK])
        assert call(b"a") == b"ok"


class Changing(Client):
    """Endpoints that send another request than the one they declare."""

    @GET("/x")
    def new(
        self, method: str, *, request: Request = INJECTED
    ) -> Generator[Request, Response, bytes]:
        return (yield Request(method, "http://api.test/x")).parse(bytes)

    @GET("/x")
    def edited(
        self, method: str, *, request: Request = INJECTED
    ) -> Generator[Request, Response, bytes]:
        request.method = method
        return (yield request).parse(bytes)

    @POST("/x", idempotency_key=True)
    def keyed(
        self, method: str, *, request: Request = INJECTED
    ) -> Generator[Request, Response, bytes]:
        return (yield Request(method, "http://api.test/x")).parse(bytes)

    @POST("/x")
    def posted(
        self, method: str, *, request: Request = INJECTED
    ) -> Generator[Request, Response, bytes]:
        return (yield Request(method, "http://api.test/x")).parse(bytes)

    @POST("/x", idempotency_key=True)
    def kept(
        self, method: str, *, request: Request = INJECTED
    ) -> Generator[Request, Response, bytes]:
        request.method = method
        return (yield request).parse(bytes)


@pytest.mark.parametrize("name", ["new", "edited", "keyed"])
@pytest.mark.parametrize("failure", [MockResponse(503), RequestTimeout("slow")])
def test_a_generator_that_sends_a_post_does_not_repeat_it(mock, clock, name, failure):
    mock.on("POST", "/x", [failure, OK])
    api = Changing("http://api.test", transport=mock, retry=THREE)
    with pytest.raises((ServerError, RequestTimeout)):
        getattr(api, name)("POST")
    assert [r.method for r in mock.requests] == ["POST"]


@pytest.mark.parametrize(
    "name, method",
    [
        ("new", "PUT"),
        ("edited", "DELETE"),
        ("kept", "PATCH"),
        ("posted", "GET"),
        ("keyed", "GET"),
    ],
)
def test_a_generator_repeats_what_is_safe(mock, clock, name, method):
    mock.on(method, "/x", [MockResponse(503), OK])
    api = Changing("http://api.test", transport=mock, retry=THREE)
    assert getattr(api, name)(method) == b"ok" and len(mock.requests) == 2


def test_a_middleware_that_makes_a_post_does_not_repeat_it(mock, clock):
    class Override(Middleware):
        def call(self, request, *, stream):
            request.method = "POST"
            yield request

    mock.on("POST", "/x", [MockResponse(503), OK])
    api = make(mock, retry=THREE, middleware=[Override()])
    with pytest.raises(ServerError):
        api.get()
    with pytest.raises(ServerError):
        mock.on("POST", "/x", [MockResponse(503), OK])
        api.send(Request("GET", "http://api.test/x"), stream=False).raise_for_status()
    assert len(mock.requests) == 2


def test_idempotency_key(mock, clock):
    mock.on("POST", "/x", [MockResponse(503), OK])
    api = make(mock, retry=THREE)
    api.keyed(b"a"), api.keyed(b"a"), api.keyed(b"a", key="mine")
    keys = [r.headers["Idempotency-Key"] for r in mock.requests]
    assert keys[0] == keys[1] != keys[2] and keys[3] == "mine"


def test_what_is_never_retried(mock, clock):
    mock.on("GET", "/x", PoolTimeout("full"))
    with pytest.raises(PoolTimeout):
        make(mock, retry=THREE).get()
    assert len(mock.requests) == 1
    mock.on("POST", "/x", ConnectError("no"))
    with pytest.raises(ConnectError):
        make(mock, retry=THREE).stream_up(iter([b"a"]))
    assert len(mock.requests) == 2


def test_retry_none_on_an_endpoint_always_holds(mock, clock):
    mock.on("GET", "/things/never", status=503)
    with pytest.raises(ServerError):
        make(mock).with_options(retry=THREE).things.never()
    assert len(mock.requests) == 1


def test_retry_after(mock, clock):
    mock.on("GET", "/x", [MockResponse(429, headers={"Retry-After": "20"}), OK])
    assert make(mock, retry=THREE).get() == b"ok" and clock.sleeps == [20]
    mock.on("GET", "/x", [MockResponse(429, headers={"Retry-After": "31"}), OK])
    with pytest.raises(TooManyRequests):
        make(mock, retry=THREE).get()
    mock.on("GET", "/x", [MockResponse(429, headers={"Retry-After": "20"}), OK])
    with pytest.raises(TooManyRequests):
        make(mock, retry=THREE, deadline=10).get()


def test_retry_after_dates(clock):
    import email.utils

    def seconds(value, default=1.0):
        return Response(429, {"Retry-After": value}).retry_after(default)

    assert seconds(email.utils.formatdate(clock.time() + 60, usegmt=True)) == 60
    assert seconds(email.utils.formatdate(clock.time() - 60, usegmt=True)) == 0
    assert [seconds(v) for v in ("", "soon", "-5", "²")] == [1, 1, 1, 1]


def test_cut_off_body_is_retried_unless_streamed(mock, clock):
    cut = MockResponse(content=[b"par", TransportError("cut off")])
    mock.on("GET", "/x", [cut, OK])
    assert make(mock, retry=THREE).get() == b"ok"
    mock.on("GET", "/x", [MockResponse(503), cut, OK])
    lines = make(mock, retry=THREE).lines()
    with pytest.raises(TransportError):
        list(lines)


def test_deadline(mock, clock):
    def slow(request):
        clock.advance(6)
        return MockResponse(503)

    mock.on("GET", "/x", slow)
    # The server has answered, so its status counts more than the deadline.
    with pytest.raises(ServerError):
        make(mock, retry=Retry(attempts=9, backoff=0), deadline=10).get()
    assert len(mock.requests) == 2
    assert mock.requests[0].timeout == (5, 10) and mock.requests[1].timeout == (4, 4)


def test_timeout_at_the_deadline(mock, clock):
    class Late(MockTransport):
        def send(self, request):
            clock.advance(10)
            raise RequestTimeout("slow")

    with pytest.raises(DeadlineExceeded):
        make(Late(), deadline=10, retry=THREE).get()


# -- settings -----------------------------------------------------------------


def test_header_levels(mock):
    api = Api(BASE, transport=mock, headers={"X-Drop": "1", "X-Instance": "1"})
    headers = build_request(api.things.get).headers
    assert headers["X-Level"] == "service" and "X-Drop" not in headers
    assert headers["X-Class"] == headers["X-Instance"] == headers["X-Service"] == "1"
    assert headers["User-Agent"].startswith("wirecall/")
    assert build_request(api.things.fast).headers["X-Level"] == "decorator"
    copy = api.with_options(headers={"X-Level": "options", "X-Class": None})
    assert build_request(copy.things.fast).headers["X-Level"] == "options"
    assert "X-Class" not in build_request(copy.things.fast).headers
    assert build_request(api.get).headers["X-Level"] == "class"


def test_setting_levels(mock):
    api = make(mock)
    assert build_request(api.get).timeout == (5, 30)
    assert build_request(api.things.get).timeout == 7
    assert build_request(api.things.fast).timeout == (1, 2)
    assert build_request(api.with_options(timeout=3).things.fast).timeout == 3
    assert (
        build_request(
            api.with_options(timeout=3).with_options(deadline=4).things.fast
        ).timeout
        == 3
    )
    assert build_request(make(mock, timeout=None).get).timeout is None


def test_with_options_leaves_the_original_alone(mock):
    api = make(mock)
    things = api.things
    copy = api.with_options(timeout=3)
    assert (
        copy.things is not things
        and copy.things.client is copy
        and api.things is things
    )
    copy.close()
    assert not mock.closed
    with api:
        pass
    assert not mock.closed


def test_send_can_be_overridden(mock):
    class Traced(Api):
        seen = []

        def send(self, request, *, stream):
            self.seen.append(
                (
                    request.endpoint.name if request.endpoint else None,
                    request.endpoint and request.endpoint.path,
                )
            )
            return super().send(request, stream=stream)

    mock.on("GET", "/things", OK).on("GET", "/y", OK)
    api = Traced(BASE, transport=mock)
    api.things.get(), api.request("GET", "/y")
    assert Traced.seen == [("Things.get", "/things"), (None, None)]


def test_plain_request_through_send(mock):
    mock.on("GET", "/x", json={"a": 1})
    response = make(mock, auth=BearerAuth("t")).send(
        Request("GET", f"{BASE}/x"), stream=False
    )
    assert (
        response.json() == {"a": 1}
        and mock.requests[0].headers["Authorization"] == "Bearer t"
    )


# -- errors -------------------------------------------------------------------


class PetNotFound(NotFound):
    pass


class Quota(HTTPError):
    pass


def test_error_text_and_data(mock):
    mock.on("GET", "/x", status=404, json={"message": "no such pet", "token": "S3CRET"})
    with pytest.raises(NotFound) as caught:
        make(mock).get()
    error = caught.value
    assert str(error) == f"GET {BASE}/x: 404"
    assert (
        error.message == "no such pet"
        and error.data["token"] == "S3CRET"
        and error.status_code == 404
    )
    with pytest.raises(NotFound, match='404: {"message": …$'):
        make(mock, error_body_chars=12).get()


def test_own_errors(mock):
    class Own(Api):
        errors = {404: PetNotFound}

        def error_for_response(self, response):
            error = super().error_for_response(response)
            if isinstance(error.data, dict) and error.data.get("code") == "QUOTA":
                return Quota(response)
            return error

    api = Own(BASE, transport=mock)
    mock.on("GET", "/things", status=404)
    with pytest.raises(PetNotFound):
        api.things.get()
    mock.on("GET", "/things", status=403, json={"code": "QUOTA"})
    with pytest.raises(Quota):
        api.things.get()


def test_long_error_body_is_cut(mock):
    mock.on("GET", "/x", status=500, content=[b"x" * 600_000] * 3)
    with pytest.raises(ServerError) as caught:
        make(mock).get()
    assert len(caught.value.response.content) == 1024 * 1024


def test_nothing_secret_is_logged(mock, caplog, clock):
    caplog.set_level(logging.DEBUG)
    mock.on("GET", "/secret", [MockResponse(503), MockResponse(400)])
    for auth in (
        ApiKeyAuth("X-Odd", "S3CRET"),
        ApiKeyAuth("odd", "S3CRET", location="query"),
    ):
        with pytest.raises(HTTPError) as caught:
            make(mock, auth=auth, retry=THREE).secret("S3CRET", "S3CRET")
        text = (
            caplog.text
            + str(caught.value)
            + repr(caught.value)
            + repr(caught.value.response.request)
        )
        assert "S3CRET" not in text and "***" in text
    levels = {(r.name, r.levelno) for r in caplog.records if r.name != "asyncio"}
    assert levels == {("wirecall", logging.DEBUG), ("wirecall", logging.INFO)}


def test_headers_type():
    headers = Headers([("Set-Cookie", "a=1"), ("set-cookie", "b=2"), ("X", "1")])
    assert (
        headers.get_all("SET-COOKIE") == ["a=1", "b=2"]
        and headers["set-cookie"] == "a=1, b=2"
    )
    assert (
        len(headers) == 2
        and list(headers) == ["Set-Cookie", "X"]
        and "a=1" not in repr(headers)
    )
    headers["SET-cookie"] = "c"
    assert headers.pairs() == [("SET-cookie", "c"), ("X", "1")]
    del headers["x"]
    assert headers == {"set-cookie": "c"}
    with pytest.raises(KeyError):
        headers["x"]


def test_shared_between_threads(mock):
    mock.on("GET", "/things", OK)
    api = make(mock)
    threads = [
        threading.Thread(target=lambda: [api.things.get() for _ in range(50)])
        for _ in range(8)
    ]
    [t.start() for t in threads], [t.join() for t in threads]
    assert len(mock.requests) == 400


def test_header_parameter_wins(mock):
    class H(Client):
        headers = {"X-A": "class"}

        @GET("/", headers={"X-A": "decorator"})
        def get(self, x_a: Header[Optional[str]] = None) -> None: ...

    api = H(BASE)
    assert build_request(api.get, "param").headers["X-A"] == "param"
    assert build_request(api.get).headers["X-A"] == "decorator"
    api.close()
