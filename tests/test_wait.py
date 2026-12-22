# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Waiters: calling until a condition holds."""

import asyncio
import io
import warnings
from typing import Optional

import pytest

from wirecall import (
    GET,
    AsyncClient,
    AsyncResponse,
    AsyncStream,
    ByteStream,
    Client,
    JsonObject,
    Response,
    ServerError,
    Stream,
    WaitTimeout,
    WithResponse,
    async_wait_until,
    wait_until,
)
from wirecall.testing import AsyncMockTransport, MockResponse, MockTransport

BASE = "https://api.example.com"


class Jobs(Client):
    @GET("/jobs/1")
    def get(self) -> JsonObject: ...

    @GET("/jobs/1")
    def get_response(self) -> Response: ...

    @GET("/jobs/1")
    def get_with(self) -> WithResponse[JsonObject]: ...

    @GET("/jobs/1", none_on=404)
    def find(self) -> Optional[JsonObject]: ...

    @GET("/jobs/1")
    def lines(self) -> Stream[str]: ...

    @GET("/jobs/1")
    def file(self) -> ByteStream: ...


class AsyncJobs(AsyncClient):
    @GET("/jobs/1")
    async def get(self) -> JsonObject: ...

    @GET("/jobs/1")
    async def get_response(self) -> AsyncResponse: ...


def statuses(*names, headers=None):
    return [
        MockResponse(json={"status": name}, headers=headers or {}) for name in names
    ]


def finished(job):
    return job["status"] != "running"


def times(clock):
    return [round(seconds, 6) for seconds in clock.sleeps]


@pytest.fixture
def jobs(mock):
    return Jobs(BASE, transport=mock)


def wait(call, *, form, **options):
    """Run wait_until, or async_wait_until on an async client."""
    if form == "sync":
        return wait_until(call, options.pop("done", finished), **options)
    return asyncio.run(async_wait_until(call, options.pop("done", finished), **options))


@pytest.fixture(params=["sync", "async"])
def form(request):
    return request.param


@pytest.fixture
def api(form):
    if form == "sync":
        mock = MockTransport()
        return Jobs(BASE, transport=mock), mock
    mock = AsyncMockTransport()
    return AsyncJobs(BASE, transport=mock), mock


# -- the loop -----------------------------------------------------------------


def test_it_calls_until_the_condition_holds(api, form, clock):
    client, mock = api
    mock.on("GET", "/jobs/1", statuses("running", "running", "failed"))
    job = wait(client.get, form=form, interval=2, deadline=60)
    assert job == {"status": "failed"}
    assert len(mock.requests) == 3 and times(clock) == [2, 2]


def test_the_first_call_is_made_at_once(api, form, clock):
    client, mock = api
    mock.on("GET", "/jobs/1", statuses("done"))
    assert wait(client.get, form=form, interval=2, deadline=0) == {"status": "done"}
    assert clock.sleeps == []


def test_a_deadline_of_zero_gives_up_after_one_call(api, form, clock):
    client, mock = api
    mock.on("GET", "/jobs/1", statuses("running"))
    with pytest.raises(WaitTimeout) as caught:
        wait(client.get, form=form, interval=2, deadline=0)
    assert caught.value.calls == 1 and caught.value.last == {"status": "running"}
    assert caught.value.seconds == 0


def test_the_last_look_is_at_the_deadline(api, form, clock):
    client, mock = api
    mock.on("GET", "/jobs/1", statuses("running"))
    with pytest.raises(WaitTimeout) as caught:
        wait(client.get, form=form, interval=60, deadline=5)
    assert times(clock) == [5] and caught.value.calls == 2
    assert "2 calls in 5 s" in str(caught.value) and "running" not in str(caught.value)


def test_the_interval_doubles_up_to_the_maximum(api, form, clock):
    client, mock = api
    mock.on("GET", "/jobs/1", statuses(*["running"] * 6, "done"))
    wait(client.get, form=form, interval=1, max_interval=10, deadline=None)
    assert times(clock) == [1, 2, 4, 8, 10, 10]


