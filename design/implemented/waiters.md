# Waiters

Dec 21, 2026 · implemented in 0.5.0

Some work of a server takes minutes: an export, a build, a payment. The API gives an object with a
status, and the client asks until it is done. Today everybody writes that loop again.

```python
from wirecall import wait_until

started = api.exports.create(query)
job = wait_until(
    lambda: api.exports.get(started.id),
    lambda job: job.status != "running",
    interval=2,
    deadline=300,
)
```

```python
job = await async_wait_until(
    lambda: api.exports.get(started.id),    # returns an awaitable
    lambda job: job.status != "running",
    interval=2,
    deadline=300,
)
```

These are functions and not options of an endpoint. They work with every endpoint that exists,
also in generated clients and with several calls in one function, and the core does not change.

## The functions

```python
def wait_until(
    call: Callable[[], T],
    done: Callable[[T], bool],
    *,
    interval: float,
    deadline: Optional[float],
    max_interval: Optional[float] = None,
) -> T: ...

async def async_wait_until(
    call: Callable[[], Awaitable[T]], done: Callable[[T], bool], *, ...    # the same
) -> T: ...
```

| Argument | Meaning |
| --- | --- |
| `call` | Asks once. Usually a `lambda` around an endpoint |
| `done` | Says whether the result is final. An ordinary function in both forms |
| `interval` | Seconds between the end of one call and the start of the next; more than zero |
| `deadline` | Seconds for the whole wait. It has no default, because no number fits all. `None` waits for ever, and has to be written out |
| `max_interval` | If given, the interval doubles after each sleep up to this; the first is always `interval`. Not less than `interval` |

They return the first result for which `done` is true.

## Rules

1. Call. If `done(result)` is true, return the result.
2. If the deadline has passed, raise `WaitTimeout`.
3. Sleep for the interval, or for the time left if that is shorter. Go to 1.

- **The first call is made at once**, whatever the deadline.
- **There is always a last look at the deadline.** With 5 s left and an interval of 60 s, it sleeps 5 s
  and asks once more. So the condition did not hold at the end either.
- **The deadline does not interrupt a call.** It says when the last one starts, or a moment
  later if the sleep ends late. If the condition holds then, its result is returned. A call that hangs is
  a matter for the `timeout` and `deadline` of the endpoint or client, as everywhere. Both forms
  agree in this. In async code, `asyncio.timeout()` around the function interrupts it.
- **`Retry-After` is obeyed** if the result shows it: a `Response`, an `AsyncResponse` or a
  `WithResponse[T]`. The next call then waits at least that long. If this is more than the time left,
  `WaitTimeout` is raised at once, without a last look, because the server does not want to be asked before. Box sends
  it with its 202 answers.
- **Errors end the wait.** Whatever `call` or `done` raise goes to the caller. Short failures are a
  matter for the `retry` policy of the client, which works for each call. To accept others, catch
  them in `call`:

  ```python
  def find() -> Optional[Job]:
      try:
          return api.jobs.get(job_id)
      except ServerError:
          return None

  job = wait_until(find, lambda job: job is not None and job.finished, interval=5, deadline=600)
  ```

  An object that does not exist yet needs only `none_on=404` on its endpoint.
- **A failed job is a result too.** `done` should be true for every final status, or the wait lasts
  until the deadline. The caller then looks at the status. The guide shows this first, because
  `status == "ready"` is the usual mistake.
- Each call counts for a [rate limit](rate-limiting.md), and a wait for it is part of the time.
- All waiting uses the clock of the library, so `fake_clock()` works in tests.

## Mistakes that are caught

| Mistake | Without a check | Result |
| --- | --- | --- |
| `wait_until` with an async endpoint | `done` gets a coroutine | `TypeError` that names `async_wait_until` |
| `async_wait_until` with a sync endpoint | It would block the event loop, and then fail | `TypeError` that names `wait_until` |
| `done` is `async` | A coroutine is always true, so the wait ends at once | `TypeError` |
| `call` returns an open stream | Each call would keep a connection | `TypeError`, and the stream is closed |
| An interval that is zero, negative or not finite; a deadline that is negative or not finite | Requests without a pause, or a wait without an end | `ValueError` |

The functions see what `call` returns only after the first call. So a sync endpoint in `async_wait_until` blocks
the event loop once before the error.

A coroutine that is found by mistake is closed, so that Python does not warn about it as well. Type checkers
usually find the first two before: `done` then gets a coroutine, or `call` returns no awaitable. `done`
returns `object`, so they do not find an async `done`; the check at the call does.

## WaitTimeout

A `WirecallError` with `.last`, the last result. Its text has the seconds and the number of calls, but not
the result, which can hold secrets. It is not `DeadlineExceeded`, which is a `TransportError` and means
that a call got no answer. Here every call was answered.

## Beside the other ways

