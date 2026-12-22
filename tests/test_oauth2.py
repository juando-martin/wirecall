# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""OAuth2 helpers: the token request, its answer, renewal and replaced tokens."""

import asyncio
import base64
import logging
import threading
import time
from urllib.parse import parse_qs

import pytest

from wirecall import (
    GET,
    POST,
    AsyncClient,
    BearerAuth,
    Client,
    ClientCredentials,
    ConnectError,
    RefreshingAuth,
    RefreshToken,
    Retry,
    Token,
    TokenError,
)
from wirecall.testing import AsyncMockTransport, MockResponse, MockTransport, fake_clock

BASE = "https://api.example.com"
TOKEN_URL = "https://auth.example.com/oauth2/token"


class Api(Client):
    @GET("/x")
    def get(self) -> bytes: ...

    @POST("/login", auth=None)
    def log_in(self) -> Token: ...


class AsyncApi(AsyncClient):
    @GET("/x")
    async def get(self) -> bytes: ...


def answer(token="t1", **more):
    return MockResponse(json={"access_token": token, "token_type": "Bearer", **more})


def form(request):
    return {
        name: values[0] for name, values in parse_qs(request.content.decode()).items()
    }


def basic(request):
    value = request.headers["Authorization"]
    assert value.startswith("Basic ")
    return base64.b64decode(value[6:]).decode()


def authorized(*tokens):
    """Answer 200 to the given tokens, and 401 to any other."""

    def respond(request):
        sent = request.headers.get("Authorization", "")
        ok = sent.removeprefix("Bearer ") in tokens
        return MockResponse(content=b"ok") if ok else MockResponse(401)

    return respond


@pytest.fixture
def auth_server():
    return MockTransport()


def credentials(auth_server, **options):
    return ClientCredentials(
        TOKEN_URL, "app", "s3cret", transport=auth_server, **options
    )


# -- the request --------------------------------------------------------------


def test_client_credentials_sends_a_form_with_basic(auth_server):
    auth_server.on("POST", TOKEN_URL, answer())
    token = credentials(auth_server, scope="read write")()
    assert token == Token("t1")
    sent = auth_server.requests[0]
    assert sent.method == "POST" and str(sent.url) == TOKEN_URL
    assert sent.headers["Content-Type"] == "application/x-www-form-urlencoded"
    assert sent.headers["Accept"] == "application/json"
    assert form(sent) == {"grant_type": "client_credentials", "scope": "read write"}
    assert basic(sent) == "app:s3cret"


def test_basic_encodes_the_id_and_the_secret_as_form_values(auth_server):
    auth_server.on("POST", TOKEN_URL, answer())
    ClientCredentials(TOKEN_URL, "a:p p", "s+é/", transport=auth_server)()
    assert basic(auth_server.requests[0]) == "a%3Ap+p:s%2B%C3%A9%2F"


def test_the_id_and_the_secret_can_go_in_the_body(auth_server):
    auth_server.on("POST", TOKEN_URL, answer())
    credentials(auth_server, client_auth="body", params={"audience": "api"})()
    sent = auth_server.requests[0]
    assert "Authorization" not in sent.headers
    assert form(sent) == {
        "grant_type": "client_credentials",
        "client_id": "app",
        "client_secret": "s3cret",
        "audience": "api",
    }


def test_a_public_client_sends_its_id_in_the_body(auth_server):
    auth_server.on("POST", TOKEN_URL, answer())
    RefreshToken(TOKEN_URL, "app", refresh_token="r1", transport=auth_server)()
    sent = auth_server.requests[0]
    assert "Authorization" not in sent.headers
    assert form(sent) == {
        "grant_type": "refresh_token",
        "refresh_token": "r1",
        "client_id": "app",
    }


@pytest.mark.parametrize(
    "url",
    [
        "http://auth.example.com/token",
        "ftp://auth.example.com/t",
        "/token",
        "https://u:p@auth.example.com/t",
        "https://auth.example.com/t#x",
    ],
)
def test_a_token_url_that_puts_the_secret_at_risk_is_refused(url):
    with pytest.raises(ValueError):
        ClientCredentials(url, "app", "secret")