def test_without_a_deadline_it_waits_for_ever(api, form, clock):
    client, mock = api
    mock.on("GET", "/jobs/1", statuses(*["running"] * 50, "done"))
    assert wait(client.get, form=form, interval=3600, deadline=None) == {
        "status": "done"
    }
    assert len(clock.sleeps) == 50


def test_a_late_sleep_still_gets_its_look(jobs, mock, clock):
    mock.on("GET", "/jobs/1", statuses("running", "done"))
    real = clock.sleep

    def late(seconds):
        real(seconds + 10)

    clock.sleep = late
    assert wait_until(jobs.get, finished, interval=5, deadline=5) == {"status": "done"}


def test_errors_end_the_wait(api, form, clock):
    client, mock = api
    mock.on("GET", "/jobs/1", [MockResponse(500)])
    with pytest.raises(ServerError):
        wait(client.get, form=form, interval=1, deadline=10)
    with pytest.raises(ZeroDivisionError):
        mock.on("GET", "/jobs/1", statuses("running"))
        wait(client.get, form=form, interval=1, deadline=10, done=lambda job: 1 / 0)


def test_a_missing_object_needs_only_none_on(jobs, mock, clock):
    mock.on("GET", "/jobs/1", [MockResponse(404), *statuses("done")])
    job = wait_until(jobs.find, lambda job: job is not None, interval=1, deadline=10)
    assert job == {"status": "done"}


def test_failures_can_be_caught_in_call(jobs, mock, clock):
    mock.on("GET", "/jobs/1", [MockResponse(503), *statuses("done")])

    def find():
        try:
            return jobs.get()
        except ServerError:
            return None

    assert wait_until(find, lambda job: job is not None, interval=1, deadline=10) == {
        "status": "done"
    }


def test_done_is_taken_by_its_truth(jobs, mock, clock):
    mock.on("GET", "/jobs/1", statuses("running", "done"))
    seen = iter(["", "x"])
    assert wait_until(jobs.get, lambda job: next(seen), interval=1, deadline=10) == {
        "status": "done"
    }


# -- Retry-After --------------------------------------------------------------


@pytest.mark.parametrize("kind", ["get_response", "get_with"])
def test_retry_after_is_a_minimum(jobs, mock, clock, kind):
    mock.on(
        "GET",
        "/jobs/1",
        [
            *statuses("running", headers={"Retry-After": "7"}),
            *statuses("running", headers={"Retry-After": "1"}),
            *statuses("done"),
        ],
    )
    call = getattr(jobs, kind)

    def body(result):
        return result.json() if isinstance(result, Response) else result.data

    wait_until(call, lambda result: finished(body(result)), interval=3, deadline=60)
    assert times(clock) == [7, 3]


def test_retry_after_in_an_async_response(clock):
    mock = AsyncMockTransport().on(
        "GET",
        "/jobs/1",
        [*statuses("running", headers={"Retry-After": "7"}), *statuses("done")],
    )
    api = AsyncJobs(BASE, transport=mock)

    async def main():
        async with api:
            return await async_wait_until(
                api.get_response,
                lambda r: r.json()["status"] == "done",
                interval=1,
                deadline=60,
            )

    asyncio.run(main())
    assert times(clock) == [7]


def test_retry_after_beyond_the_deadline_gives_up_at_once(jobs, mock, clock):
    mock.on("GET", "/jobs/1", statuses("running", headers={"Retry-After": "600"}))
    with pytest.raises(WaitTimeout, match="600 s"):
        wait_until(jobs.get_response, lambda r: False, interval=1, deadline=20)
    assert clock.sleeps == [] and len(mock.requests) == 1


def test_a_huge_retry_after_sleeps_a_day_at_most(jobs, mock, clock):
    mock.on(
        "GET",
        "/jobs/1",
        [*statuses("running", headers={"Retry-After": "9" * 400}), *statuses("done")],
    )
    wait_until(
        jobs.get_response,
        lambda r: r.json()["status"] == "done",
        interval=1,
        deadline=None,
    )
    assert times(clock) == [86400]


def test_a_huge_retry_after_is_compared_uncut(jobs, mock, clock):
    mock.on("GET", "/jobs/1", statuses("running", headers={"Retry-After": "172800"}))
    with pytest.raises(WaitTimeout):
        wait_until(jobs.get_response, lambda r: False, interval=1, deadline=100000)
    assert clock.sleeps == []


