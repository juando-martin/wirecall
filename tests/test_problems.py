# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Problem details of RFC 9457 in errors."""

import copy
import dataclasses
import json
import pickle
from dataclasses import dataclass

import anyio
import pytest

from wirecall import (
    GET,
    AsyncClient,
    Client,
    HTTPError,
    Json,
    NotFound,
    PartialError,
    Problem,
    Response,
    ServerError,
)
from wirecall._errors import read_problem
from wirecall.testing import AsyncMockTransport, MockTransport

PROBLEM = {
    "type": "https://example.com/probs/out-of-credit",
    "title": "You do not have enough credit.",
    "status": 403,
    "detail": "Your balance is 30, but that costs 50.",
    "instance": "/account/12345",
    "balance": 30,
    "accounts": ["/account/12345", "/account/67890"],
}
MEDIA = {"content-type": "application/problem+json"}


class OutOfCredit(HTTPError):
    """No credit left."""


class Bank(Client):
    base_url = "https://bank.example"
    errors = {
        404: NotFound,
        "https://example.com/probs/out-of-credit": OutOfCredit,
    }

    @GET("/pay")
    def pay(self) -> None: ...


def failure(body, status=403, headers=MEDIA, client=Bank):
    mock = MockTransport()
    content = body if isinstance(body, bytes) else json.dumps(body).encode()
    mock.on("GET", "/pay", status=status, content=content, headers=headers)
    with pytest.raises(HTTPError) as caught:
        client(transport=mock).pay()
    return caught.value


def test_a_problem_is_read_from_its_media_type():
    error = failure(PROBLEM)
    assert error.problem == Problem(
        type="https://example.com/probs/out-of-credit",
        title="You do not have enough credit.",
        status=403,
        detail="Your balance is 30, but that costs 50.",
        instance="/account/12345",
        extensions={
            "balance": 30,
            "accounts": ["/account/12345", "/account/67890"],
        },
    )
    assert error.message == "Your balance is 30, but that costs 50."


def test_the_media_type_is_compared_without_case_and_parameters():
    headers = {"content-type": "Application/Problem+JSON; charset=utf-8"}
    assert failure(PROBLEM, headers=headers).problem is not None


def test_plain_json_is_not_a_problem():
    error = failure(
        {"type": "invalid_request_error", "message": "no"},
        status=400,
        headers={"content-type": "application/json"},
    )
    assert error.problem is None
    assert error.message == "no"


def test_members_of_the_wrong_type_are_left_out():
    problem = failure(
        {"type": 5, "title": ["x"], "status": "403", "detail": None, "instance": True},
        status=400,
    ).problem
    assert problem == Problem(extensions={})


def test_a_status_that_is_a_boolean_is_left_out():
    assert failure({"status": True}, status=400).problem == Problem()


def test_a_body_that_is_not_an_object_gives_none():
    assert failure([1, 2], status=400).problem is None
    assert failure(b"not json", status=400).problem is None
    assert failure(b"", status=400).problem is None


def test_a_cut_body_gives_none_even_if_it_is_valid_json(monkeypatch):
    from wirecall import _messages

    monkeypatch.setattr(_messages, "ERROR_BODY_LIMIT", 2)
    # The first two bytes are a valid object.
    error = failure(b'{}   "rest"', status=400)
    assert error.response.content == b"{}"
    assert error.problem is None


def test_a_body_that_fills_the_limit_exactly_counts_as_cut(monkeypatch):
    """Waiting to see whether more comes could hang, so reading stops there."""
    from wirecall import _messages

    monkeypatch.setattr(_messages, "ERROR_BODY_LIMIT", 2)
    mock = MockTransport()
    # Reading one more piece would raise, and leave the body empty.
    mock.on(
        "GET", "/pay", status=400, content=[b"{}", OSError("never read")], headers=MEDIA
    )
    with pytest.raises(HTTPError) as caught:
        Bank(transport=mock).pay()
    assert caught.value.response.content == b"{}"
    assert caught.value.problem is None


def test_errors_finds_the_problem_type_before_the_status():
    error = failure({**PROBLEM, "status": 404}, status=404)
    assert type(error) is OutOfCredit
    assert error.problem.status == 404


def test_errors_falls_back_to_the_status():
    other = {**PROBLEM, "type": "https://example.com/probs/other"}
    assert type(failure(other, status=404)) is NotFound
    assert type(failure(other, status=500)) is ServerError


def test_a_problem_type_without_the_media_type_is_not_mapped():
    error = failure(PROBLEM, status=403, headers={"content-type": "application/json"})
    assert type(error) is not OutOfCredit


