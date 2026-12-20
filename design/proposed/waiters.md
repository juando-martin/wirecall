# Waiters

Dec 20, 2026 · proposal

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
- Each call counts for a [rate limit](../implemented/rate-limiting.md), and a wait for it is part of the time.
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

A coroutine that is found by mistake is closed, so that Python does not warn about it as well. Type checkers find the
first three before.

## WaitTimeout

A `WirecallError` with `.last`, the last result. Its text has the seconds and the number of calls, but not
the result, which can hold secrets. It is not `DeadlineExceeded`, which is a `TransportError` and means
that a call got no answer. Here every call was answered.

## Beside the other ways

| Need | Use |
| --- | --- |
| Wait for an object of any endpoint | `wait_until()` |
| An endpoint of your own that answers 202 until it is ready | A [generator](../implemented/bodies.md#generator-full-control-over-request-and-response), in sync clients |
| The same in async clients | [Async endpoints with logic](async-call.md), later |
| A method that callers find on the service | A plain method that calls `wait_until()` |

About 60 operations in ten public definitions declare a 202. Often only the status tells that the
work is not finished. Then the endpoint has to return a `Response` or `WithResponse[T]`, so that
`done` can see it.

The generator writes nothing for this. No definition says which status is final.

## Tests

- With `fake_clock()`, in both forms: the times of all calls, the doubling, the last look, a deadline of
  zero and `None`.
- `Retry-After` from each kind of result, shorter and longer than the interval and the time left.
- Every row of the table of mistakes, also without a warning about a coroutine.
- Cancelling `async_wait_until` while it sleeps and while it calls.
- The types: the result is that of the endpoint, in mypy and pyright.

## Left for later

An option of endpoints that waits by itself, and one deadline that also shortens the calls inside.