def test_http_needs_to_be_allowed(auth_server):
    auth_server.on("POST", "http://localhost:8080/token", answer())
    helper = ClientCredentials(
        "http://localhost:8080/token",
        "app",
        "s",
        transport=auth_server,
        allow_http=True,
    )
    assert helper().access_token == "t1"


def test_params_cannot_set_the_fields_of_the_helper():
    with pytest.raises(ValueError, match="grant_type"):
        ClientCredentials(TOKEN_URL, "app", "s", params={"grant_type": "password"})


def test_an_async_transport_is_refused():
    with pytest.raises(TypeError, match="sync"):
        ClientCredentials(TOKEN_URL, "app", "s", transport=AsyncMockTransport())


def test_redirects_are_not_followed(auth_server):
    auth_server.on(
        "POST",
        TOKEN_URL,
        MockResponse(307, headers={"Location": "https://evil.example.com/t"}),
    )
    with pytest.raises(TokenError, match="redirect"):
        credentials(auth_server)()
    assert len(auth_server.requests) == 1


def test_a_lost_answer_is_a_transport_error(auth_server):
    auth_server.on("POST", TOKEN_URL, ConnectError("refused"))
    with pytest.raises(ConnectError):
        credentials(auth_server)()


# -- the answer ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        (3600, 3600.0),
        ("3600", 3600.0),
        (1.5, 1.5),
        (0, None),
        (-5, None),
        ("soon", None),
        (True, None),
        ("nan", None),
        (None, None),
    ],
)
def test_expires_in_is_read_with_care(auth_server, value, seconds):
    auth_server.on("POST", TOKEN_URL, answer(expires_in=value))
    assert credentials(auth_server)().expires_in == seconds


@pytest.mark.parametrize("kind", ["bearer", "BEARER", None])
def test_a_bearer_token_type_or_none_is_accepted(auth_server, kind):
    body = {"access_token": "t1"}
    if kind is not None:
        body["token_type"] = kind
    auth_server.on("POST", TOKEN_URL, MockResponse(json=body))
    assert credentials(auth_server)().access_token == "t1"


def test_another_token_type_is_an_error(auth_server):
    auth_server.on("POST", TOKEN_URL, answer(token_type="mac"))
    with pytest.raises(TokenError, match="not a bearer"):
        credentials(auth_server)()


def test_an_error_answer_is_a_token_error(auth_server):
    body = {"error": "invalid_grant", "error_description": "the grant has expired"}
    auth_server.on("POST", TOKEN_URL, MockResponse(400, json=body))
    with pytest.raises(TokenError) as caught:
        RefreshToken(TOKEN_URL, "app", "s", refresh_token="r1", transport=auth_server)()
    error = caught.value
    assert (
        error.error == "invalid_grant" and error.description == "the grant has expired"
    )
    assert str(error).startswith(f"POST {TOKEN_URL}: 400, invalid_grant")
    assert "expired" not in str(error) and error.response.status_code == 400


def test_an_unknown_error_code_is_not_in_the_message(auth_server):
    auth_server.on(
        "POST", TOKEN_URL, MockResponse(400, json={"error": "user_bob_is_banned"})
    )
    with pytest.raises(TokenError) as caught:
        credentials(auth_server)()
    assert caught.value.error == "user_bob_is_banned" and "bob" not in str(caught.value)


def test_an_error_with_status_200_is_a_token_error(auth_server):
    auth_server.on(
        "POST", TOKEN_URL, MockResponse(json={"error": "bad_verification_code"})
    )
    with pytest.raises(TokenError):
        credentials(auth_server)()


@pytest.mark.parametrize(
    "response",
    [
        MockResponse(503, content=b"<html>down</html>"),
        MockResponse(200, content=b""),
        MockResponse(200, content=b"<html>login</html>"),
        MockResponse(200, json=["t1"]),
        MockResponse(200, json={"access_token": ""}),
        MockResponse(200, json={"access_token": 5}),
        MockResponse(200, json={"access_token": "t1", "refresh_token": 5}),
    ],
)
def test_an_answer_without_a_usable_token_is_a_token_error(auth_server, response):
    auth_server.on("POST", TOKEN_URL, response)
    with pytest.raises(TokenError):
        credentials(auth_server)()