def test_the_body_is_parsed_once(monkeypatch):
    from wirecall import _errors

    calls = []
    loads = json.loads
    monkeypatch.setattr(_errors.json, "loads", lambda *a: calls.append(1) or loads(*a))
    error = failure(PROBLEM)
    assert error.problem is error.problem
    assert len(calls) == 1


@pytest.mark.parametrize(
    "key, message",
    [
        ("about:blank", "about:blank"),
        ("", "problem type"),
        (200, "status from 300"),
        (600, "status from 300"),
        (True, "status from 300"),
        (4.0, "status from 300"),
    ],
)
def test_bad_keys_of_errors(key, message):
    with pytest.raises(TypeError, match=message):

        class Api(Client):
            errors = {key: OutOfCredit}


def test_a_value_of_errors_must_be_an_http_error():
    with pytest.raises(TypeError, match="subclass of HTTPError"):

        class Api(Client):
            errors = {404: ValueError}


def test_error_models_give_typed_extensions():
    @dataclass
    class Credit:
        balance: int

    class Typed(Bank):
        error_models = {403: Credit}

    error = failure(PROBLEM, client=Typed)
    assert error.body == Credit(30)
    assert error.problem.extensions["balance"] == 30


def test_the_text_of_the_error_leaves_the_problem_out():
    assert "credit" not in str(failure(PROBLEM)).lower()


def test_async_clients_read_problems_too():
    class AsyncBank(AsyncClient):
        base_url = "https://bank.example"
        errors = {"https://example.com/probs/out-of-credit": OutOfCredit}

        @GET("/pay")
        async def pay(self) -> None: ...

    async def main():
        mock = AsyncMockTransport()
        mock.on("GET", "/pay", status=403, json=PROBLEM, headers=MEDIA)
        with pytest.raises(OutOfCredit) as caught:
            await AsyncBank(transport=mock).pay()
        return caught.value.problem

    assert anyio.run(main).detail == PROBLEM["detail"]


def test_a_problem_can_be_hashed():
    problem = failure(PROBLEM).problem
    assert {problem: 1}[problem] == 1


def test_a_body_nested_too_deeply_gives_the_error_still():
    @dataclass
    class Model:
        a: int

    class Deep(Bank):
        error_models = {400: Model}

    deep = b"[" * 200_000 + b"]" * 200_000
    error = failure(deep, status=400, client=Deep)
    assert type(error).__name__ == "BadRequest"
    assert (error.problem, error.data, error.message, error.body) == (None,) * 4


def test_a_success_body_nested_too_deeply_is_a_decode_error():
    from wirecall import DecodeError

    class Api(Client):
        base_url = "https://x.example"

        @GET("/x")
        def x(self) -> list: ...

    mock = MockTransport()
    mock.on("GET", "/x", content=b"[" * 200_000 + b"]" * 200_000)
    with pytest.raises(DecodeError):
        Api(transport=mock).x()
    with pytest.raises(DecodeError):
        Response(200, content=b"[" * 200_000 + b"]" * 200_000).json()


def test_middleware_raises_with_the_errors_of_the_client():
    from wirecall import Middleware

    raised = []

    class Strict(Middleware):
        def call(self, request, *, stream):
            response = yield request
            try:
                response.raise_for_status()
            except HTTPError as error:
                raised.append(type(error))
                raise

    mock = MockTransport()
    mock.on(
        "GET", "/pay", status=403, content=json.dumps(PROBLEM).encode(), headers=MEDIA
    )
    with pytest.raises(OutOfCredit):
        Bank(transport=mock, middleware=(Strict(),)).pay()
    assert raised == [OutOfCredit]


def test_a_problem_can_be_copied_and_pickled():
    problem = read_problem(
        Response(
            400,
            {"Content-Type": "application/problem+json"},
            b'{"title": "no", "balance": 30}',
        )
    )
    assert problem is not None and problem.extensions == {"balance": 30}
    assert copy.deepcopy(problem) == problem
    assert dataclasses.asdict(problem)["extensions"] == {"balance": 30}
    error = pickle.loads(pickle.dumps(PartialError(None, [problem])))
    assert error.failures == [problem]


def test_a_body_nested_too_deeply_is_not_text():
    class Api(Client):
        base_url = "https://x.test"
        error_models = {400: Json[str]}

        @GET("/")
        def f(self) -> None: ...

    deep = b"[" * 200_000 + b"]" * 200_000
    mock = MockTransport().on("GET", "/", status=400, content=deep)
    with pytest.raises(HTTPError) as caught:
        Api(transport=mock).f()
    assert caught.value.body is None
