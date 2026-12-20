# Rate limiting

Dec 20, 2026 · implemented, not yet released

Many APIs allow a number of requests in a period, and answer 429 to the rest. A client that knows
the number can wait before it sends:

```python
class GitHub(Client):
    request_rate_limit = RateLimit(5000, per=3600)  # for the whole client
    search = service(Search)

class Search(Service, path="/search"):
    request_rate_limit = RateLimit(30, per=60)  # and these endpoints have less
```

```python
api = Api(url, request_rate_limit=[RateLimit(10), RateLimit(1000, per=3600)])  # several at once

@GET("/reports", request_rate_limit=RateLimit(1, per=5))  # one endpoint
def reports(self) -> List[Report]: ...
```

It is the same in async clients, where the other tasks run during the wait.

## What real APIs do

None of ten public definitions has a field for how many requests are allowed. Six declare 429, and
three of those `Retry-After` with it. Four have headers about the quota, each with its own names:
`X-RateLimit-Remaining` in Discord and GitHub, `X-RateLimit-Remaining-Images` in OpenAI, and
`RateLimit` in the train example. So the author gives the numbers, and the generator cannot.

## Declaring a limit

`RateLimit(calls, per=1.0, *, max_wait=60.0, shared=False)`

| Argument | Meaning |
| --- | --- |
| `calls` | How many requests may start in any period of `per` seconds. A whole number, at least 1 |
| `per` | The length of the period in seconds, at least 0.001 |
| `max_wait` | The longest that one request waits, in seconds. `0` fails at once instead of waiting. `None` sets no limit |
| `shared` | `True` counts the requests of every client that uses this object together |

`request_rate_limit` takes one `RateLimit` or a sequence of them, but not a string. Both numbers have to be finite, and so has `max_wait`. An
object that covers a request in two places, such as the client and the endpoint, counts it once.

| Place | Effect |
| --- | --- |
| Client class | Counts every request of the client |
| Argument of the client | Replaces the one of the class: an account can have a larger quota, and `None` takes away the client's own limit. Those of services and endpoints stay |
| Service class | Counts the requests of its endpoints, besides the client's limit. `None`, the default, adds nothing |
| Decorator | Counts the requests of the endpoint, besides the other two. `None` means that no limit applies, for endpoints that the server does not count |

**Limits add up.** A request waits until every limit that covers it has room. That differs from
`timeout` and `retry`, where the most specific value wins, because a quota for one endpoint does not
free it from the quota for all. As with those, the service is the one that declares the
endpoint, and not the services around it.

`with_options()` does not take `request_rate_limit`. The name becomes reserved on services and clients, which
goes into the list of changes. No path, tag or operation of ten public definitions has it. `rate_limit` is a
service of GitHub, and `limit` is easily confused with the size of a page.

## Who shares the count

- **One object is one count in each client.** A constant used on three endpoints counts them
  together, and three equal objects count apart. So `RateLimit` is immutable, and is compared
  by identity. A `request_rate_limit` on a generic service is also one object, so the services derived from it are
  counted together unless they set their own.
- **The counts belong to the client**, not to the `RateLimit`. A limit on a class or a decorator
  lives as long as the program, so counting in it would join the clients of different
  users, and one test would slow down the next. Copies from `with_options()` share the counts of
  their original, as they share its transport.
- **`shared=True`** is for an API that counts by IP address, or a program that makes many clients with
  one key. A sync and an async client can share one too.
- Threads, tasks and event loops share the counts of a client. Processes do not: give each its part.

## How it counts

Each limit keeps the times of its last `calls` requests. A request may start when the oldest
of them is at least `per` seconds ago. So there are never more than `calls` in *any* period of that
length, wherever the server begins to count. `RateLimit(10)` lets ten start at once and then waits.
`RateLimit(1, per=0.1)` spreads the same ten evenly.