def test_a_token_error_is_not_an_http_error():
    from wirecall import HTTPError, WirecallError

    assert issubclass(TokenError, WirecallError) and not issubclass(
        TokenError, HTTPError
    )


# -- secrets ------------------------------------------------------------------


def test_no_secret_in_repr_errors_or_logs(auth_server, caplog):
    url = f"{TOKEN_URL}?key=hidden1"
    auth_server.on("POST", url, MockResponse(400, json={"error": "invalid_client"}))
    helper = RefreshToken(
        url, "app", "hidden2", refresh_token="hidden3", transport=auth_server
    )
    with (
        caplog.at_level(logging.DEBUG, logger="wirecall"),
        pytest.raises(TokenError) as caught,
    ):
        helper()
    shown = " ".join([repr(helper), str(caught.value), caplog.text])
    assert "app" in repr(helper)
    for secret in ("hidden1", "hidden2", "hidden3"):
        assert secret not in shown
    token = Token("hidden4", 60, "hidden5")
    assert "hidden" not in repr(token)


# -- renewal ------------------------------------------------------------------


def test_a_token_is_renewed_before_it_expires(mock, auth_server, clock):
    auth_server.on(
        "POST",
        TOKEN_URL,
        [answer("t1", expires_in=3600), answer("t2", expires_in=3600)],
    )
    mock.on("GET", "/x", authorized("t1", "t2"))
    api = Api(BASE, transport=mock, auth=RefreshingAuth(credentials(auth_server)))
    api.get()
    clock.advance(3539)
    api.get()
    assert len(auth_server.requests) == 1
    clock.advance(1)
    api.get()
    assert len(auth_server.requests) == 2
    assert mock.requests[-1].headers["Authorization"] == "Bearer t2"


@pytest.mark.parametrize(("life", "renew"), [(300, 270), (10, 9), (3600, 3540)])
def test_the_margin_is_a_tenth_but_at_most_a_minute(mock, clock, life, renew):
    tokens = iter(range(100))
    auth = RefreshingAuth(lambda: Token(f"t{next(tokens)}", life))
    mock.on("GET", "/x", MockResponse(content=b"ok"))
    api = Api(BASE, transport=mock, auth=auth)
    api.get()
    clock.advance(renew - 0.001)
    api.get()
    assert mock.requests[-1].headers["Authorization"] == "Bearer t0"
    clock.advance(0.001)
    api.get()
    assert mock.requests[-1].headers["Authorization"] == "Bearer t1"


def test_life_counts_from_before_the_request(mock, clock):
    def slow():
        clock.advance(100)
        return Token("t", 300)

    auth = RefreshingAuth(slow)
    mock.on("GET", "/x", MockResponse(content=b"ok"))
    api = Api(BASE, transport=mock, auth=auth)
    api.get()
    clock.advance(170)
    calls = []
    auth._source = lambda: calls.append(1) or Token("u", 300)
    api.get()
    assert calls == [1]


def test_a_token_just_fetched_is_used_however_old(mock, clock):
    def slow():
        clock.advance(20)
        return Token("t", 10)

    mock.on("GET", "/x", MockResponse(content=b"ok"))
    api = Api(BASE, transport=mock, auth=RefreshingAuth(slow))
    assert api.get() == b"ok"
    assert len(mock.requests) == 1


def test_without_expiry_only_a_401_renews(mock, clock):
    tokens = iter(["t1", "t2"])
    mock.on("GET", "/x", authorized("t2"))
    api = Api(BASE, transport=mock, auth=RefreshingAuth(lambda: Token(next(tokens))))
    clock.advance(10**6)
    assert api.get() == b"ok"
    assert [r.headers["Authorization"] for r in mock.requests] == [
        "Bearer t1",
        "Bearer t2",
    ]