# -- mistakes -----------------------------------------------------------------


def test_an_async_call_in_wait_until_is_refused(clock):
    api = AsyncJobs(BASE, transport=AsyncMockTransport())
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(TypeError, match="async_wait_until"):
            wait_until(api.get, finished, interval=1, deadline=10)


def test_a_sync_call_in_async_wait_until_is_refused(jobs, mock, clock):
    mock.on("GET", "/jobs/1", statuses("done"))
    with pytest.raises(TypeError, match="use wait_until"):
        asyncio.run(async_wait_until(jobs.get, finished, interval=1, deadline=10))


def test_an_async_done_is_refused():
    async def done(job):
        return True

    with pytest.raises(TypeError, match="done cannot be async"):
        wait_until(lambda: 1, done, interval=1, deadline=10)


def test_a_done_that_returns_an_awaitable_is_refused():
    async def check():
        return True

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(TypeError, match="done cannot be async"):
            wait_until(lambda: 1, lambda job: check(), interval=1, deadline=10)


def test_a_future_is_refused_without_closing_it():
    async def main():
        future = asyncio.get_running_loop().create_future()
        with pytest.raises(TypeError):
            wait_until(lambda: 1, lambda job: future, interval=1, deadline=10)
        assert not future.done()

    asyncio.run(main())


@pytest.mark.parametrize(
    "kind", ["get_response_stream", "lines", "file", "with_stream"]
)
def test_a_stream_is_closed_and_refused(mock, clock, kind):
    class Streams(Jobs):
        @GET("/jobs/1", stream=True)
        def get_response_stream(self) -> Response: ...

        @GET("/jobs/1")
        def with_stream(self) -> WithResponse[ByteStream]: ...

    mock.on("GET", "/jobs/1", content=b"running\n")
    api = Streams(BASE, transport=mock)
    results = []

    def call():
        results.append(getattr(api, kind)())
        return results[-1]

    with pytest.raises(TypeError, match="stream"):
        wait_until(call, lambda r: False, interval=1, deadline=10)
    result = results[0]
    target = result.data if isinstance(result, WithResponse) else result
    assert target.closed if isinstance(target, io.IOBase) else target._closed


def test_a_sync_stream_in_async_wait_until_is_closed(mock):
    mock.on("GET", "/jobs/1", content=b"x\n")
    api = Jobs(BASE, transport=mock)
    opened = []

    def call():
        opened.append(api.lines())
        return opened[-1]

    with pytest.raises(TypeError, match="use wait_until"):
        asyncio.run(async_wait_until(call, finished, interval=1, deadline=10))
    assert opened[0]._closed


@pytest.mark.parametrize(
    ("options", "error"),
    [
        ({"interval": 0, "deadline": 10}, ValueError),
        ({"interval": -1, "deadline": 10}, ValueError),
        ({"interval": float("inf"), "deadline": 10}, ValueError),
        ({"interval": float("nan"), "deadline": 10}, ValueError),
        ({"interval": 86401, "deadline": 10}, ValueError),
        ({"interval": True, "deadline": 10}, TypeError),
        ({"interval": "1", "deadline": 10}, TypeError),
        ({"interval": 1, "deadline": -1}, ValueError),
        ({"interval": 1, "deadline": float("inf")}, ValueError),
        ({"interval": 2, "deadline": 10, "max_interval": 1}, ValueError),
        ({"interval": 2, "deadline": 10, "max_interval": 86401}, ValueError),
    ],
)
def test_wrong_numbers_are_refused_before_any_call(options, error):
    calls = []
    with pytest.raises(error):
        wait_until(lambda: calls.append(1), lambda r: True, **options)
    assert calls == []


def test_the_deadline_has_no_default():
    with pytest.raises(TypeError):
        wait_until(lambda: 1, lambda r: True, interval=1)  # type: ignore[call-arg]


# -- cancellation -------------------------------------------------------------


