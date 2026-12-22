# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Keeping the answers of GET requests."""

import logging
import threading
from email.utils import formatdate
from typing import Any, Generator, List, Optional, Union
from urllib.parse import quote

import anyio
import pytest

from wirecall import (
    DELETE,
    GET,
    INJECTED,
    POST,
    PUT,
    UNSET,
    ApiKeyAuth,
    AsyncClient,
    AsyncResponse,
    Auth,
    BasicAuth,
    BearerAuth,
    Cache,
    CacheInfo,
    Client,
    ClientCredentials,
    ConnectError,
    DeadlineExceeded,
    DecodeError,
    Header,
    HTTPError,
    HttpxTransport,
    LinkPages,
    Middleware,
    MultiAuth,
    NotFound,
    Paginated,
    RateLimit,
    RefreshingAuth,
    Request,
    RequestTimeout,
    Response,
    Retry,
    ServerError,
    Service,
    Stream,
    Unset,
    async_wait_until,
    cache_info,
    clear_cache,
    service,
    wait_until,
)
from wirecall.testing import (
    AsyncMockTransport,
    MockResponse,
    MockTransport,
    assert_same_api,
)

BASE = "https://api.example.com/v1"
TRACE = {"traceparent": "00-1"}


class Pets(Service, path="/pets"):
    @GET("")
    def list(self, page: int = 1) -> Any: ...

    @GET("/{name}")
    def get(self, name: str) -> Any: ...

    @PUT("/{name}")
    def put(self, name: str) -> None: ...

    @POST("")
    def add(self) -> None: ...


class Api(Client):
    base_url = BASE
    cache = Cache()
    pets = service(Pets)

    @GET("/a")
    def a(self, q: Union[int, Unset] = UNSET, tenant: Header[Any] = UNSET) -> Any: ...

    @GET("/a", cache=Cache(ttl=60))
    def timed(self) -> Any: ...

    @GET("/a", cache=None)
    def never(self) -> Any: ...

    @GET("/a")
    def response(self) -> Response: ...

    @GET("/a", none_on=404)
    def maybe(self) -> Optional[int]: ...

    @GET("/a")
    def stream(self) -> Stream[bytes]: ...

    @GET("/a", headers={"Range": "bytes=0-1"})
    def part(self) -> Any: ...

    @GET("/a")
    def generated(self, *, request: Request = INJECTED) -> Generator[Any, Any, int]:
        response = yield request
        return response.json()

    @POST("/a")
    def post(self) -> None: ...

    @DELETE("/a")
    def delete(self) -> None: ...


def R(value, status=200, **headers):
    """Return an answer; underscores in the names of headers are hyphens."""
    fields = {name.replace("_", "-"): text for name, text in headers.items()}
    return MockResponse(status, json=value, headers=fields)


def api(*answers, **options):
    """Return a client whose GET /a gives these answers in turn."""
    mock = MockTransport().on("GET", "/v1/a", [*answers])
    for method in ("POST", "DELETE"):
        mock.on(method, "/v1/a", status=204)
    options.setdefault("transport", mock)
    return Api(**options), mock


FRESH = {"Cache_Control": "max-age=60"}


# -- what is kept and for how long ----------------------------------------------


def test_nothing_is_kept_by_default(clock):
    class Plain(Client):
        base_url = BASE

        @GET("/a")
        def a(self) -> int: ...

    mock = MockTransport().on("GET", "/v1/a", [R(1, **FRESH), R(2)])
    plain = Plain(transport=mock)
    assert [plain.a(), plain.a()] == [1, 2]
    assert cache_info(plain) == CacheInfo(0, 0, 0, 0, 16 * 1024 * 1024, ())
    assert clear_cache(plain) == clear_cache(plain, "/a") == 0


def test_max_age(clock):
    client, mock = api(R(1, **FRESH), R(2))
    assert client.a() == 1
    clock.advance(59)
    assert client.a() == 1
    clock.advance(1)
    assert client.a() == 2


def test_ttl_wins_over_the_headers(clock):
    client, _ = api(R(1, Cache_Control="no-cache"), R(2))
    assert client.timed() == 1
    clock.advance(59)
    assert client.timed() == 1
    clock.advance(1)
    assert client.timed() == 2


def test_ttl_0_replaces_the_answer_for_all(clock):
    client, _ = api(R(1, **FRESH), R(2, **FRESH), R(3))
    assert client.a() == 1
    assert client.with_options(cache=Cache(ttl=0)).a() == 2
    assert client.a() == 2