def test_the_same_token_twice_does_not_fetch_again_for_each_waiting_call(mock):
    fetched = []
    gate = threading.Event()

    def fetch():
        fetched.append(1)
        gate.wait(5)
        return Token("same")

    auth = RefreshingAuth(fetch)
    auth._keep("same", 0.0, fake_clock_dummy())
    mock.on("GET", "/x", authorized("other"))
    # After a 401 for "same", one fetch serves every thread, even if it
    # returns the same text again.
    results = []
    api = Api(BASE, transport=mock, auth=auth)

    def call():
        try:
            api.get()
        except Exception as error:
            results.append(type(error).__name__)

    threads = [threading.Thread(target=call) for _ in range(5)]
    for thread in threads:
        thread.start()
    while len(mock.requests) < 5 and all(t.is_alive() for t in threads):
        time.sleep(0.001)
    gate.set()
    for thread in threads:
        thread.join(5)
    assert len(fetched) == 1
    assert results == ["Unauthorized"] * 5


def fake_clock_dummy():
    from wirecall._clock import get_clock

    return get_clock()


def test_a_token_measured_by_another_clock_has_no_known_expiry(mock):
    tokens = iter(["t1", "t2"])
    auth = RefreshingAuth(lambda: Token(next(tokens), 60))
    mock.on("GET", "/x", MockResponse(content=b"ok"))
    api = Api(BASE, transport=mock, auth=auth)
    with fake_clock():
        api.get()
    with fake_clock() as clock:
        clock.advance(10**6)
        api.get()
    assert {r.headers["Authorization"] for r in mock.requests} == {"Bearer t1"}


def test_an_endpoint_can_return_a_token(mock):
    mock.on(
        "POST",
        "/login",
        json={
            "access_token": "t1",
            "token_type": "bearer",
            "expires_in": 60,
            "scope": "x",
        },
    )
    token = Api(BASE, transport=mock).log_in()
    assert token == Token("t1", 60)


def test_bearer_auth_refuses_a_token():
    mock = MockTransport().on("GET", "/x", content=b"ok")
    api = Api(BASE, transport=mock, auth=BearerAuth(lambda: Token("t")))
    with pytest.raises(TypeError, match="RefreshingAuth"):
        api.get()


def test_an_empty_access_token_is_refused(mock):
    mock.on("GET", "/x", content=b"ok")
    api = Api(BASE, transport=mock, auth=RefreshingAuth(lambda: Token("")))
    with pytest.raises(TypeError, match="access_token"):
        api.get()


def test_a_failed_fetch_is_retried_by_the_policy_of_the_call(mock, auth_server, clock):
    auth_server.on("POST", TOKEN_URL, [ConnectError("down"), answer()])
    mock.on("GET", "/x", authorized("t1"))
    api = Api(
        BASE,
        transport=mock,
        auth=RefreshingAuth(credentials(auth_server)),
        retry=Retry(),
    )
    assert api.get() == b"ok"
    assert len(auth_server.requests) == 2


def test_a_token_error_is_not_retried(mock, auth_server, clock):
    auth_server.on("POST", TOKEN_URL, MockResponse(503))
    mock.on("GET", "/x", content=b"ok")
    api = Api(
        BASE,
        transport=mock,
        auth=RefreshingAuth(credentials(auth_server)),
        retry=Retry(),
    )
    with pytest.raises(TokenError):
        api.get()
    assert len(auth_server.requests) == 1


def test_async_clients_use_the_helpers(auth_server):
    auth_server.on("POST", TOKEN_URL, [answer("t1", expires_in=3600)])
    mock = AsyncMockTransport().on("GET", "/x", authorized("t1"))
    auth = RefreshingAuth(credentials(auth_server))

    async def main():
        async with AsyncApi(BASE, transport=mock, auth=auth) as api:
            return await asyncio.gather(*(api.get() for _ in range(5)))

    assert asyncio.run(main()) == [b"ok"] * 5
    assert len(auth_server.requests) == 1


# -- replaced refresh tokens --------------------------------------------------