def test_cancelling_while_sleeping_or_calling():
    async def slow():
        await asyncio.sleep(10)
        return {"status": "running"}

    async def fast():
        return {"status": "running"}

    async def main(call):
        task = asyncio.create_task(
            async_wait_until(call, finished, interval=10, deadline=None)
        )
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main(slow))
    asyncio.run(main(fast))


def test_cancelling_while_closing_a_stream_still_closes_it():
    from wirecall._wait import _close_async

    closed = []

    class Slow:
        async def close(self):
            await asyncio.sleep(0.05)
            closed.append(1)

    async def main():
        task = asyncio.create_task(_close_async(Slow()))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert closed == [1]


def test_a_huge_integer_interval_is_a_value_error():
    with pytest.raises(ValueError):
        wait_until(lambda: 1, lambda r: True, interval=10**400, deadline=10)


def test_a_stream_in_nested_with_response_is_closed(mock):
    from wirecall._wait import _close_sync, _open_sync

    mock.on("GET", "/jobs/1", content=b"x")
    stream = Jobs(BASE, transport=mock).file()
    nested = WithResponse(WithResponse(stream, 200, None, BASE), 200, None, BASE)
    assert _open_sync(nested)
    _close_sync(nested)
    assert stream.closed


def test_a_pending_response_in_wait_until_names_the_async_form():
    mock = AsyncMockTransport().on("GET", "/jobs/1", content=b"x")
    api = AsyncJobs(BASE, transport=mock)
    with pytest.raises(TypeError, match="async_wait_until"):
        wait_until(
            lambda: api.stream("GET", "/jobs/1"),
            lambda r: True,
            interval=1,
            deadline=10,
        )


def test_an_open_async_stream_without_await_is_closed():
    closed = []

    class Open(AsyncStream):
        def __init__(self):
            pass

        async def close(self):
            closed.append(1)

    with pytest.raises(TypeError, match="stream"):
        asyncio.run(async_wait_until(Open, lambda r: True, interval=1, deadline=10))
    assert closed == [1]


def test_cancelling_twice_while_closing_still_closes():
    from wirecall._wait import _close_async

    closed = []

    class Slow:
        async def close(self):
            await asyncio.sleep(0.05)
            closed.append(1)

    async def main():
        task = asyncio.create_task(_close_async(Slow()))
        await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert closed == [1]

    asyncio.run(main())


def test_on_trio_a_cancellation_during_the_close_wins():
    trio = pytest.importorskip("trio")
    from wirecall._wait import _close_async

    closed = []

    class Slow:
        async def close(self):
            await trio.sleep(0.05)
            closed.append(1)

    async def main():
        with trio.move_on_after(0.01) as scope:
            await _close_async(Slow())
            raise AssertionError("not cancelled")
        assert scope.cancelled_caught and closed == [1]

    trio.run(main)


@pytest.mark.parametrize(
    ("deadline", "interval", "calls"),
    [(0.3, 0.1, 4), (0.7, 0.1, 8), (1.1, 0.1, 12), (5, 2, 4)],
)
def test_rounding_never_adds_a_call_at_the_deadline(clock, deadline, interval, calls):
    made = []
    with pytest.raises(WaitTimeout):
        wait_until(
            lambda: made.append(1),
            lambda r: False,
            interval=interval,
            deadline=deadline,
        )
    assert len(made) == calls


def test_a_streamed_async_endpoint_gets_the_stream_error():
    class Streams(AsyncClient):
        @GET("/jobs/1", stream=True)
        def raw(self) -> AsyncResponse: ...

    api = Streams(
        BASE, transport=AsyncMockTransport().on("GET", "/jobs/1", content=b"x")
    )
    with pytest.raises(TypeError, match="stream"):
        asyncio.run(async_wait_until(api.raw, lambda r: True, interval=1, deadline=10))


def test_a_failing_close_after_a_cancellation_is_retrieved():
    from wirecall._wait import _close_async

    class Failing:
        async def close(self):
            await asyncio.sleep(0.02)
            raise OSError("broken")

    errors = []

    async def main():
        asyncio.get_running_loop().set_exception_handler(
            lambda loop, context: errors.append(context)
        )
        task = asyncio.create_task(_close_async(Failing()))
        await asyncio.sleep(0.005)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    import gc

    gc.collect()
    assert errors == []