1. Under a lock, look at all limits of the request at the same moment.
2. If all have room and none is paused, write the time into each and send. [Authentication](#what-counts) comes
   between a first look and this one.
3. Otherwise write nothing, release the lock, sleep as long as the slowest limit needs, and
   begin again.

- **Nothing is reserved.** A call that is cancelled or gives up while it waits costs nothing, and a
  pause reaches those that wait already. A reservation would need to be taken back, and with several
  limits it would leave gaps.
- **The order is not promised.** When many wait, a later call can be faster than an earlier one.
- There is one lock for all limits, and it is held only for this arithmetic. So two limits cannot block
  each other, and it does not matter that tasks of an event loop take it.

A trial with 200 threads and two limits, and one with 1000 tasks, never went over a limit. The tasks
needed 5.05 s where 4.9 s is the least possible. Each waiting call wakes once in every period, so
10 000 waiting tasks cost much more than 1000. A queue could change that later.

**A margin is still wise.** The limit holds for the moments at which requests are let through, just
before the transport. A thread can be held up between that moment and the network, and on the way some
requests are faster than others. So the server can see eleven in a second. The guide says to stay a little under the quota.

## What counts

Every request that goes to the server counts: each retry, each redirect, the second request after a
401, each page of a list, and each `yield` of a generator. One that fails to connect counts too.
The wait is therefore in the `Sender`, below `Client.send()`.

- **Requests to another origin do not count**, like a redirect to a storage server. It is the rule
  that also keeps credentials at home. An endpoint with its own `base_url` does count, because such
  servers often share a quota; `request_rate_limit=None` takes it out.
- **It waits first, then authenticates, then takes its place.** A signature often holds the time, and a
  token could expire during the wait. But the place is taken only at the moment of sending. If it is gone by
  then, or a pause has begun, the request waits again and the auth flow starts anew, but only once. If
  the place is gone a second time, the request waits with what the flow has signed. Otherwise a flow that
  itself sends under the same limit, such as `BearerAuth` with a function that logs in each time, would
  take the place every time and never end.
- A place taken before authentication would be wrong in two ways. Calls that wait for one slow token
  would leave together: in a trial, 70 requests went out in a period where 10 were allowed. And with
  `RateLimit(1, per=60)`, a call would hold the only place that the login endpoint of the same client needs.
- **The price** is that a flow can run twice for one request if many calls compete.
- If the auth object sends again, as after a 401, its flow cannot start anew. That second request
  waits after it has been signed, and for the deadline of the call, even if the flow made a new request
  without it. A token of `RefreshingAuth` is renewed a minute early, so it outlives
  short waits. A signature that is valid for less time than the wait can fail.
- **The flow gets an error response with its body read**, up to the usual limit, and its connection
  released. Async clients do this already. Sync clients now do it too, because a flow that renews a token
  can wait for a limit, or call a login endpoint, and the connection of the 401 would be held meanwhile.
  It is not done when the caller streams an error with `raise_for_status=False`.
- After a retry's own delay, the request waits for its limits as any other.

## After a 429

If a 429 with a valid `Retry-After` comes from the origin of the endpoint, which can be its own
`base_url`, all limits of that request pause for that time. The sender looks at every response for this, also at
one that an auth object answers by sending again. Every other call that has one of them then waits, not only the refused
one.

- An endpoint's 429 thus also pauses the client's limit. The response does not say which quota is used
  up, and waiting too long is safer than being refused again.
- Each limit pauses at most for its own `max_wait`. A request waits for the longest pause of its limits,
  but no longer than its smallest `max_wait`. So with a client limit of 60 s, an endpoint limit with
  `max_wait=2` and a `Retry-After: 30`, that endpoint raises `RateLimitExceeded` for about 28 s. That is
  what its `max_wait` asks for.
- A pause can only be extended. It is never longer than the `max_wait` of the limit, so a
  wrong `Retry-After` of a year does not stop a client for ever: after `max_wait` one call tries again.
- It is never longer than a day either, also with `max_wait=None`. A `Retry-After` with hundreds of digits
  is infinite as a float, and a sleep that long would overflow or never end.
- A 429 without `Retry-After` pauses nothing.
- The refused call itself follows its `retry` policy as today. Without one it raises
  `TooManyRequests` at once, and the pause is for the others.
- `Retry-After` on other statuses, such as 503, pauses nothing.

Headers such as `X-RateLimit-Remaining` are not read. Their names and meanings differ too much.

## Waiting too long

- **The wait is part of the deadline.** If a limit needs longer than the time left, `DeadlineExceeded`
  is raised at once.
- **`max_wait`** bounds the sum of all waits of one request for its limits. With several, the
  smallest counts. Each retry and each redirect is a new request here. If it cannot be kept,
  `RateLimitExceeded` is raised at once. It is a `WirecallError`, but neither a `TransportError` nor an
  `HTTPError`: the request was not sent, and is not retried. An earlier request may have been, for
  example a POST before a redirect. The message then says so, if that request belongs to the same
  `send()`. Of a generator, it does not know the requests of earlier `yield`s.
- The default of 60 s is there because `RateLimit(1000, per=86400)` could otherwise make a call hang
  for a day without a word. A program that starts thousands of calls at once has to raise it, as in
  `RateLimit(10, max_wait=600)`, or set `None`. The message says so.
- **A retry does not turn an answer into this error.** Before a retry, the sender looks how long the
  limits would still need *after* the delay of the retry. If that is too long for `max_wait` or the deadline, it gives up, and the last
  response or error is handled as usual. That is the rule for a long `Retry-After` too. The error can still come if another
  call takes the place meanwhile, or if the retry needs more than one request, as after a 401 or a redirect.
- **The waits that count are the real ones.** The time is measured around each sleep, because a thread or
  task can wake late. `max_wait` decides whether to start a wait. If a sleep ends late but there is room
  then, the request is sent: raising would only throw away a request that may now go.

The logger writes one DEBUG line for a wait, with the endpoint and the seconds, and an INFO line for a
pause.

## In the generator

Nothing is needed: a generated client takes `request_rate_limit=` like any other. A setting for one operation
can come when somebody asks.

## Implementation

A prototype tried this sequence first. Four reviews by other models found 30 problems in the
design and the prototype, and each is now a rule above or a test.

### Modules

| Module | Change |
| --- | --- |
| `_rate` | `RateLimit`, `RateLimits`, `as_limits()`, and the internal `RateCounts`, `RateCount` and `Turn` |
| `_errors` | `RateLimitExceeded(WirecallError)` |
| `_send` | `SendSettings.rates`, and the waits in `Sender` |
| `_base` | The reserved name, the attribute of services and clients, `_rates()`, and the counts of a client |
| `_client`, `_async_client` | The argument of the constructor |
| `_endpoint` | The option of the decorators |
| `_same_api` | One more setting to compare. It compares the attributes of the limits, as it does for markers. It cannot see whether two places share one object |
| `_auth` | The flow of a sync client gets error bodies read, as in async clients |
| `__init__` | Exports `RateLimit`, `RateLimits` and `RateLimitExceeded` |

The generator needs no change: it takes the reserved names from `_base`, so it already
avoids the new one.

### Types

```python
@dataclass(frozen=True, eq=False)            # compared by identity
class RateLimit:
    calls: int
    per: float = 1.0
    _: KW_ONLY
    max_wait: Optional[float] = 60.0
    shared: bool = False

RateLimits = Union[RateLimit, Sequence[RateLimit], None]
```

`as_limits(value)` returns a tuple, or raises a `TypeError`. It runs when a service or client class
is created, when the decorator is checked, and in the constructor of a client. Only the result is checked:
the options keep `None` as it is, because on a decorator it means something else than an empty list.

### State

- `RateCount` belongs to one `RateLimit` in one client. It has the times of the last `calls` requests in a
  `deque(maxlen=calls)`, the start and end of the pause, and copies of the three numbers of the limit, but
  not the limit itself.
- `RateCounts` finds or makes the `RateCount` of a limit. `_configure()` makes one for each client. `_copy()`
  copies the attributes of a client, so a copy has the same one without more code.
- The counts of `shared=True` are in a dictionary of the module, by the `id()` of the limit and with a weak
  reference to it. When an entry is added, the entries of limits that are gone are removed, under the lock.
  A `WeakKeyDictionary` would change itself from a callback of the garbage collector, which can run in any thread
  and also while the lock is held.
- One `threading.Lock` of the module guards all counts. The time is read while it is held, so the
  times in a `deque` never go back. Nothing waits, logs or calls other code under it.
- Each `RateCount` remembers the clock that wrote its times. If `get_clock()` returns another one, as in or
  after `fake_clock()`, the times and the pause are forgotten before anything else. Comparing the times
  themselves would not be enough: a pause of one fake clock would come back when the next one passes it.
- Waits are not rounded down, so a limit is never passed, even by a microsecond. A call that wakes a moment
  early sleeps once more for that moment.
- `max_wait` is compared with a tolerance of a millisecond, but only after the first sleep, because
  sleeps end a little late. So `max_wait=0` never sleeps.
- `per` has to be at least a millisecond, and `per` and `max_wait` cannot be `True` or `False`. Other values are
  mistakes.
- A pause of zero seconds, as with `max_wait=0`, is not recorded and not logged.

### From the settings to the sender

`_rates(options, owner)` returns nothing if the option of the endpoint is `None`. It looks whether the
option was given, because an endpoint without it, and `client.request()`, have the limits of the client. Otherwise it
collects the limits of the client, the service and the endpoint, drops repeated objects, and returns
their `RateCount` objects. They travel in `SendSettings.rates`, so generators, pages and
`client.request()` need nothing of their own. `client.request()` and requests that the caller builds have only the limits of
the client.

### One request

A `Turn` is made for each request that goes out. It has no counts if the URL is at another origin.

| Method | Effect |
| --- | --- |
| `needs()` | Returns the seconds until every limit has room and no pause is left, or 0 |
| `take()` | Writes the time into every count and returns `True`, or writes nothing and returns `False` |
| `give_back()` | Removes the time that `take()` wrote, for a request that is not sent after all |
| `pause(seconds)` | Extends the pause of each count, up to its `max_wait` |
| `left` | What is left of the smallest `max_wait` |

```python
async def _room(self, turn, request):                  # sleep until there seems to be room
    while (seconds := turn.needs()) > 0:
        ...                                            # DeadlineExceeded, or RateLimitExceeded
        start = clock.monotonic()
        await self.operations.sleep(seconds)
        turn.left -= clock.monotonic() - start

async def _take(self, turn, request):                  # for requests without a flow to repeat
    while not turn.take(request._deadline):
        await self._room(turn, request)
```

`_authenticated()` does this:

1. Without auth: `_take()`, then send.
2. With auth: `_room()`, start the flow with a fresh copy of the request, and `take()`. If that fails
   the first time, close the flow and begin again. If it fails the second time, `_take()` with the signed
   request.
3. Send, and look for a 429. Read an error body. Then give the response to the flow.
4. If the flow yields again: discard the response, make a new `Turn`, `_take()`, and go to 3.

`take()` takes nothing if the deadline has passed, as during a slow authentication. It looks under the
lock, and sets `expired`, so that the sender raises `DeadlineExceeded` at once: an auth object could yield
a new request without the deadline, which would otherwise be sent without a place. If the deadline passes
in the moment between `take()` and sending, `_one()` gives the place back where it refuses to send.

If the flow moves the request to another origin, the `Turn` is made again for that origin, so that the
request neither counts under the home limits nor pauses them.

`RateCounts.of()` reads the limits before it takes the lock, because a sequence of the author's own could
call a client, which would wait for the same lock for ever.

A flow that is closed to start again is closed once; it is forgotten, so that the end of the call does not
close it a second time.

Between `take()` and the call of the transport nothing waits. No connection is held during a wait,
because the response before it has been discarded. Streams that the caller has open are not affected.

If both the deadline and `max_wait` are too short, the error is `DeadlineExceeded`.

### Retries

In `Sender.send()`, once the delay of a retry is known, it asks a new `Turn`:

```python
more = max(0.0, turn.needs() - delay)                  # beyond the delay itself
fits = more <= turn.left and (deadline is None or delay + more < deadline.remaining())
```

If it does not fit, there is no retry. After a 429 with `Retry-After: 7` the delay and the pause
are the same seven seconds, and the call sleeps once.

`RateLimitExceeded` is no `TransportError`, so the retry loop lets it through.

## Tests

- With `fake_clock()`: the exact waits for one limit, several limits, retries, pages, redirects to
  both kinds of origin and the request after a 401; `max_wait`, deadlines and pauses.
- With real time and short periods: no period holds more than `calls` requests, for threads, tasks
  and both together.
- A slow token: the calls that waited for it do not leave together. A login endpoint under the same
  `RateLimit(1)` is sent first.
- Cancelling a waiting task takes no place. Two clients of one class do not share counts, copies do,
  and so do clients with `shared=True`.
- `test_rate_limits.py` runs every case that can be in both forms, as `test_sending.py` does.
- Limits also apply with `MockTransport`. The guide names `fake_clock()` and `request_rate_limit=None` for tests.

## Left for later

Reading quota headers, a fair queue, a limit on requests at the same time, limits that processes share,
and different costs for each request.