def refresher(auth_server, saved, **options):
    return RefreshToken(
        TOKEN_URL,
        "app",
        "s",
        refresh_token="r1",
        save=saved.append,
        transport=auth_server,
        **options,
    )


def test_a_replaced_refresh_token_is_kept_and_saved(auth_server):
    saved = []
    auth_server.on(
        "POST",
        TOKEN_URL,
        [
            answer("t1", refresh_token="r2"),
            answer("t2", refresh_token="r2"),
            answer("t3"),
        ],
    )
    helper = refresher(auth_server, saved)
    assert helper().access_token == "t1"
    assert saved == ["r2"]
    helper._number = -1  # as if no call had just renewed
    helper()
    helper._number = -2
    helper()
    assert [form(r)["refresh_token"] for r in auth_server.requests] == [
        "r1",
        "r2",
        "r2",
    ]
    assert saved == ["r2"]


def test_the_new_refresh_token_is_saved_before_the_access_token_is_used(
    mock, auth_server
):
    events = []
    auth_server.on("POST", TOKEN_URL, answer("t1", refresh_token="r2"))

    def respond(request):
        events.append("sent")
        return MockResponse(content=b"ok")

    mock.on("GET", "/x", respond)
    helper = RefreshToken(
        TOKEN_URL,
        "app",
        "s",
        refresh_token="r1",
        save=lambda t: events.append(t),
        transport=auth_server,
    )
    Api(BASE, transport=mock, auth=RefreshingAuth(helper)).get()
    assert events == ["r2", "sent"]


def test_a_failing_save_raises_and_is_tried_again_first(auth_server):
    attempts = []

    def save(token):
        attempts.append(token)
        if len(attempts) == 1:
            raise OSError("disk full")

    auth_server.on("POST", TOKEN_URL, [answer("t1", refresh_token="r2"), answer("t2")])
    helper = RefreshToken(
        TOKEN_URL, "app", "s", refresh_token="r1", save=save, transport=auth_server
    )
    with pytest.raises(OSError):
        helper()
    helper._number = -1
    assert helper().access_token == "t2"
    assert attempts == ["r2", "r2"]
    assert form(auth_server.requests[1])["refresh_token"] == "r2"


def test_a_failing_save_stops_before_the_next_request(auth_server):
    def save(token):
        raise OSError("disk full")

    auth_server.on("POST", TOKEN_URL, answer("t1", refresh_token="r2"))
    helper = RefreshToken(
        TOKEN_URL, "app", "s", refresh_token="r1", save=save, transport=auth_server
    )
    for _ in range(3):
        helper._number = -1
        with pytest.raises(OSError):
            helper()
    assert len(auth_server.requests) == 1


def test_a_replaced_token_is_saved_even_if_the_answer_is_wrong(auth_server):
    saved = []
    auth_server.on(
        "POST", TOKEN_URL, answer("t1", refresh_token="r2", token_type="mac")
    )
    with pytest.raises(TokenError):
        refresher(auth_server, saved)()
    assert saved == ["r2"]