@pytest.mark.parametrize(
    "headers, kept",
    [
        ({}, False),
        ({"Cache_Control": "max-age=0"}, False),
        ({"Cache_Control": "max-age=5, no-store"}, False),
        ({"Cache_Control": "MAX-AGE=5"}, True),
        ({"Cache_Control": 'max-age="5"'}, True),
        ({"Cache_Control": "max-age=5, max-age=5"}, False),
        ({"Cache_Control": "max-age=-5"}, False),
        ({"Cache_Control": "max-age=²"}, False),
        ({"Cache_Control": "s-maxage=5"}, False),
        ({"Cache_Control": 'x="a, max-age=5"'}, False),
        ({"Cache_Control": 'private="x, no-store", max-age=5'}, True),
        ({"Cache_Control": "max-age=5, no-cache"}, False),
        ({"Cache_Control": "max-age=5", "Age": "5"}, False),
        ({"Cache_Control": "max-age=5", "Age": "4"}, True),
        ({"Cache_Control": "max-age=5", "Set_Cookie": "a=b"}, False),
        ({"Cache_Control": "max-age=5", "Vary": "*"}, False),
        ({"Cache_Control": "max-age=5", "Vary": "Accept, Traceparent"}, False),
        ({"Cache_Control": "max-age=5", "Vary": "Accept"}, True),
        ({"Expires": "Thu, 01 Jan 2099 00:00:00 GMT"}, False),
        ({"Expires": "0", "Date": "Thu, 01 Jan 2026 00:00:00 GMT"}, False),
    ],
)
def test_what_is_used_again(clock, headers, kept):
    client, _ = api(R(1, **headers), R(2))
    assert [client.a(), client.a()] == ([1, 1] if kept else [1, 2])


def test_expires(clock):
    now = clock.time()
    dates = {"Date": formatdate(now, usegmt=True)}
    client, _ = api(R(1, Expires=formatdate(now + 9, usegmt=True), **dates), R(2))
    client.a()
    clock.advance(8)
    assert client.a() == 1
    clock.advance(1)
    assert client.a() == 2


def test_a_date_without_a_zone_is_invalid(clock):
    dates = {
        "Date": "Thu, 01 Jan 2026 00:00:00",
        "Expires": "Fri, 02 Jan 2026 00:00:00",
    }
    client, _ = api(R(1, **dates), R(2))
    assert [client.a(), client.a()] == [1, 2]


def test_the_time_of_the_request_counts(clock):
    def slow(request):
        clock.advance(50)
        return R(1, **FRESH)

    client, _ = api(slow, R(2))
    client.response()
    clock.advance(9)
    assert client.response().headers["age"] == "59"
    clock.advance(1)
    assert client.response().json() == 2


def test_an_old_date_counts(clock):
    old = formatdate(clock.time() - 50, usegmt=True)
    client, _ = api(R(1, Date=old, **FRESH), R(2))
    client.response()
    assert client.response().headers["age"] == "50"
    clock.advance(10)
    assert client.response().json() == 2


