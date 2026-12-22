# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Rate limits: counting, waiting, pauses after a 429, and their limits."""

import asyncio
import collections
import collections.abc
import gc
import logging
import threading
import time

import pytest
from forms import blocking_client

from wirecall import (
    GET,
    POST,
    AsyncClient,
    BearerAuth,
    Body,
    Client,
    DeadlineExceeded,
    HTTPError,
    NumberPages,
    Paginated,
    RateLimit,
    RateLimitExceeded,
    RefreshingAuth,
    Retry,
    ServerError,
    Service,
    TooManyRequests,
    _rate,
    service,
)
from wirecall._rate import as_limits
from wirecall.testing import (
    AsyncMockTransport,
    MockResponse,
    MockTransport,
    assert_same_api,
    fake_clock,
)

BASE = "https://api.example.com"
ONE = RateLimit(1, per=10)
OK = MockResponse(content=b"ok")


def busy(seconds="30"):
    return MockResponse(429, headers={"Retry-After": seconds})


class Reports(Service, path="/reports"):
    request_rate_limit = RateLimit(1, per=4)

    @GET()
    def get(self) -> bytes: ...


class Api(Client):
    reports = service(Reports)

    @GET("/x")
    def get(self) -> bytes: ...

    @GET("/y")
    def other(self) -> bytes: ...

    @GET("/free", request_rate_limit=None)
    def free(self) -> bytes: ...

    @GET("/slow", request_rate_limit=RateLimit(1, per=6))
    def slow(self) -> bytes: ...

    @GET("/shared", request_rate_limit=ONE)
    def shared_a(self) -> bytes: ...

    @GET("/shared", request_rate_limit=ONE)
    def shared_b(self) -> bytes: ...

    @POST("/login", auth=None)
    def login(self) -> str: ...

    @POST("/x")
    def post(self, data: Body[bytes]) -> bytes: ...


