# Problem details, middleware and query models

Dec 21, 2026 · proposal, for 0.7.0; the first three of the [roadmap](roadmap.md)

Three features, designed together because they meet in one place: the request that a client sends
and the error it raises.

1. [Problem details](#problem-details): read `application/problem+json` bodies (RFC 9457) into
   `HTTPError.problem`, and map problem types to exceptions. Implemented; see
   [errors](../implemented/errors-and-settings.md#errors).
2. [Middleware](#middleware): hooks that wrap every call of a client, for tracing, metrics and
   headers, written once for sync and async clients. Implemented; see
   [middleware](../implemented/middleware.md).
3. [Query models](#query-models): `Query[Filters]` sends each field of a model as a query
   parameter, with names, styles and secrets taken from markers on the fields. Implemented; see
   [parameters](../implemented/parameters.md).

They are built and reviewed one after the other, in this order, each on its own branch.

## Problem details

Many APIs answer errors with a body of the media type `application/problem+json`:

```json
{"type": "https://example.com/probs/out-of-credit", "title": "You do not have enough credit.",
 "status": 403, "detail": "Your balance is 30, but that costs 50.", "instance": "/account/12345",
 "balance": 30}
```

Today `error.message` finds `detail`, and `error.data` has the rest as a `dict`. Nothing knows that
the body follows a standard, and nothing can pick an exception by its `type`.

### The API

```python
@dataclass(frozen=True)
class Problem:
    type: str = "about:blank"
    title: Optional[str] = None
    status: Optional[int] = None
    detail: Optional[str] = None
    instance: Optional[str] = None
    extensions: Mapping[str, Any] = field(default_factory=dict)
```

- `HTTPError.problem` is the `Problem` of the body, or `None`.
- `errors` on the client takes problem types as keys, beside statuses:

```python
class Bank(Client):
    errors = {
        404: AccountMissing,
        "https://example.com/probs/out-of-credit": OutOfCredit,
    }
```

- `Problem` is exported from `wirecall`.

### Rules

- **Only the media type decides.** A body is a problem only if its `Content-Type` is
  `application/problem+json`, compared without case and parameters. Plain JSON with a `type` key is
  not one: Stripe and others send `{"type": "invalid_request_error", ...}` with other meanings.
- **Members of the wrong type are left out**, as RFC 9457 (section 3.1) says: a `status` that is not
  an integer, a `title` that is not a string. The problem is still read. A body that is not a JSON
  object gives `None`.
- **`type` is kept as the server wrote it.** A relative reference is not resolved against the URL
  of the response. Servers almost always send absolute URIs, and a resolved value would not match
  the key written in `errors`.
- **`extensions` holds every other member**, as decoded JSON. Typed extensions come from
  `error_models`, as for any error body: `error.body` reads the body into the model of the status.
- **`errors` looks for the problem type first, then the status.** The key `"about:blank"` is an
  error when the class is created, because RFC 9457 gives that type no meaning beyond the status.
  A key that is neither an `int` from 300 to 599 nor a non-empty `str` is an error too.
- **The text of the exception does not change.** `str(error)` keeps leaving the body out, unless
  `error_body_chars` is set. A title is meant to be harmless, but `detail` may name an account.
- **`message` does not change.** It already takes `detail`, then `title`, unless the body has
  `message` or `error_description` too.
- **The body is read once.** `problem` parses `response.content`, which has been read up to the
  usual limit of an error body, and keeps the result on the response. A body that was cut at that
  limit gives `None`, even if what is left happens to be valid JSON: the reader of error bodies
  records that it cut one.
- **Choosing the exception reads it.** When `errors` has a problem type as a key, the client reads
  the problem before it chooses the class, and `error.problem` reuses that result. Without such
  keys, nothing is parsed until `error.problem` is asked for.

### The generator

Nothing changes. An error response with `application/problem+json` and a schema already gets an
entry in `error_models`, because the media type ends in `+json`; `error.problem` now works for
every generated client too. Mapping types to exceptions stays with the author: OpenAPI does not
list the problem types an operation may return.

### Left out

- `application/problem+xml`, which needs the XML of the roadmap.
- A base class `ProblemError` per type. `errors` already maps a type to a class.

## Middleware

Today an author who wants tracing, metrics or an extra header overrides `Client.send()`, or wraps
the transport. An override is written twice, once for sync clients and once for async ones, and
two overrides from two libraries do not combine. A transport wrapper sees only the last step, after
auth, and cannot add a header that a signature would have to cover.

### The API

```python
class Middleware:
    def call(
        self, request: Request, *, stream: bool
    ) -> Generator[Request, BaseResponse, None]:
        """Wrap one call of Client.send(): retries, redirects and auth included."""
        yield request

    def exchange(self, exchange: Exchange) -> None:
        """Hear about one message exchanged with the transport."""
```

A subclass overrides one method, or both. A client has a tuple of them:

```python
class Timing(Middleware):
    def call(self, request, *, stream):
        start = time.monotonic()
        try:
            response = yield request
        finally:
            metrics.observe(request.endpoint, time.monotonic() - start)

class Trace(Middleware):
    def call(self, request, *, stream):
        request.headers["traceparent"] = current_traceparent()
        yield request

class PetStore(Client):
    middleware = (Timing(), Trace())
```

`Exchange` is a frozen dataclass: `request`, a copy of the request as sent; `status_code` and
`headers`, a copy of those of the response, or `None` when the transport failed; `error`, that
failure, or `None`; `seconds` until the headers arrived; `attempt` (1 for the first try) and
`redirects` (0 before the first). It holds no response, so nothing in it can change what the call
does next.

Middleware is code of the author, as auth and generator bodies are, and trusted like them. One
instance may serve many calls at once, in threads or tasks, and copies of the client made with
`with_options()` share it, so it must keep no state of one call on `self`; the generator of
`call()` is where that state lives.

### Where they run

In the [order of one call](../implemented/sending.md#order-of-one-call):

- `call()` runs inside `Client.send()`, around step 3: around the retry loop, the redirects, the
  waits for rate limits and auth. Middleware listed first is the outermost. An override of
  `Client.send()` still wraps all of them, because it calls `super().send()`.
- `exchange()` runs in step 5, after each response of the transport has its headers, or after the
  transport failed: once per attempt, per redirect and per request that auth sends again after a
  401. The listed order is kept.

Every request of a client passes through `Client.send()`, so middleware also sees each page of a
loop over pages, each call of `wait_until()` and each `yield` of a generator endpoint.

### Rules of `call()`

- **It yields once.** It yields the request it got and gets the response. A second `yield`, or
  none, is a `TypeError` naming the class. Sending again is the job of retries and of auth.
- **It yields the same request.** It changes it in place, with `headers`, `set_query()` and `url`;
  another `Request` object is a `TypeError`. The request carries what the call needs besides the
  message: the endpoint, the settings, the deadline and the marks of secrets, and a new object
  would lose them.
- **It changes the request before anything is signed.** Auth signs what `call()` yielded, on every
  attempt. A URL moved to another origin follows the rules of a generator that moves it: the
  credentials and the headers that are not safe are left out. The query and the body go as they
  are, because the middleware wrote the URL; `resend_body_to` is about automatic redirects.
  (Corrected after `/code-review`: the first version said the body went only where
  `resend_body_to` allows, which is not the rule for generators either.)
- **It gets the response, whatever its status.** `stream` says whether the call streams. Without a
  stream the body has been read. With one it must not read it: an async body cannot be awaited
  there, and a sync one would be consumed before the caller.
- **It cannot replace the response.** It may raise instead: the response is released and the
  exception reaches the caller. A cache or a mock needs a transport, as `MockTransport` is.
- **An error is thrown in.** When the call fails, the exception is raised at its `yield`. It may
  raise another, which wins and keeps the first as `__context__`; it may not swallow it. Returning
  after an exception is a `TypeError`, with the exception as its cause.
- **It does not block in an async client.** It runs on the event loop, as a `BearerAuth` token
  function does. It cannot await: middleware that has to wait belongs in a transport.

### Rules of `exchange()`

- **It only listens.** It gets copies of the request, as sent, and of the headers of the response.
  The request has its credentials, and its secrets are marked, so that `repr()` and `describe()`
  hide them; a log line should use those, not the raw headers.
- **An exception from it fails the call, and is never retried.** The response is released. The
  core carries the exception out of the retry loop untouched, even when it is a `TransportError`,
  so a hook can never make a sent request go again. A metrics hook that fails should fail loudly in
  tests, not lose data in silence.

### Settings

| Where | `middleware` |
| --- | --- |
| Client class | a tuple, the default for its instances |
| Client instance | replaces the class's tuple |
| `with_options()` | replaces the tuple of the copy |
| Decorator, service class | not allowed |

`api.middleware` is the tuple in effect, also on a copy made with `with_options()`, so that one can
be added: `api.with_options(middleware=(*api.middleware, Extra()))`. Endpoints differ through
`request.endpoint`, which every middleware can read.

### Left out

- Async middleware that awaits. Nothing in tracing, metrics or headers needs to wait; a wait
  belongs in auth or a transport.
- Replacing a response, as a cache would. That is a transport's job.
- Middleware on an endpoint or a service. `request.endpoint` tells them apart.

## Query models

The query can already take a model, with `QueryParam(style="flat")`: each key of the object
becomes a parameter, and a `None` field is left out. The generator writes this for OpenAPI query
parameters whose schema is an object. Two things are missing:

- `Query[Filters]` alone is an error that asks for a style.
- Markers on the fields of the model are ignored. In this model, `tags` is sent as repeated keys
  and `token` under its Python name, and it is not hidden in logs:

```python
@dataclass
class Filters:
    tags: Annotated[list[str], QueryParam(style="csv")] = field(default_factory=list)
    token: Annotated[Optional[str], QueryParam("apiToken", secret=True)] = None
```

### Rules

- **A model in `Query[...]` is flat by default.** `Query[Filters]` means
  `Annotated[Filters, QueryParam(style="flat")]`. A model is a type the converter reads as an
  object with fields: a dataclass, an attrs class, a pydantic model or a `TypedDict`. An explicit
  style, such as `"deep"`, still wins. A bare `dict` still needs one.
- **Field markers apply, in flat models only.** A field may carry a `QueryParam` with a name, a
  list style (`"repeat"`, `"csv"`, `"pipe"` or `"space"`) and `secret=True`. A nested style on a
  field, or a marker of another place such as `HeaderParam`, is a `TypeError` when the client class
  is created. So is a model with field markers in a parameter of another style, such as `"deep"`
  or `"json"`: a secret field there would be sent inside one value, where it cannot be hidden. Mark
  the whole parameter `secret=True` instead.
- **Markers are read from the type hints of the model**, with `include_extras=True`. They have no
  effect where the model is a JSON body.
- **Names.** A name in the field's marker wins. Otherwise the key is the one the converter writes
  for the field, so `field_name` and pydantic aliases apply, as they do today. The library finds
  that key from the field: `field_name` of the Python name, or the alias of a pydantic field. A model
  with an unstructure hook of its own may rename, merge or drop fields, so a field marker on it is a
  `TypeError` when the class is created; without markers it works as today.
- **Checks when the class is created** are those of the markers above, and one more: two
  parameters with one wire name, across models and plain parameters, are an error. A field without
  a text form, such as a nested model, is still an error only when a call has a value for it, as
  today. Generated clients send flat object parameters whose nested fields are often left empty,
  and a check at import would break them.
- **Values.** `None` and `UNSET` fields are left out, as today. The defaults of the model apply,
  because the instance holds them.
- **Secrets.** A field marked `secret=True` is hidden in logs and in messages, as a secret parameter
  is.

### The generator

It keeps writing `QueryParam(style="flat")` for object parameters, which still works. It does not
group an operation's many query parameters into a model: keyword arguments show better in an
editor, and a model would change every generated signature.

### Left out

- Models for headers, forms or the path. A model that spreads over several places would need rules
  for each; none has been asked for.

## Together

- `call()` sees the query that a query model has filled in, with its secret fields marked.
- `call()` sees an error response before it becomes an exception.
- `exchange()` sees the 401 that auth answers, which `call()` does not.

## Implementation

### Modules

- `_errors.py`: `Problem`, its reader, and `HTTPError.problem`.
- `_base.py`: `errors` with problem types, its checks, and the `middleware` setting.
- `_middleware.py`: `Middleware`, `Exchange`, and the stepping of `call()` generators.
- `_send.py`: `Sender` drives `call()` around its retry loop, and calls `exchange()` after each
  exchange.
- `_client.py` and `_async_client.py`: `send()` gives the tuple to the sender.
- `_messages.py`: the mark on a response whose error body was cut.
- `_markers.py`: the flat default, field markers and their checks.

### Driving `call()`

The driver is a coroutine of the core, in `Sender`, so sync and async clients share it as they share
the retry loop. It advances each generator to its `yield`, outermost first, runs the retry loop,
then gives the response, or throws the error, to each generator in the reverse order. Stepping a
generator never awaits. A generator that stops early, yields twice, yields another request or
returns after an error raises the `TypeError` described above. When a generator raises after the
response arrived, the response is released, awaited and shielded as every release is, before the
exception goes on; a cancellation during the call is thrown into the generators like any error.

A hook failure in `exchange()` is wrapped in a private exception inside the retry loop, which no
retry rule matches, and unwrapped when it leaves `Sender.send()`.

### Tests

- Problem: the media type with parameters and other case, wrong member types, a body that is not
  an object, a cut body that is still valid JSON, `errors` by type before status, the checks of
  keys, one parse for the choice and `error.problem`.
- Middleware: the order of several, a header that a signing auth covers, a response that is an
  error status, an error thrown in and replaced, a swallowed error, two yields, another request
  yielded, `stream` true and false, a URL moved to another origin, `exchange()` on retries,
  redirects and the 401 of auth, a `TransportError` raised by `exchange()` and not retried, a
  cancellation thrown into `call()`, sync and async clients with the same middleware,
  `api.middleware` after `with_options()`.
- Query models: the flat default, names, list styles, secrets in logs, field markers in a `"deep"`
  model rejected, a marker of another place rejected, markers on a model with its own hook
  rejected, duplicate names, pydantic aliases, `TypedDict`, a generated flat model with an empty
  nested field still working.

## Review

Terra reviewed the first version on Dec 21, 2026: 12 findings, all of which changed the design
above. Half of one was declined: middleware may still move a request to another origin, as a
generator may; see [known issues](../known-issues.md).
