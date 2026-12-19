# Method bodies: stubs, generators and plain methods

The body of the decorated method picks one of two modes.

| Mode | Detected when | Gets the request | Sees the raw response | Result |
| --- | --- | --- | --- | --- |
| Stub | Body is `...`, `pass`, a docstring only, or a bare `raise NotImplementedError` | No | No | Response read by the return annotation |
| Generator | Body contains `yield` | Yes, through a `request` parameter | Yes, before any status check | The generator’s return value |

Any other body raises a `TypeError` at import time, with a message that suggests a generator or a plain method. An `async def` endpoint belongs in an [`AsyncService`](async.md) and is always a stub.

*Diagram: The body mode only changes what runs around the send (call pipeline · 2 body modes, 1 shared send)*

A generator’s `request` parameter must be keyword-only or the last parameter. It is written `*, request: Request = INJECTED`. A stub may not declare one.

## Stub

```python
@GET("/{pet_id}")
def get(self, pet_id: int) -> Pet: ...
```

## Generator: full control over request and response

```python
@GET("/{pet_id}")
def find(self, pet_id: int, *, request: Request = INJECTED) -> Generator[Request, Response, Optional[Pet]]:
    response = yield request
    if response.status_code == 404:
        return None
    return response.parse(Pet)        # checks the status, then reads a Pet
```

To change a request before it is sent, edit it and parse the response in one line:

```python
@GET("/inventory")
def inventory(self, *, request: Request = INJECTED) -> Generator[Request, Response, Dict[str, int]]:
    request.headers["X-Trace-Id"] = self.client.new_trace_id()
    return (yield request).parse(Dict[str, int])
```

Declaring `client: "PetStore"` in the service’s class body gives `self.client` its precise type.

A generator may yield any number of times, so it can send again after looking at a response:

```python
@GET("/report", deadline=300)
def report(self, *, request: Request = INJECTED) -> Generator[Request, Response, Report]:
    response = yield request
    while response.status_code == 202:              # not ready yet
        response.wait(default=1)
        response = yield request
    return response.parse(Report)
```

`response.wait()` sleeps for the time in `Retry-After`, or for `default` seconds without one. It reads both forms of the header, seconds and a date, and treats a date in the past as zero. If the wait is longer than the time left before the deadline, it raises `DeadlineExceeded` at once, so a server that asks for a day cannot hold up the call. `retry_after()` returns the same number without sleeping.

With automatic redirects off, a generator can also follow a redirect itself, for example to inspect the destination before resending a body:

```python
@POST("/upload", follow_redirects=False)
def upload(self, data: Body[bytes], *, request: Request = INJECTED) -> Generator[Request, Response, Result]:
    response = yield request
    if response.status_code in (307, 308):
        target = urljoin(request.url, response.headers["Location"])
        if urlsplit(target)[:2] != ("https", "uploads.example.com"):
            raise ValueError(f"unexpected redirect to {target}")
        request.url = target
        response = yield request          # same method and body, new origin
    return response.parse(Result)
```

The redirect rules about bodies and HTTPS apply only to automatic redirects, so the check is up to the generator. Credentials are still left out for another origin.

Rules:

- `response.parse(tp)` follows the return-type table. It rejects an unfollowed 3xx even with `follow_redirects=False`, so a redirect that the generator did not handle is never read as a result. `parse(tp, check=False)` skips the status check, to read error bodies.
- Returning before the first `yield` skips the call, for example to serve from a cache.
- Each response is closed when the next request is yielded, and the last one when the generator ends, unless the result is a stream that now owns it.
- A transport error is raised inside the generator at the `yield`, so `try`/`except` can implement a fallback.
- The returned value is final. Returning a `Response` from an endpoint whose result type is something else raises a `TypeError` that points to `parse()`.
- Yielding a request whose body is an iterator or a non-seekable stream for a second time raises `BodyNotReplayable`.

## Plain methods

A method without a decorator needs nothing from the library. It is the simplest way to validate input, cache, compute an argument or combine endpoints:

```python
class Stores(Service, path="/store"):
    client: "PetStore"

    @GET("/inventory")
    def _inventory(self, x_trace_id: Header[str]) -> Dict[str, int]: ...

    def inventory(self) -> Dict[str, int]:
        return self._inventory(self.client.new_trace_id())
```

| Need | Use |
| --- | --- |
| Fixed header or query parameter | `headers=` or `query=` |
| Computed argument, validation, cache | A plain method |
| Credentials or signing | `Auth` |
| Something on every call | `Client.send()` |
| The built request or raw response of one endpoint | A generator |

## Detecting a stub

At import time the library compiles reference stubs and compares each method with them in the same interpreter. Two functions match when their `co_code`, `co_names` and `co_consts` are equal, ignoring the docstring constant and any `NOP` instruction. With `-OO`, Python 3.11 and 3.12 leave a `NOP` where the docstring was. Bytecode alone is not enough: on Python 3.13 `return 5` has the same bytecode as a docstring-only body, and `raise ValueError` the same as `raise NotImplementedError`.

A body that compiles to the same code as `pass`, such as `return None`, a bare `return` or a lone annotation, also counts as a stub. Nothing is lost, because such a body does nothing. A body with only an `assert` is rejected normally, but under `-O` Python removes the `assert` and leaves a stub.

This rule was checked on Python 3.11 to 3.14, each also with `-O` and `-OO`; the tests run the same cases on every supported version. `raise NotImplementedError("message")` is not recognised, so it needs `stub=True`.

## Alternatives considered

- **A hook mode:** a plain body that runs before the send. Generators and plain methods already cover it. It also needed a special return value to mean “send now”, and it turned any accidental body into valid code.
- **A context variable** (`current_request()` inside the body). It is implicit and hard to type, and it cannot show the response.
- **Separate `before` and `after` decorators.** They split one endpoint’s logic across functions and duplicate the generator mode.
- **Generators that yield once.** Simpler, but it rules out polling, fallbacks and resending after a token refresh.
- **Returning the raw `Response` from a generator and letting the library read it.** Shorter, but a type error under the declared result type.