SYNC_ONLY = {
    "test_clients_of_one_class_count_apart": "compares two clients of one class",
    "test_a_flow_that_logs_in_each_time_ends": "the token function calls the client",
    "test_both_waits_around_a_new_token_count_against_max_wait": (
        "the token function calls the client"
    ),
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


@pytest.fixture
def mock():
    mock = MockTransport()
    for path in ("/x", "/y", "/free", "/slow", "/shared", "/reports"):
        mock.on("GET", path, OK)
    return mock.on("POST", "/login", json="tok").on("POST", "/x", OK)


def make(mock, **options):
    if form == "async":
        return blocking_client(Api, BASE, transport=mock, **options)
    return Api(BASE, transport=mock, **options)


def waited(clock):
    return round(sum(clock.sleeps), 6)


# -- declaring ----------------------------------------------------------------


def test_checks_its_values():
    for wrong in (
        {"calls": 0},
        {"calls": 1, "per": 0.0001},
        {"calls": 1, "per": float("inf")},
        {"calls": 1, "max_wait": -1},
    ):
        with pytest.raises(ValueError):
            RateLimit(**wrong)
    for wrong in (
        {"calls": 1.5},
        {"calls": True},
        {"calls": 1, "per": True},
        {"calls": 1, "max_wait": False},
        {"calls": 1, "shared": 1},
    ):
        with pytest.raises(TypeError):
            RateLimit(**wrong)
    assert (
        RateLimit(1, max_wait=0).max_wait == 0
        and RateLimit(1, max_wait=None).max_wait is None
    )


def test_equal_limits_are_different_objects():
    assert RateLimit(1) != RateLimit(1) and len({RateLimit(1), RateLimit(1)}) == 2


def test_setting_takes_a_limit_or_a_sequence():
    assert as_limits(None) == () and as_limits(ONE) == (ONE,)
    assert as_limits(collections.UserList([ONE])) == (ONE,)
    for wrong in ("x", [ONE, "x"], 5):
        with pytest.raises(TypeError, match="request_rate_limit"):
            as_limits(wrong)


def test_wrong_settings_fail_early():
    with pytest.raises(TypeError, match="Wrong: request_rate_limit"):

        class Wrong(Service):
            request_rate_limit = 10

    with pytest.raises(TypeError, match="request_rate_limit"):

        class Bad(Client):
            @GET("/x", request_rate_limit="10/s")
            def get(self) -> bytes: ...

    with pytest.raises(TypeError, match="request_rate_limit"):
        Api(BASE, transport=MockTransport(), request_rate_limit=5)


def test_the_name_is_reserved():
    with pytest.raises(TypeError, match="used by the library"):

        class Taken(Service):
            @GET("/x")
            def request_rate_limit(self) -> bytes: ...


# -- counting -----------------------------------------------------------------


def test_waits_for_room(mock, clock):
    api = make(mock, request_rate_limit=RateLimit(2, per=10))
    for _ in range(5):
        api.get()
    assert waited(clock) == 20


def test_limits_add_up(mock, clock):
    api = make(mock, request_rate_limit=RateLimit(3, per=10))
    api.slow(), api.slow()
    assert waited(clock) == 6
    api.get()
    assert waited(clock) == 6
    api.get()
    assert waited(clock) == 10


def test_several_limits_at_once(mock, clock):
    api = make(
        mock,
        request_rate_limit=[
            RateLimit(2, per=1, max_wait=None),
            RateLimit(3, per=100, max_wait=None),
        ],
    )
    for _ in range(3):
        api.get()
    assert waited(clock) == 1
    api.get()
    assert waited(clock) == 100


def test_a_service_limit_counts_too(mock, clock):
    api = make(mock, request_rate_limit=RateLimit(10, per=100))
    api.reports.get(), api.reports.get(), api.get()
    assert waited(clock) == 4


def test_one_object_counts_once(mock, clock):
    api = make(mock, request_rate_limit=ONE)
    api.shared_a()
    api.shared_b()
    assert waited(clock) == 10


def test_none_on_an_endpoint_takes_every_limit_away(mock, clock):
    api = make(mock, request_rate_limit=ONE)
    for _ in range(3):
        api.free()
    api.get()
    assert waited(clock) == 0


def test_none_on_the_client_keeps_those_of_endpoints(mock, clock):
    class Limited(Api):
        request_rate_limit = ONE

    api = (
        Limited(BASE, transport=mock, request_rate_limit=None)
        if form == "sync"
        else blocking_client(Limited, BASE, transport=mock, request_rate_limit=None)
    )
    api.get(), api.get(), api.slow(), api.slow()
    assert waited(clock) == 6


def test_clients_of_one_class_count_apart(mock, clock):
    class Limited(Api):
        request_rate_limit = ONE

    Limited(BASE, transport=mock).get()
    Limited(BASE, transport=mock).get()
    assert waited(clock) == 0


def test_copies_share_the_counts(mock, clock):
    api = make(mock, request_rate_limit=ONE)
    api.get()
    api.with_options(timeout=3).get()
    assert waited(clock) == 10


def test_shared_limits_count_every_client(mock, clock):
    limit = RateLimit(1, per=10, shared=True)
    make(mock, request_rate_limit=limit).get()
    make(mock, request_rate_limit=limit).get()
    assert waited(clock) == 10


def test_the_counts_of_shared_limits_go_away(mock):
    # A new transport each time, because the requests that a mock keeps
    # lead to the client.
    def fresh():
        return MockTransport().on("GET", "/x", OK)

    for _ in range(30):
        Api(BASE, transport=fresh(), request_rate_limit=RateLimit(1, shared=True)).get()
    gc.collect()
    Api(BASE, transport=fresh(), request_rate_limit=RateLimit(1, shared=True)).get()
    assert len(_rate._shared) <= 2


def test_undeclared_requests_have_the_client_limit(mock, clock):
    api = make(mock, request_rate_limit=ONE)
    api.request("GET", "/x", returns=bytes)
    api.get()
    assert waited(clock) == 10


def test_every_request_counts(mock, clock):
    mock.on("GET", "/x", [MockResponse(302, headers={"Location": "/y"})])
    api = make(mock, request_rate_limit=ONE)
    api.get()
    assert waited(clock) == 10
    mock.on("GET", "/y", [MockResponse(503), OK])
    api.with_options(retry=Retry()).other()  # the 503 and the retry
    assert waited(clock) == 30


def test_requests_to_another_origin_do_not_count(mock, clock):
    mock.on(
        "GET",
        "/x",
        MockResponse(302, headers={"Location": "https://files.example.com/f"}),
    )
    mock.on("GET", "https://files.example.com/f", OK)
    api = make(mock, request_rate_limit=RateLimit(1, per=10))
    assert api.get() == b"ok"
    assert waited(clock) == 0


def test_a_new_clock_forgets_the_old_times(mock):
    api = make(mock, request_rate_limit=RateLimit(1, per=60))
    with fake_clock():
        api.get()
    start = time.monotonic()
    api.get()
    assert time.monotonic() - start < 5


# -- authentication -----------------------------------------------------------


def test_a_login_under_the_same_limit_goes_first(mock, clock):
    api = make(mock, request_rate_limit=ONE)
    api.auth = RefreshingAuth(api.login)
    assert api.get() == b"ok"
    assert waited(clock) == 10
    assert mock.requests[-1].headers["Authorization"] == "Bearer tok"


def test_a_flow_that_logs_in_each_time_ends(mock, clock):
    api = make(mock, request_rate_limit=RateLimit(1, per=1, max_wait=None))
    api.auth = BearerAuth(lambda: api.login())
    assert api.get() == b"ok"


def test_the_request_after_a_401_waits(mock, clock):
    mock.on("GET", "/x", [MockResponse(401), OK])
    tokens = iter(["old", "new"])
    api = make(mock, request_rate_limit=ONE, auth=RefreshingAuth(lambda: next(tokens)))
    assert api.get() == b"ok"
    assert waited(clock) == 10
    assert mock.requests[-1].headers["Authorization"] == "Bearer new"


def test_the_token_after_a_401_is_fetched_after_the_wait(mock, clock):
    mock.on("GET", "/x", [MockResponse(401), OK])
    fetched = []

    def fetch():
        fetched.append(clock.monotonic())
        return f"t{len(fetched)}"

    api = make(mock, request_rate_limit=ONE, auth=RefreshingAuth(fetch))
    start = clock.monotonic()
    assert api.get() == b"ok"
    # A short-lived token would otherwise age during the wait.
    assert [t - start for t in fetched] == [0, 10]


def test_a_second_401_is_returned_at_once(mock, clock):
    mock.on("GET", "/x", MockResponse(401))
    tokens = iter(["old", "new"])
    api = make(mock, request_rate_limit=ONE, auth=RefreshingAuth(lambda: next(tokens)))
    with pytest.raises(HTTPError):
        api.get()
    # One wait, for the request with the new token; none for the final 401.
    assert waited(clock) == 10


def test_a_401_without_a_new_token_does_not_wait(mock, clock):
    mock.on("GET", "/x", MockResponse(401))
    api = make(mock, request_rate_limit=ONE, auth=BearerAuth("tok"))
    with pytest.raises(HTTPError):
        api.get()
    assert waited(clock) == 0


def test_a_slow_flow_takes_no_place_when_the_deadline_passes(mock, clock):
    def slow():
        clock.sleep(2)
        return "t"

    api = make(mock, request_rate_limit=ONE)
    with pytest.raises(DeadlineExceeded):
        api.with_options(deadline=1, auth=RefreshingAuth(slow)).get()
    api.get()
    assert waited(clock) == 2


# -- pauses after a 429 -------------------------------------------------------


def test_a_429_pauses_the_others(mock, clock):
    mock.on("GET", "/x", busy("7"))
    api = make(mock, request_rate_limit=RateLimit(100))
    with pytest.raises(TooManyRequests):
        api.get()
    api.other()
    assert waited(clock) == 7


def test_a_retry_after_a_429_sleeps_once(mock, clock):
    mock.on("GET", "/x", [busy("7"), OK])
    api = make(mock, request_rate_limit=RateLimit(100), retry=Retry())
    assert api.get() == b"ok"
    assert waited(clock) == 7


def test_a_429_without_retry_after_pauses_nothing(mock, clock):
    mock.on("GET", "/x", MockResponse(429))
    api = make(mock, request_rate_limit=RateLimit(100))
    with pytest.raises(TooManyRequests):
        api.get()
    api.other()
    assert waited(clock) == 0


def test_a_pause_is_never_longer_than_max_wait(mock, clock):
    mock.on("GET", "/x", busy("99999999"))
    api = make(mock, request_rate_limit=RateLimit(100))
    with pytest.raises(TooManyRequests):
        api.get()
    api.other()
    assert waited(clock) == 60


def test_max_wait_zero_records_no_pause(mock, clock, caplog):
    mock.on("GET", "/x", busy())
    api = make(mock, request_rate_limit=RateLimit(100, max_wait=0))
    with caplog.at_level(logging.INFO, "wirecall"), pytest.raises(TooManyRequests):
        api.get()
    api.other()
    assert waited(clock) == 0 and "pause" not in caplog.text


def test_a_pause_is_logged_when_it_starts(mock, clock, caplog):
    mock.on("GET", "/x", busy())
    api = make(mock, request_rate_limit=RateLimit(100))
    with caplog.at_level(logging.INFO, "wirecall"), pytest.raises(TooManyRequests):
        api.get()
    assert caplog.text.count("pause for up to 30 s") == 1


def test_a_pause_is_only_extended(clock):
    turn = _rate.Turn(_rate.RateCounts().of([RateLimit(100)]))
    assert turn.pause(30) and not turn.pause(10) and not turn.pause(40)
    assert turn.needs() == 40


def test_a_pause_of_another_fake_clock_is_forgotten(mock):
    mock.on("GET", "/x", busy())
    api = make(mock, request_rate_limit=RateLimit(100))
    with fake_clock() as first:
        first.sleep(50)
        with pytest.raises(TooManyRequests):
            api.get()
    with fake_clock() as second:
        second.sleep(60)
        api.other()
        assert waited(second) == 60


# -- waiting too long ---------------------------------------------------------


def test_max_wait(mock, clock):
    api = make(mock, request_rate_limit=RateLimit(1, per=100))
    api.get()
    with pytest.raises(RateLimitExceeded, match="max_wait") as caught:
        api.get()
    assert "earlier request" not in str(caught.value)
    assert waited(clock) == 0 and len(mock.requests) == 1


def test_max_wait_zero_never_sleeps(mock, clock):
    api = make(mock, request_rate_limit=RateLimit(1, per=0.001, max_wait=0))
    api.get()
    clock.sleep(0.0005)
    with pytest.raises(RateLimitExceeded):
        api.get()


def test_a_redirect_that_waits_too_long_says_so(mock, clock):
    mock.on("POST", "/x", MockResponse(303, headers={"Location": "/y"}))
    api = make(mock, request_rate_limit=RateLimit(1, per=100))
    with pytest.raises(
        RateLimitExceeded, match="an earlier request of this call was sent"
    ):
        api.post(b"data")


def test_the_deadline_comes_first(mock, clock):
    api = make(mock, request_rate_limit=RateLimit(1, per=50))
    api.get()
    with pytest.raises(DeadlineExceeded, match="rate limit"):
        api.with_options(deadline=5).get()
    assert waited(clock) == 0


def test_a_retry_that_would_wait_too_long_keeps_the_answer(mock, clock):
    mock.on("GET", "/x", MockResponse(503))
    api = make(mock, request_rate_limit=RateLimit(1, per=100), retry=Retry())
    with pytest.raises(ServerError):
        api.get()
    assert waited(clock) == 0


def test_rate_limit_exceeded_is_not_retried(mock, clock):
    api = make(mock, request_rate_limit=RateLimit(1, per=100), retry=Retry(attempts=5))
    api.get()
    with pytest.raises(RateLimitExceeded):
        api.get()
    assert len(mock.requests) == 1


# -- real time ----------------------------------------------------------------


def test_threads_and_tasks_never_pass_a_limit():
    limit = RateLimit(10, per=0.2, shared=True)
    sent = []

    class Sync(Client):
        request_rate_limit = limit

        @GET("/x")
        def get(self) -> bytes: ...

    class Async(AsyncClient):
        request_rate_limit = limit

        @GET("/x")
        async def get(self) -> bytes: ...

    class Recording(MockTransport):
        def send(self, request):
            sent.append(time.monotonic())
            return super().send(request)

    class AsyncRecording(AsyncMockTransport):
        async def send(self, request):
            sent.append(time.monotonic())
            return await super().send(request)

    api = Sync(BASE, transport=Recording().on("GET", "/x", OK))

    async def tasks():
        async with Async(BASE, transport=AsyncRecording().on("GET", "/x", OK)) as other:
            await asyncio.gather(*(other.get() for _ in range(40)))

    threads = [threading.Thread(target=api.get) for _ in range(40)]
    threads.append(threading.Thread(target=lambda: asyncio.run(tasks())))
    [t.start() for t in threads], [t.join() for t in threads]
    sent.sort()
    assert len(sent) == 80
    # The limit holds where requests are let through; the transport sees them
    # a moment later.
    assert min(sent[i + 10] - sent[i] for i in range(70)) >= 0.2 - 0.01


def test_cancelling_a_waiting_task_takes_no_place():
    limit = RateLimit(1, per=0.3)

    class Async(AsyncClient):
        request_rate_limit = limit

        @GET("/x")
        async def get(self) -> bytes: ...

    async def main():
        async with Async(
            BASE, transport=AsyncMockTransport().on("GET", "/x", OK)
        ) as api:
            await api.get()
            waiting = asyncio.create_task(api.get())
            await asyncio.sleep(0.05)
            waiting.cancel()
            await asyncio.sleep(0.3)
            start = time.monotonic()
            await api.get()
            return time.monotonic() - start

    assert asyncio.run(main()) < 0.1


def test_each_page_counts(mock, clock):
    class Pages(Client):
        request_rate_limit = ONE

        @GET("/items", pagination=NumberPages("page", items="items", pages="pages"))
        def items(self) -> Paginated[int]: ...

    mock.on(
        "GET",
        "/items",
        [
            MockResponse(json={"items": [1], "pages": 2}),
            MockResponse(json={"items": [2], "pages": 2}),
        ],
    )
    assert list(Pages(BASE, transport=mock).items()) == [1, 2]
    assert waited(clock) == 10


def test_the_two_forms_compare_their_limits():
    class Sync(Client):
        request_rate_limit = RateLimit(5)

        @GET("/x", request_rate_limit=RateLimit(1))
        def get(self) -> bytes: ...

    class Async(AsyncClient):
        request_rate_limit = RateLimit(6)

        @GET("/x", request_rate_limit=RateLimit(2))
        async def get(self) -> bytes: ...

    with pytest.raises(AssertionError) as caught:
        assert_same_api(Sync, Async)
    assert "request_rate_limit" in str(
        caught.value
    ) and "get: request_rate_limit" in str(caught.value)


class _NewRequest:
    """Yields a copy without the deadline, after a slow start."""

    def __init__(self, clock):
        self.clock = clock

    def flow(self, request):
        self.clock.sleep(2)
        fresh = request.copy()
        fresh._deadline = None
        yield fresh


class _Elsewhere:
    """Sends every request to another server."""

    def flow(self, request):
        request.url = "https://other.example.com/moved"
        yield request


def test_an_expired_deadline_raises_even_for_a_new_request(mock, clock):
    api = Api(
        BASE,
        transport=mock,
        request_rate_limit=ONE,
        deadline=1,
        auth=_NewRequest(clock),
    )
    with pytest.raises(DeadlineExceeded):
        api.get()
    assert mock.requests == []


def test_a_request_that_auth_moves_elsewhere_does_not_count(mock, clock):
    mock.on("GET", "https://other.example.com/moved", busy())
    api = Api(BASE, transport=mock, request_rate_limit=ONE, auth=_Elsewhere())
    for _ in range(2):
        with pytest.raises(TooManyRequests):
            api.get()
    api.with_options(auth=None).other()
    assert waited(clock) == 0


def test_a_sequence_that_calls_a_client_does_not_hang(mock):
    other = Api(BASE, transport=mock, request_rate_limit=RateLimit(5))

    class Calling(collections.abc.Sequence):
        def __len__(self):
            return 1

        def __getitem__(self, index):
            if index:
                raise IndexError(index)
            other.get()
            return ONE

    done = []
    thread = threading.Thread(
        target=lambda: done.append(
            Api(BASE, transport=mock, request_rate_limit=Calling()).get()
        ),
        daemon=True,
    )
    thread.start()
    thread.join(5)
    assert done == [b"ok"]


class _NewAfter401:
    """Answers a 401 with a new request without the deadline."""

    def flow(self, request):
        response = yield request
        if response.status_code == 401:
            fresh = request.copy()
            fresh._deadline = None
            yield fresh


def test_a_new_request_after_a_401_keeps_the_deadline(mock, clock):
    mock.on("GET", "/x", [MockResponse(401), OK])
    api = Api(
        BASE,
        transport=mock,
        request_rate_limit=RateLimit(1, per=30),
        deadline=5,
        auth=_NewAfter401(),
    )
    with pytest.raises(DeadlineExceeded):
        api.get()
    assert len(mock.requests) == 1 and waited(clock) == 0


@pytest.mark.parametrize("seconds", ["99999999999", "9" * 400])
def test_a_huge_retry_after_is_capped(mock, clock, seconds):
    mock.on("GET", "/x", busy(seconds))
    api = make(mock, request_rate_limit=RateLimit(100, max_wait=None))
    with pytest.raises(TooManyRequests):
        api.get()
    api.other()
    assert waited(clock) == 86400


def test_a_401_that_cannot_be_sent_again_in_time_is_the_result(mock, clock):
    mock.on("GET", "/x", [MockResponse(401), OK])
    fetched = []

    def fetch():
        fetched.append(1)
        return f"t{len(fetched)}"

    api = make(
        mock,
        request_rate_limit=RateLimit(1, per=10, max_wait=0),
        auth=RefreshingAuth(fetch),
    )
    with pytest.raises(HTTPError) as caught:
        api.get()
    assert caught.value.response.status_code == 401
    # No token is fetched for a request that could not be sent.
    assert fetched == [1]


def test_both_waits_around_a_new_token_count_against_max_wait(mock, clock):
    mock.on("GET", "/x", [MockResponse(401), OK])
    calls = []

    def fetch():
        calls.append(1)
        # The second token comes from a login under the same limit, which takes
        # the place that the first wait found.
        return "t1" if len(calls) == 1 else api.login()

    api = make(
        mock,
        request_rate_limit=RateLimit(1, per=10, max_wait=15),
        auth=RefreshingAuth(fetch),
    )
    with pytest.raises(RateLimitExceeded):
        api.get()
    # 10 s before the token, and not another 10 s after it.
    assert waited(clock) == 10
