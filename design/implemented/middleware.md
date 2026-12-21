# Middleware

Dec 21, 2026 · implemented for 0.7.0; designed in
[problems-middleware-queries.md](../proposed/problems-middleware-queries.md#middleware)

Tracing, metrics and extra headers used to need an override of `Client.send()`, written once for
sync clients and once for async ones, or a transport wrapper, which sees only the last step and
cannot add a header that a signature covers. Middleware is written once, for both, and several
combine.

```python
class Timing(Middleware):
    def call(self, request, *, stream):
        start = time.monotonic()
        try:
            yield request
        finally:
            metrics.observe(request.endpoint, time.monotonic() - start)

    def exchange(self, exchange):
        logger.debug("%s -> %s", exchange.request.describe(), exchange.status_code)

class PetStore(Client):
    middleware = (Timing(),)
```

A subclass of `Middleware` overrides `call()`, `exchange()` or both. The base methods do nothing,
and those that are not overridden cost nothing.

## Where they run

In the [order of one call](sending.md#order-of-one-call):

- `call()` wraps step 3, inside `Client.send()`: the retry loop, the redirects, the waits for rate
  limits and auth. The first middleware is the outermost. An override of `Client.send()` still
  wraps all of them.
- `exchange()` runs in step 5, each time the transport has given the headers of a response or has
  failed: once per attempt, per redirect and per request that auth sends again after a 401. It is
  not called when nothing was sent, as when the deadline had passed before.

Every request of a client passes through `Client.send()`, so middleware also sees each page of a
loop over pages, each call of `wait_until()` and each `yield` of a generator endpoint.

## `call()`

`call(request, *, stream)` is a generator.

- **It yields once, the request it got.** It changes it in place before: headers, `set_query()`,
  `url`. Yielding another object, a second time, or not at all is a `TypeError` that names the
  class. The request carries the endpoint, the settings, the deadline and the marks of secrets,
  which a new object would lose.
- **What it changes is signed.** Auth signs what `call()` yielded, on every attempt. A URL moved to
  another origin follows the rule of a generator that moves it: credentials and unsafe headers are
  left out, and the query and the body go as they are. `resend_body_to` is about automatic
  redirects; a middleware that moves a body chose where it goes.
- **It gets the response, whatever its status.** The response already reads with the settings of
  the client, so `raise_for_status()` there raises what `errors` gives. `stream` says whether the
  body is left unread.
  It must then not be read, because an async body cannot be awaited there.
- **An error is thrown in at the `yield`.** The middleware lets it go on, or raises another, which
  keeps the first as its context. Returning after an error is a `TypeError` with the error as its
  cause. A cancellation is thrown in like any error.
- **Raising after the response arrived** releases the response, then the exception goes on. A
  failure of that release is logged, so that it never takes the place of the exception. When the
  cleanup of a middleware that broke a rule raises, that exception goes on through the others.
- **It cannot await, and must not block in an async client.** It runs on the event loop.
- **One instance serves many calls at once**, so state of one call lives in the generator, not on
  `self`.

## `exchange()`

`exchange(exchange)` gets an `Exchange`, a frozen dataclass:

| Field | Value |
| --- | --- |
| `request` | A copy of the request as sent, with credentials; `repr()` and `describe()` hide them |
| `status_code`, `headers` | The status and a copy of the headers, or `None` if the transport failed |
| `error` | The failure of the transport, or `None` |
| `seconds` | Until the headers arrived, or the failure |
| `attempt` | The number of the attempt, from 1 |
| `redirects` | How many redirects came before in this attempt |

Nothing in it can change what the call does next. An exception from `exchange()` fails the call:
the response is released, and the exception reaches the caller as it is. It crosses the retry loop
wrapped in a private exception, so that a hook that raises a `ConnectError` never makes a request
that was sent go again.

## Settings

| Where | `middleware` |
| --- | --- |
| Client class | A tuple, the default of its instances; checked when the class is created |
| Client instance | Replaces the tuple of the class |
| `with_options()` | Replaces the tuple of the copy |
| Service class, decorator | A `TypeError` |

`api.middleware` is the tuple in effect, also on a copy, so
`api.with_options(middleware=(*api.middleware, Extra()))` adds one. Anything that is not a sequence
of `Middleware` objects is a `TypeError`. Endpoints differ through `request.endpoint`.

## Implementation

- `_middleware.py`: `Middleware`, `Exchange`, `enter()`, which runs each `call()` up to its `yield`,
  and `leave()`, which gives each the response or the error, the innermost first.
- `Sender.send()` in `_send.py` wraps its retry loop with them, so sync and async clients share
  them. Stepping a generator never awaits.
- `Sender._one()` builds an `Exchange` after the transport answered or failed, and calls each
  middleware that overrides `exchange()`.

## Left out

- Middleware that awaits, which belongs in auth or a transport.
- Replacing a response, as a cache would, which is a transport's job.
- Middleware of an endpoint or a service; `request.endpoint` tells them apart.