| Need | Use |
| --- | --- |
| Wait for an object of any endpoint | `wait_until()` |
| An endpoint of your own that answers 202 until it is ready | A [generator](bodies.md#generator-full-control-over-request-and-response), in sync clients |
| The same in async clients | A plain method with [`build_request()` and `send()`](async.md#logic-around-a-request) |
| A method that callers find on the service | A plain method that calls `wait_until()` |

About 60 operations in ten public definitions declare a 202. Often only the status tells that the
work is not finished. Then the endpoint has to return a `Response` or `WithResponse[T]`, so that
`done` can see it.

The generator writes nothing for this. No definition says which status is final.

## Implementation

### Modules

| Module | Change |
| --- | --- |
| `_wait` | `wait_until()`, `async_wait_until()` and the checks they share |
| `_messages` | `retry_after_of(headers)`, which `BaseResponse.retry_after()` now calls, so that `WithResponse` is read the same way |
| `_errors` | `WaitTimeout(WirecallError)` |
| `__init__` | Exports the two functions and `WaitTimeout` |

### The loop

Both forms share every step except calling and sleeping:

```python
clock = get_clock()                                  # once, at the start
end = None if deadline is None else clock.monotonic() + deadline
pause, calls = interval, 0
while True:
    result = _checked(call(), calls)                 # async: await first
    calls += 1
    if _done(done, result):
        return result
    left = None if end is None else end - clock.monotonic()
    if left is not None and left <= 0:
        raise WaitTimeout(...)
    wait = pause
    after = _retry_after(result)                     # None without the header
    if after is not None:
        if left is not None and after > left:
            raise WaitTimeout(...)                   # the server does not want to be asked before
        wait = max(wait, after)
    if left is not None:
        wait = min(wait, left)                       # the last look
    sleep(wait)
    if max_interval is not None:
        pause = min(pause * 2, max_interval)
```

- `_retry_after(result)` looks at `BaseResponse` and `WithResponse`, and only if they have the header.
  The value is compared with the time left as it is, so a `Retry-After` beyond the deadline always
  raises. Only the sleep is cut to one day, as the pause of a rate limit, because `Retry-After` with
  hundreds of digits is infinite as a float, and a sleep that long would overflow. Without a deadline the
  next call then comes after a day.
- The clock is read once, so a test that enters `fake_clock()` before the call controls all of it.
- A sleep cut to the time left makes the next call the last one. Rounding of the clock can leave a
  moment before or after the deadline, which would otherwise add a call at once; less than a microsecond
  counts as nothing.
- A streamed endpoint of an async client returns a `PendingResponse` or an `AsyncStream`, which is not
  awaitable. `async_wait_until()` closes it and gives the error about streams, not the one that names
  `wait_until`.
- One DEBUG line on the `wirecall` logger for each sleep, with the number of calls and the seconds. The
  result is never logged.

### Checks

Before the first call:

- `interval`: an `int` or `float`, not `bool`, above zero and at most a day. Otherwise `ValueError` or
  `TypeError`. A day is enough for any wait, and a longer number could overflow `time.sleep()`.
- `deadline`: `None`, or a number that is finite and not negative. `deadline` has no default, so leaving it out
  is a `TypeError` of Python itself.
- `max_interval`: `None`, or not less than `interval` and at most a day.
- `done` that is a coroutine function, or an object whose `__call__` is one, is a `TypeError`.

After each call:

- In `wait_until()`, a result that is awaitable is a `TypeError` that names `async_wait_until`; a
  coroutine is closed first.
- In `async_wait_until()`, a result of `call()` that is not awaitable is a `TypeError` that names
  `wait_until`. If it is an open stream, it is closed first.
- An open stream is a `TypeError`, after it is closed: a `Stream` or `AsyncStream` (their `close()` closes
  the response), a file object of a `BinaryIO` or `TextIO` result (`io.IOBase`), a `BaseResponse` whose
  body has not been read, and any of these as the `data` of a `WithResponse`. An async one is closed with
  `await`, in a scope shielded from cancellation, and the cancellation follows after.
- `wait_until()` cannot await the closing of an `AsyncStream` or an `AsyncResponse`. Getting one there is
  the same mistake as an async endpoint, and the error names `async_wait_until`; closing it is left to the
  garbage collector, as for any async object that a sync program drops.
- If `done(result)` returns an awaitable, the error is a `TypeError`. A coroutine is closed first; other
  awaitables, such as a future or a task, are only refused, because closing them is not ours to do.
  Any other value is taken by its truth.

### WaitTimeout

```python
class WaitTimeout(WirecallError):
    last: Any        # the last result
    calls: int
    seconds: float   # the deadline
```

Its text: `"the condition did not hold after 7 calls in 300 s"`, or with `Retry-After`: `"the server
asks to wait 600 s, more than the 20 s left after 3 calls"`.

### Types

```python
def wait_until(call: Callable[[], T], done: Callable[[T], object], *, interval: float,
               deadline: Optional[float], max_interval: Optional[float] = None) -> T: ...
async def async_wait_until(call: Callable[[], Awaitable[T]], done: Callable[[T], object], *, ...) -> T: ...
```

`done` returns `object`, so that a function returning `Optional[...]` or a status is accepted, as in
`filter()`.

## Tests

- With `fake_clock()`, in both forms: the times of all calls, the doubling, the last look, a deadline of
  zero and `None`.
- `Retry-After` from each kind of result, shorter and longer than the interval and the time left.
- Every row of the table of mistakes, also without a warning about a coroutine.
- Cancelling `async_wait_until` while it sleeps, while it calls, and while it closes a stream.
- An interval or a `max_interval` over a day; a `Retry-After` longer than a day, with and without a deadline.
- A stream inside `WithResponse`, a file result, and a sync stream returned to `async_wait_until`.
- The types: the result is that of the endpoint, in mypy and pyright.

## Left for later

An option of endpoints that waits by itself, and one deadline that also shortens the calls inside.