def test_values_of_cache():
    for bad in (-1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            Cache(ttl=bad)
    with pytest.raises(TypeError):
        Cache(key="user")
    with pytest.raises(TypeError):
        Cache(1, str)
    with pytest.raises(TypeError, match="must be a Cache"):
        Api(cache=60, transport=MockTransport())
    with pytest.raises(TypeError, match="must be a Cache"):
        api(R(1))[0].with_options(cache=True)
    for bad in (-1, 1.5, None, True):
        with pytest.raises(ValueError, match="cache_size"):
            Api(cache_size=bad, transport=MockTransport())


# -- 304 ------------------------------------------------------------------------


def test_revalidation(clock):
    client, mock = api(R(1, ETag='"x"'), MockResponse(304), R(2))
    assert [client.a(), client.a(), client.a()] == [1, 1, 2]
    asked = [request.headers.get("if-none-match") for request in mock.requests]
    assert asked == [None, '"x"', '"x"']


def test_last_modified(clock):
    day = "Mon, 21 Dec 2026 12:00:00 GMT"
    client, mock = api(R(1, Last_Modified=day), MockResponse(304))
    assert [client.a(), client.a()] == [1, 1]
    assert mock.requests[1].headers["if-modified-since"] == day


def test_a_304_updates_the_headers(clock):
    now = formatdate(clock.time(), usegmt=True)
    first = R(1, ETag="x", Date=now, X_Left="3", Cache_Control="max-age=10")
    changes = {"X-Left": "2", "Cache-Control": "max-age=10", "Content-Type": "a/b"}
    client, mock = api(first, MockResponse(304, headers=changes))
    client.response()
    clock.advance(15)
    response = client.response()
    assert response.from_cache and response.status_code == 200
    assert response.headers["x-left"] == "2"
    assert response.headers["content-type"] == "application/json"
    assert response.headers["age"] == "0"
    assert client.response().json() == 1
    assert len(mock.requests) == 2


def test_a_304_with_two_lines_of_one_name(clock):
    lines = [("Cache-Control", "no-store"), ("Cache-Control", "max-age=60")]
    client, _ = api(R(1, ETag="x"), MockResponse(304, headers=lines), R(3))
    assert [client.a(), client.a(), client.a()] == [1, 1, 3]


@pytest.mark.parametrize("first", [{"ETag": "x"}, {"Last_Modified": "x"}])
def test_a_304_for_another_answer(clock, first):
    client, mock = api(R(1, **first), MockResponse(304, headers={"ETag": "y"}), R(3))
    assert [client.a(), client.a()] == [1, 3]
    assert "if-none-match" not in mock.requests[2].headers


def test_a_304_after_a_redirect(clock):
    client, mock = api(
        R(1, ETag="x"), MockResponse(302, headers={"Location": "b"}), R(3)
    )
    mock.on("GET", "/v1/b", status=304)
    assert [client.a(), client.a()] == [1, 3]


def test_a_304_that_was_not_asked_for(clock):
    client, _ = api(MockResponse(304))
    with pytest.raises(HTTPError) as caught:
        client.a()
    assert caught.value.status_code == 304


def test_the_caller_can_do_it_alone(clock):
    client, mock = api(R(1, **FRESH), R(2, **FRESH), R(3, **FRESH))
    client.a()
    assert client.part() == 2
    assert client.request("GET", "/a", headers={"Cache-Control": "no-cache"}) == 3
    assert client.a() == 1


@pytest.mark.parametrize("tags", [('W/"x"', '"x"'), ('"x"', 'W/"x"')])
def test_weak_tags(clock, tags):
    client, mock = api(R(1, ETag=tags[0]), MockResponse(304, headers={"ETag": tags[1]}))
    assert [client.a(), client.a()] == [1, 1]
    assert len(mock.requests) == 2


def test_a_tag_that_cannot_be_sent(clock):
    client, mock = api(R(1, ETag='"añb"'), R(2))
    assert [client.a(), client.a()] == [1, 2]
    assert "if-none-match" not in mock.requests[1].headers


def test_a_huge_age(clock):
    client, _ = api(R(1, Age="9" * 400))
    assert client.timed() == client.timed() == 1


def test_a_computer_that_sleeps(clock, monkeypatch):
    client, _ = api(R(1), R(2))
    client.timed()
    now = clock.time()
    monkeypatch.setattr(clock, "time", lambda: now + 8 * 3600)
    assert client.timed() == 2
    monkeypatch.setattr(clock, "time", lambda: now)  # set back
    assert client.timed() == 2
    clock.advance(60)
    client.never()
    assert cache_info(client).entries[0].age >= 60


# -- redirects, retries, errors --------------------------------------------------


def test_after_a_redirect_nothing_is_kept(clock):
    client, mock = api(MockResponse(302, headers={"Location": "b"}))
    mock.on("GET", "/v1/b", [R(1, **FRESH), R(2, **FRESH)])
    assert [client.a(), client.a()] == [1, 2]


def test_a_redirect_in_an_earlier_attempt_does_not_count(clock):
    moved = MockResponse(302, headers={"Location": "b"})
    client, mock = api(moved, R(1), R(2), retry=Retry(attempts=2))
    mock.on("GET", "/v1/b", status=503)
    assert [client.timed(), client.timed()] == [1, 1]


def test_errors_are_not_kept(clock):
    client, _ = api(R(0, 500, **FRESH), R(0, 404, **FRESH), R(1))
    with pytest.raises(ServerError):
        client.a()
    assert client.maybe() is None
    assert client.maybe() == 1


def test_an_old_answer_does_not_replace_an_error(clock):
    client, _ = api(R(1, ETag="x"), ConnectError("no"), R(0, 503), MockResponse(304))
    client.a()
    with pytest.raises(ConnectError):
        client.a()
    with pytest.raises(ServerError):
        client.a()
    assert client.a() == 1


def test_a_kept_answer_uses_no_rate_limit_and_no_token(clock):
    tokens = []

    def token():
        tokens.append(1)
        return "t"

    limit = RateLimit(1, per=3600, max_wait=0)
    client, _ = api(R(1, **FRESH), auth=RefreshingAuth(token), request_rate_limit=limit)
    assert [client.a(), client.a(), client.a()] == [1, 1, 1]
    assert len(tokens) == 1


def test_the_deadline_counts_for_a_kept_answer(clock):
    class Slow(Middleware):
        def call(self, request, *, stream):
            clock.advance(5)
            yield request

    client, _ = api(R(1, **FRESH))
    client.a()
    with pytest.raises(DeadlineExceeded):
        client.with_options(deadline=3, middleware=[Slow()]).a()
    assert cache_info(client).hits == 0


# -- whose answer ----------------------------------------------------------------


def test_query_and_headers_tell_answers_apart(clock):
    client, _ = api(*(R(n, **FRESH) for n in range(1, 9)))
    assert [client.a(), client.a(q=1), client.a(q=2), client.a(tenant="x")] == [
        1,
        2,
        3,
        4,
    ]
    assert [client.a(tenant="y"), client.a(tenant="x"), client.a(q=1)] == [5, 4, 2]


def test_tracing_headers_do_not(clock):
    client, _ = api(R(1, **FRESH), R(2))
    client.a()
    assert client.with_options(headers=TRACE).a() == 1


@pytest.mark.parametrize(
    "auth",
    [
        BasicAuth("a", "b"),
        BearerAuth("t"),
        ApiKeyAuth("X-Key", "k"),
        RefreshingAuth(lambda: "t"),
        MultiAuth(BearerAuth("t"), ApiKeyAuth("X-Key", "k")),
    ],
)
def test_each_auth_object_has_its_answers(clock, auth):
    client, _ = api(R(1, **FRESH), R(2, **FRESH), R(3, **FRESH), auth=auth)
    assert [client.a(), client.a()] == [1, 1]
    assert client.with_options(auth=BearerAuth("other")).a() == 2
    assert client.with_options(auth=None).a() == 3
    assert client.a() == 1


class Mine(BearerAuth):
    """May do anything."""


class Own(Auth):
    def flow(self, request):
        yield request


@pytest.mark.parametrize(
    "auth",
    [
        BearerAuth(lambda: "t"),
        Mine("t"),
        Own(),
        MultiAuth(BasicAuth("a", "b"), Own()),
    ],
)
def test_other_credentials_need_a_key(clock, auth):
    client, mock = api(R(1, **FRESH), R(2, **FRESH), auth=auth)
    with pytest.raises(TypeError, match=r"Cache\(key=...\)"):
        client.a()
    assert not mock.requests
    assert client.never() == 1  # needs none, because nothing is kept
    who = ["ana"]
    named = client.with_options(cache=Cache(key=lambda request: who[0]))
    assert [named.a(), named.a()] == [2, 2]


def test_key_and_accounts(clock):
    who = ["ana"]
    key = Cache(key=lambda request: who[0])
    client, _ = api(
        *(R(n, **FRESH) for n in (1, 2, 3)), auth=BearerAuth(lambda: who[0]), cache=key
    )
    assert [client.a(), client.a()] == [1, 1]
    who[0] = "bo"
    assert [client.a(), client.a()] == [2, 2]
    who[0] = "ana"
    assert client.a() == 1


def test_key_must_be_a_text(clock):
    client, _ = api(R(1), cache=Cache(key=lambda request: 5))
    with pytest.raises(TypeError, match="must return a str, not int"):
        client.a()


def test_key_cannot_change_the_request(clock):
    def key(request):
        request.headers["x"] = "y"
        return ""

    client, mock = api(R(1), cache=Cache(key=key))
    client.a()
    assert "x" not in mock.requests[0].headers


def test_key_comes_from_the_next_level(clock):
    def key(name):
        return lambda request: seen.append(name) or name

    class Inner(Service):
        cache = Cache(key=key("service"))

        @GET("/a", cache=Cache(ttl=5))
        def plain(self) -> Any: ...

        @GET("/a", cache=Cache(ttl=5, key=key("endpoint")))
        def own(self) -> Any: ...

    class Outer(Api):
        cache = Cache(key=key("client"))
        inner = service(Inner)

    seen = []
    client = Outer(transport=MockTransport().on("GET", "/v1/a", json=1))
    again = client.with_options(cache=Cache(ttl=0))
    for call in (client.timed, client.inner.plain, client.inner.own):
        call()
    for call in (again.timed, again.inner.plain, again.inner.own):
        call()
    assert seen == ["client", "service", "endpoint"] * 2
    named = client.with_options(cache=Cache(key=key("copy")))
    named.with_options(cache=Cache(ttl=0)).inner.own()
    assert seen[-1] == "copy"


@pytest.mark.parametrize("cookies", [False, True])
def test_cookies_need_a_key(clock, cookies):
    transport = HttpxTransport(cookies=cookies)
    assert transport.keeps_cookies is cookies
    transport.send = MockTransport().on("GET", "/v1/a", json=1).send
    client = Api(transport=transport)
    if cookies:
        with pytest.raises(TypeError, match="whose cookies"):
            client.a()
    else:
        assert client.a() == 1


def test_another_server_gets_no_auth_so_it_does_not_count(clock):
    mock = MockTransport().on("GET", "https://other.example/x", [R(1, **FRESH), R(2)])
    client = Api(transport=mock, auth=Own())
    assert client.request("GET", "https://other.example/x") == 1
    assert client.request("GET", "https://other.example/x") == 1


# -- changes ---------------------------------------------------------------------


@pytest.mark.parametrize("change", ["post", "delete"])
def test_a_change_forgets_its_path(clock, change):
    client, _ = api(*(R(n, **FRESH) for n in (1, 2, 3, 4)))
    client.a(), client.a(q=1)
    getattr(client.with_options(auth=BearerAuth("other")), change)()
    assert [client.a(), client.a(q=1)] == [3, 4]


def pets(*answers, name="1"):
    one = "/v1/pets/" + quote(name, safe="")
    mock = MockTransport().on("GET", "/v1/pets", [*(answers or [R(0)])])
    mock.on("GET", one, [R("one", **FRESH), R("two", **FRESH)])
    mock.on("PUT", one).on("POST", "/v1/pets")
    return Api(transport=mock)


def test_a_change_leaves_the_paths_above_and_below(clock):
    client = pets(R(1, **FRESH), R(2, **FRESH))
    client.pets.list(), client.pets.get("1")
    client.pets.put("1")
    assert client.pets.list() == 1
    assert client.pets.get("1") == "two"
    client.pets.add()
    assert client.pets.list() == 2
    assert client.pets.get("1") == "two"


@pytest.mark.parametrize("answer", [ConnectError("x"), RequestTimeout("x"), R(0, 500)])
def test_a_change_that_fails_counts(clock, answer):
    client, mock = api(R(1, **FRESH), R(2))
    mock.on("PUT", "/v1/a", answer)
    client.a()
    with pytest.raises(Exception):
        client.request("PUT", "/a")
    assert client.a() == 2


def test_a_change_by_way_of_a_redirect(clock):
    client, mock = api(R(1, **FRESH), R(2))
    mock.on("POST", "/v1/b", status=307, headers={"Location": "a"})
    client.a()
    client.request("POST", "/b")
    assert client.a() == 2


@pytest.mark.parametrize("status", [404, 410])
def test_what_is_gone_is_forgotten(clock, status):
    client, _ = api(R(1, **FRESH), R(0, status), R(2))
    client.a()
    with pytest.raises(Exception):
        client.never()
    assert client.a() == 2


class Moved(Auth):
    """Sends each request to the path of an account."""

    def flow(self, request):
        request.url = request.url.replace("/v1/", "/v1/acct/")
        yield request


@pytest.mark.parametrize("change", ["PUT", "gone"])
def test_an_auth_that_changes_the_path(clock, change):
    mock = MockTransport().on("PUT", "/v1/acct/a")
    mock.on("GET", "/v1/acct/a", [R(1, **FRESH), R(0, 404), R(3)])
    client = Api(transport=mock, auth=Moved(), cache=Cache(key=lambda request: ""))
    client.a()
    if change == "PUT":
        client.request("PUT", "/a")
    else:
        with pytest.raises(NotFound):
            client.never()
    assert not cache_info(client).entries


def test_a_change_with_a_stream(clock):
    class Edits(Api):
        @POST("/a")
        def edit(self) -> Stream[bytes]: ...

    mock = MockTransport().on("GET", "/v1/a", [R("half"), R("done")])
    mock.on("POST", "/v1/a", content=[b"1", b"2"])
    client = Edits(transport=mock)
    with client.edit() as stream:
        next(iter(stream))
        assert client.timed() == "half"
    assert client.timed() == "done"


def test_reading_forgets_nothing(clock):
    client, mock = api(R(1, **FRESH), R(2))
    mock.on("HEAD", "/v1/a").on("OPTIONS", "/v1/a")
    client.a()
    client.request("HEAD", "/a")
    client.request("OPTIONS", "/a")
    client.never()
    assert client.a() == 1


@pytest.mark.parametrize("how", ["change", "clear", "clear path", "other path"])
def test_a_change_while_a_get_is_under_way(clock, how):
    def slow(request):
        {
            "change": lambda: client.post(),
            "clear": lambda: clear_cache(client),
            "clear path": lambda: clear_cache(client, "/a"),
            "other path": lambda: clear_cache(client, "/b"),
        }[how]()
        return R("old", **FRESH)

    client, _ = api(slow, R("new"))
    assert client.a() == "old"
    assert client.a() == ("old" if how == "other path" else "new")


def test_an_older_request_does_not_replace_a_newer_answer(clock):
    def slow(request):
        client.timed()
        return R("old")

    client, _ = api(slow, R("new"), R("third"))
    assert client.timed() == "old"
    assert client.timed() == "new"


def test_an_older_request_does_not_undo_no_store(clock):
    def slow(request):
        client.timed()
        return R("old")

    client, _ = api(slow, R("new", Cache_Control="no-store"), R("third"))
    assert client.timed() == "old"
    assert client.timed() == "third"


def test_nothing_stays_registered(clock):
    def interrupted(request):
        raise KeyboardInterrupt

    client, _ = api(ConnectError("x"), interrupted, R(1))
    with pytest.raises(ConnectError):
        client.a()
    with pytest.raises(KeyboardInterrupt):
        client.a()
    client.a()
    assert not client._wirecall_store._asking


# -- clear_cache and cache_info ---------------------------------------------------


def test_clear_a_path(clock):
    client = pets(*(R(n, **FRESH) for n in range(1, 9)))
    client.pets.list(), client.pets.list(page=2)
    client.with_options(auth=BearerAuth("other")).pets.list()
    client.pets.get("1")
    assert clear_cache(client, "/pets") == 3
    assert client.pets.get("1") == "one"
    assert client.pets.list() == 4
    copy = client.with_options(timeout=3)
    assert clear_cache(copy, f"{BASE}/pets") == 1
    assert clear_cache(client) == 1
    assert clear_cache(client) == 0


@pytest.mark.parametrize(
    "value, path, found",
    [
        ("a b", "/pets/a b", 1),
        ("a b", "/pets/a%20b", 1),
        ("ñ", "pets/ñ", 1),
        ("ñ", "/pets/%c3%b1", 1),
        ("a~b", "/pets/a%7Eb", 1),
        ("a/b", "/pets/a%2Fb", 1),
        ("a/b", "/pets/a%2fb", 1),
        ("a/b", "/pets/a/b", 0),
        ("50%", "/pets/50%25", 1),
        ("a?b", "/pets/a%3Fb", 1),
        ("a", "/pets/a/", 0),
        ("a", "HTTPS://API.example.com:443/v1/pets/a", 1),
        ("a", "http://api.example.com/v1/pets/a", 0),
    ],
)
def test_how_a_path_is_written(clock, value, path, found):
    client = pets(name=value)
    client.pets.get(value)
    assert clear_cache(client, path) == found


@pytest.mark.parametrize("path", ["/pets?page=2", "/pets/{name}", "/pets#x", "/a}"])
def test_paths_that_never_match(path):
    with pytest.raises(ValueError, match="no query, fragment or placeholder"):
        clear_cache(pets(), path)


def test_wrong_arguments():
    client = pets()
    with pytest.raises(TypeError, match="expected a client"):
        clear_cache(client.pets)
    with pytest.raises(TypeError, match="expected a client"):
        cache_info(Api)
    with pytest.raises(TypeError, match="must be a string"):
        clear_cache(client, 5)


def test_info(clock):
    client, _ = api(
        R(1, ETag="x", **FRESH), R(2, **FRESH), MockResponse(304), R(0, 500)
    )
    client.a(), client.a(), client.a(q=1)
    client.never
    clock.advance(70)
    client.with_options(timeout=2).a()
    with pytest.raises(ServerError):
        client.a(q=1)
    info = cache_info(client)
    assert (info.hits, info.revalidated, info.misses) == (1, 1, 3)
    assert [entry.url for entry in info.entries] == [f"{BASE}/a", f"{BASE}/a?q=1"]
    assert [entry.age for entry in info.entries] == [0, 70]
    assert info.size == sum(entry.size for entry in info.entries) > 1000
    assert cache_info(client) == info
    clear_cache(client)
    after = cache_info(client)
    assert (after.hits, after.size, after.entries) == (1, 0, ())


def test_info_and_repr_have_no_secrets(clock):
    client, _ = api(R("body", **FRESH), auth=ApiKeyAuth("k", "hidden", "query"))
    client.request(
        "GET", "/a", query={"api_key": "s3cret"}, headers={"X-Key": "s3cret"}
    )
    text = repr(cache_info(client)) + repr(client._wirecall_store)
    text += repr(client._wirecall_store._entries)
    assert "s3cret" not in repr(cache_info(client)) + repr(client._wirecall_store)
    assert "hidden" not in text and "body" not in text
    assert "api_key=" in text


def test_the_size_limit(clock):
    body = MockResponse(json="x" * 1000, headers={"Cache-Control": "max-age=60"})
    client = Api(transport=MockTransport().on("GET", "/v1/a", body), cache_size=8000)
    for number in range(20):
        client.a(q=number)
    info = cache_info(client)
    assert 3 <= len(info.entries) <= 5 and info.size <= info.limit == 8000
    assert info.entries[-1].url.endswith("q=19")
    clear_cache(client)
    assert client._wirecall_store._size == 0


def test_used_answers_stay_longer(clock):
    body = MockResponse(json="x" * 1000, headers={"Cache-Control": "max-age=60"})
    client = Api(transport=MockTransport().on("GET", "/v1/a", body), cache_size=8000)
    for number in range(20):
        client.a()
        client.a(q=number)
    assert cache_info(client).hits == 19


def test_an_answer_that_is_too_large(clock):
    client, _ = api(R("x" * 3000), R(2), cache_size=8000)
    client.timed()
    assert client.timed() == 2
    client, _ = api(R(1), R(2), cache_size=0)
    assert [client.timed(), client.timed()] == [1, 2]


# -- with the rest ----------------------------------------------------------------


def test_results_are_made_anew(clock):
    client, _ = api(R([1], **FRESH))
    client.a().append(2)
    assert client.a() == [1]


def test_response(clock):
    client, _ = api(R({"n": 1}, X_One="1", **FRESH))
    first = client.response()
    clock.advance(7)
    second = client.response()
    assert (first.from_cache, second.from_cache) == (False, True)
    assert "age" not in first.headers and second.headers["age"] == "7"
    assert second.content == first.content and second.headers["x-one"] == "1"
    assert second.url == first.url
    second.headers["x-one"] = "2"
    assert client.response().headers["x-one"] == "1"


PAGE = MockResponse(content=b"<html>", headers={"Cache-Control": "max-age=60"})


def test_a_body_that_cannot_be_read_is_forgotten(clock):
    class Typed(Api):
        @GET("/a")
        def number(self) -> int: ...

        @GET("/a", pagination=LinkPages(), cache=Cache(ttl=60))
        def pages(self) -> Paginated[int]: ...

    for answers in ([PAGE, R(1)], [R("x", **FRESH), R(1)]):
        client = Typed(transport=MockTransport().on("GET", "/v1/a", answers))
        with pytest.raises(DecodeError):
            client.number()
        assert client.number() == 1
    client = Typed(transport=MockTransport().on("GET", "/v1/a", [PAGE, R([1])]))
    with pytest.raises(DecodeError):
        list(client.pages())
    assert list(client.pages()) == [1]
    client, _ = api(PAGE, R(1))
    with pytest.raises(DecodeError):
        client.response().json()
    assert client.response().json() == 1


def test_streams_are_never_kept(clock):
    client, mock = api(*(R(n, **FRESH) for n in (1, 2, 3)))
    for number in (b"1", b"2"):
        with client.stream() as stream:
            assert b"".join(stream) == number
    assert cache_info(client).misses == 0


def test_generators_do_not_take_over_the_setting(clock):
    client, _ = api(R(1, **FRESH), R(2, **FRESH))
    assert [client.generated(), client.generated()] == [1, 2]
    assert client.with_options(cache=Cache(ttl=9)).generated() == 2


def test_pages(clock):
    class Paged(Client):
        base_url = BASE
        cache = Cache(ttl=60)

        @GET("/a", pagination=LinkPages())
        def plain(self) -> Paginated[int]: ...

        @GET("/a", pagination=LinkPages(), cache=Cache(ttl=60))
        def kept(self) -> Paginated[int]: ...

    def answer(request):
        if "p=2" in request.url:
            return R([2])
        return R([1], Link='<?p=2>; rel="next"')

    mock = MockTransport().on("GET", "/v1/a", answer)
    client = Paged(transport=mock)
    assert [*client.plain(), *client.plain()] == [1, 2, 1, 2]
    assert len(mock.requests) == 4
    assert [*client.kept(), *client.kept()] == [1, 2, 1, 2]
    assert len(mock.requests) == 6


def declare(verb, result, **options):
    def f(self): ...

    f.__annotations__["return"] = result
    return type("Bad", (Client,), {"base_url": BASE, "f": verb("/a", **options)(f)})


def test_errors_of_declarations():
    with pytest.raises(TypeError, match="only for GET"):
        declare(POST, int, cache=Cache())
    with pytest.raises(TypeError, match="a stream"):
        declare(GET, Stream[bytes], cache=Cache())
    with pytest.raises(TypeError, match="a stream"):
        declare(GET, Response, stream=True, cache=Cache())
    with pytest.raises(TypeError, match="must be a Cache"):
        declare(GET, int, cache=60)
    declare(POST, int, cache=None)
    declare(GET, Stream[bytes], cache=None)
    with pytest.raises(TypeError, match="a generator"):

        class Bad(Client):
            @GET("/a", cache=Cache())
            def f(self, *, request: Request = INJECTED) -> Generator[Any, Any, int]:
                yield request
                return 1

    with pytest.raises(TypeError, match="cache"):

        class Reserved(Client):
            @GET("/a")
            def cache(self) -> int: ...


def test_levels(clock):
    class Inner(Service):
        cache = None

        @GET("/a")
        def f(self) -> Any: ...

        @GET("/a", cache=Cache(ttl=9))
        def g(self) -> Any: ...

    class Outer(Api):
        cache = Cache(ttl=9)
        inner = service(Inner)

    answers = [R(n) for n in range(1, 9)]
    client = Outer(transport=MockTransport().on("GET", "/v1/a", answers))
    assert [client.inner.f(), client.inner.f()] == [1, 2]
    assert [client.inner.g(), client.inner.g(), client.a()] == [3, 3, 3]
    off = client.with_options(cache=None)
    assert [off.a(), off.timed()] == [4, 5]
    on = client.with_options(cache=Cache(ttl=9))
    assert on.inner.f() == 3
    assert on.never() == 6


def test_waiting_asks_the_server(clock):
    states = [R(state, ETag=state, **FRESH) for state in ("new", "busy", "done")]
    client, mock = api(states[0], MockResponse(304), *states[1:])
    assert wait_until(client.a, lambda s: s == "done", interval=1, deadline=9) == "done"
    assert len(mock.requests) == 4
    assert client.a() == "done"
    assert len(mock.requests) == 4


def test_middleware(clock):
    calls, exchanges = [], []

    class Watch(Middleware):
        def call(self, request, *, stream):
            response = yield request
            calls.append(response.from_cache)

        def exchange(self, exchange):
            exchanges.append(exchange.status_code)

    client, _ = api(R(1, ETag="x", **FRESH), MockResponse(304), middleware=[Watch()])
    client.a(), client.a()
    clock.advance(61)
    client.a()
    assert calls == [False, True, True]
    assert exchanges == [200, 304]


def test_the_log(clock, caplog):
    client, _ = api(R(1, **FRESH))
    with caplog.at_level(logging.DEBUG, "wirecall"):
        client.request("GET", "/a", query={"api_key": "s3cret"})
        client.request("GET", "/a", query={"api_key": "s3cret"})
    assert "answered from the cache" in caplog.messages[-1]
    assert "s3cret" not in caplog.text


def test_tokens_through_the_same_client(clock):
    mock = MockTransport().on("POST", "/token", json={"access_token": "t"})
    mock.on("GET", "/v1/a", [R(1, **FRESH), R(2)])
    login = ClientCredentials(
        "https://api.example.com/token", "id", "s", transport=mock
    )
    client = Api(transport=mock, auth=RefreshingAuth(login))
    assert [client.a(), client.a()] == [1, 1]


def test_threads(clock):
    mock = MockTransport().on("GET", "/v1/a", json=1, headers={"ETag": "x"})
    mock.on("POST", "/v1/a", status=204)
    client = Api(transport=mock, cache_size=20_000)
    failures = []

    def work(number):
        try:
            for step in range(60):
                client.a(q=step % 40), client.timed()
                if step % 10 == number:
                    client.post()
                cache_info(client)
        except BaseException as error:
            failures.append(error)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not failures
    store, info = client._wirecall_store, cache_info(client)
    assert not store._asking
    assert info.size == sum(entry.size for entry in info.entries) <= info.limit
    assert info.hits + info.misses + info.revalidated == 6 * 60 * 2


# -- async --------------------------------------------------------------------------


class AsyncApi(AsyncClient):
    base_url = BASE
    cache = Cache()

    @GET("/a")
    async def a(self) -> Any: ...

    @GET("/a", cache=Cache(ttl=60))
    async def timed(self) -> Any: ...

    @GET("/a")
    async def response(self) -> AsyncResponse: ...

    @POST("/a")
    async def post(self) -> None: ...


def test_async(clock):
    async def main():
        answers = [
            R(1, ETag="x", **FRESH),
            MockResponse(304),
            R(3, **FRESH),
            R(4),
            R(5, **FRESH),
        ]
        mock = AsyncMockTransport().on("GET", "/v1/a", answers)
        mock.on("POST", "/v1/a", status=204)
        client = AsyncApi(transport=mock)
        assert [await client.a(), await client.a()] == [1, 1]
        clock.advance(61)
        assert await client.a() == 1
        await client.post()
        assert await client.a() == 3
        assert clear_cache(client, "/a") == 1
        assert await client.a() == 4
        first, second = [await client.response() for _ in range(2)]
        assert (first.from_cache, second.from_cache) == (False, True)
        assert second.json() == 5
        info = cache_info(client)
        assert (info.hits, info.revalidated, info.misses) == (2, 1, 4)

    anyio.run(main)


def test_async_tasks_and_cancelling(clock):
    async def main():
        started, go = anyio.Event(), anyio.Event()

        class Slow(AsyncMockTransport):
            async def send(self, request):
                if request.method == "GET" and not started.is_set():
                    started.set()
                    await go.wait()
                return await super().send(request)

        mock = Slow().on("GET", "/v1/a", [R("old"), R("new")])
        mock.on("POST", "/v1/a", status=204)
        client = AsyncApi(transport=mock)
        async with anyio.create_task_group() as group:
            group.start_soon(client.timed)
            await started.wait()
            await client.post()
            go.set()
        assert not cache_info(client).entries
        assert await client.timed() == "new"

        started, go = anyio.Event(), anyio.Event()
        clear_cache(client)
        with anyio.move_on_after(0.01):
            await client.timed()
        assert not client._wirecall_store._asking

    anyio.run(main)


def test_an_async_change_with_a_stream(clock):
    class Edits(AsyncApi):
        @POST("/a", stream=True)
        def edit(self) -> AsyncResponse: ...

    async def main():
        mock = AsyncMockTransport().on("GET", "/v1/a", [R("half"), PAGE, R("done")])
        mock.on("POST", "/v1/a", content=[b"1", b"2"])
        client = Edits(transport=mock)
        async with client.edit():
            assert await client.timed() == "half"
        with pytest.raises(DecodeError):
            await client.timed()
        assert await client.timed() == "done"

    anyio.run(main)


def test_async_waiting(clock):
    async def main():
        states = [R("new", **FRESH), R("done", **FRESH)]
        client = AsyncApi(transport=AsyncMockTransport().on("GET", "/v1/a", states))
        done = await async_wait_until(
            client.a, lambda s: s == "done", interval=1, deadline=9
        )
        assert done == "done"
        assert await client.a() == "done"

    anyio.run(main)


def test_same_api_compares_the_setting():
    class One(Client):
        base_url = BASE
        cache = Cache(ttl=5)

        @GET("/a", cache=Cache(ttl=1))
        def f(self) -> List[int]: ...

    class Two(AsyncClient):
        base_url = BASE
        cache = Cache(ttl=6)

        @GET("/a", cache=Cache(ttl=2))
        async def f(self) -> List[int]: ...

    with pytest.raises(AssertionError) as caught:
        assert_same_api(One, Two)
    assert str(caught.value).count("cache") >= 2


def test_not_found_forgets_for_each_attempt(clock):
    client, _ = api(R(1, **FRESH), R(0, 404), R(2))
    client.a()
    with pytest.raises(NotFound):
        client.never()
    assert not cache_info(client).entries