def test_renewals_that_wait_use_the_token_of_the_first(auth_server):
    saved = []
    gate = threading.Event()
    calls = []

    def respond(request):
        calls.append(1)
        gate.wait(5)
        return answer(f"t{len(calls)}", refresh_token=f"r{len(calls) + 1}")

    auth_server.on("POST", TOKEN_URL, respond)
    helper = refresher(auth_server, saved)
    results = []
    threads = [
        threading.Thread(target=lambda: results.append(helper().access_token))
        for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    time.sleep(0.1)  # until every thread waits for the lock
    gate.set()
    for thread in threads:
        thread.join(5)
    assert len(calls) == 1 and results == ["t1"] * 4 and saved == ["r2"]


def test_two_event_loops_send_the_replaced_token(auth_server):
    saved = []
    auth_server.on(
        "POST",
        TOKEN_URL,
        [answer("t1", refresh_token="r2"), answer("t2", refresh_token="r3")],
    )
    auth = RefreshingAuth(refresher(auth_server, saved))
    mock = AsyncMockTransport().on("GET", "/x", authorized("t1", "t2"))

    async def main():
        async with AsyncApi(BASE, transport=mock, auth=auth) as api:
            return await api.get()

    assert asyncio.run(main()) == b"ok"
    auth._kept = None  # a new loop that has no token yet
    assert asyncio.run(main()) == b"ok"
    assert [form(r)["refresh_token"] for r in auth_server.requests] == ["r1", "r2"]
    assert saved == ["r2", "r3"]


def test_save_cannot_be_async():
    async def save(token):
        pass

    with pytest.raises(TypeError, match="async"):
        RefreshToken(TOKEN_URL, "app", refresh_token="r1", save=save)


def test_an_empty_refresh_token_is_refused():
    with pytest.raises(ValueError):
        RefreshToken(TOKEN_URL, "app", refresh_token="")


def test_a_huge_expires_in_counts_as_unknown(auth_server):
    auth_server.on(
        "POST",
        TOKEN_URL,
        MockResponse(
            content=b'{"access_token": "t1", "expires_in": 1' + b"0" * 400 + b"}"
        ),
    )
    assert credentials(auth_server)().expires_in is None


def test_a_call_that_waited_still_saves_first(auth_server):
    attempts = []

    def save(token):
        attempts.append(token)
        if len(attempts) == 1:
            raise OSError("disk full")

    auth_server.on("POST", TOKEN_URL, answer("t1", refresh_token="r2"))
    helper = RefreshToken(
        TOKEN_URL, "app", "s", refresh_token="r1", save=save, transport=auth_server
    )
    with pytest.raises(OSError):
        helper()
    real = helper._lock

    class Meanwhile:
        """Another call gets a token while this one waits for the lock."""

        def __enter__(self):
            real.__enter__()
            helper._number += 1
            helper._last = Token("other")

        def __exit__(self, *exc):
            return real.__exit__(*exc)

    helper._lock = Meanwhile()
    assert helper() == Token("other")
    assert attempts == ["r2", "r2"]


def test_fetches_get_numbers_that_no_two_share(mock):
    auth = RefreshingAuth(lambda: "t")
    from wirecall._clock import get_clock

    numbers = set()
    threads = [
        threading.Thread(
            target=lambda: numbers.add(auth._keep("t", 0.0, get_clock()).number)
        )
        for _ in range(50)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(numbers) == 50


def test_an_endpoint_accepts_expires_in_as_text(mock, clock):
    mock.on("POST", "/login", json={"access_token": "t1", "expires_in": "100"})
    api = Api(BASE, transport=mock)
    token = api.log_in()
    assert token == Token("t1", "100")
    tokens = iter([token, Token("t2")])
    mock.on("GET", "/x", content=b"ok")
    api.auth = RefreshingAuth(lambda: next(tokens))
    api.get()
    clock.advance(90)
    api.get()
    assert mock.requests[-1].headers["Authorization"] == "Bearer t2"


@pytest.mark.parametrize(("life", "left", "posts"), [(60, 20, 1), (30, 30, 2)])
def test_a_call_that_waited_gets_the_life_that_the_token_has_left(
    auth_server, clock, life, left, posts
):
    def slow(request):
        clock.advance(40)  # the answer takes 40 s
        return answer("t1", expires_in=life)

    auth_server.on("POST", TOKEN_URL, slow)
    helper = RefreshToken(
        TOKEN_URL, "app", "s", refresh_token="r1", transport=auth_server
    )
    real = helper._lock

    class Meanwhile:
        """Another call fetches while this one waits for the lock."""

        def __enter__(self):
            helper._lock = real
            helper()
            real.__enter__()

        def __exit__(self, *exc):
            return real.__exit__(*exc)

    helper._lock = Meanwhile()
    token = helper()
    assert token.access_token == "t1" and token.expires_in == pytest.approx(left)
    # A token that expired while the call waited is not used: the call fetches its own.
    assert len(auth_server.requests) == posts
    # The call that fetched gets it as it came.
    assert helper._last.expires_in == life
