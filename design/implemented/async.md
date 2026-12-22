# Async clients

`AsyncClient` and `AsyncService` mirror `Client` and `Service`. Decorators, markers, options,
models and converters are the same, and so is the code for retries, redirects, authentication
and deadlines. For several requests in one call, see [Logic around a request](#logic-around-a-request).

```python
class AsyncPets(AsyncService, path="/pet"):
    @GET("/{pet_id}", none_on=404)
    async def get(self, pet_id: int) -> Optional[Pet]: ...

    @GET("/events")
    def events(self) -> AsyncStream[Pet]: ...

class AsyncPetStore(AsyncClient):
    pets = service(AsyncPets)

async with AsyncPetStore("https://petstore.example.com/v2", timeout=10) as api:
    pet = await api.pets.get(1)
    async with api.pets.events() as events:
        async for pet in events:
            print(pet)
```

## The two forms

The goal is to [generate both forms](openapi.md) from one definition, so they
differ only by fixed rules:

| Sync | Async |
| --- | --- |
| `Client`, `Service` | `AsyncClient`, `AsyncService` |
| Own classes: `PetStore`, `Pets` | `AsyncPetStore`, `AsyncPets` |
| `def get(...) -> Pet` | `async def get(...) -> Pet` |
| `def events(...) -> Stream[Pet]` | `def events(...) -> AsyncStream[Pet]`, also a plain `def` |
| `Lines`, `Response` | `AsyncLines`, `AsyncResponse` |
| `def all(...) -> Paginated[Pet]` | `def all(...) -> AsyncPaginated[Pet]` |
| `ByteStream`, `TextStream` | `AsyncStream[bytes]`, `AsyncStream[str]` |
| `with`, `for`, `api.close()` | `async with`, `async for`, `await api.close()` |
| `api.request(...)`, `api.send(...)` | The same with `await` |
| `HttpxTransport`, `MockTransport` | `AsyncHttpxTransport`, `AsyncMockTransport` |
| `Body[Iterable[bytes]]` | `Body[AsyncIterable[bytes]]` |

Method names stay the same (`close()`, not `aclose()`), so that only `await` differs. Nothing
is known about a response until `async with` is entered, so some sync forms have no copy:

| Sync | Async |
| --- | --- |
| `Optional[Stream[T]]` with `none_on=404` | Catch `NotFound` around the block |
| `WithResponse[Stream[T]]` | Use `events.response` |
| `request(..., returns=Stream[T])` | `async with api.stream(method, path, returns=AsyncStream[T])` |
| A generator | A plain `async def` method that calls other endpoints |

An async generator cannot return a value, and a plain generator could not `await` anything.
That is why async clients have no generator endpoints.

## Logic around a request

A plain `async def` method can do what a generator does, with a private endpoint and two public
functions:

```python
@GET("/report/{report_id}", deadline=300)
async def _report(self, report_id: int) -> Report: ...

async def report(self, report_id: int) -> Report:
    request = build_request(self._report, report_id)
    response = await self.client.send(request, stream=False)
    while response.status_code == 202:
        await response.wait(default=1)
        response = await self.client.send(request, stream=False)
    return response.parse(Report)
```

- The deadline starts in `build_request()` and covers every send of that request and the waits.
  It does not interrupt other code of the method.
- `send()` returns the response whatever its status; `parse()` checks it. The body has been read
  and the connection is free by then.
- An error body is read up to 1 MiB, as in a generator, and `parse(..., check=False)` does not
  tell that it was cut. A private endpoint that returns `AsyncResponse` with
  `raise_for_status=False` gives it whole.
- `none_on` has no effect, because the method reads the response itself.

An object `call`, injected into the body of an `async def` endpoint, was designed and dropped on
Dec 22, 2026. It would save the private endpoint, and nothing else that this pattern lacks. In
return it needed rules for overlapping sends, for cancellation and for most options, and type
checkers would show callers a parameter that is not theirs. It can still be added without
breaking anything.

## Structure

| Module | Contents |
| --- | --- |
| `_base` | `BaseService` and `BaseClient`: declarations, settings, building requests, reading results |
| `_client`, `_async_client` | Calling, closing, and the public signatures |
| `_send`, `_core` | One `Sender` for both; see [Sending](sending.md#one-core-for-sync-and-async) |
| `_messages` | `BaseResponse`, with `Response` and `AsyncResponse` derived from it |

## Checks and limits

- **Mixing forms is an error when the class is created:** an `async def` in a `Service`, a
  plain `def` endpoint or a generator in an `AsyncService`, and a service of the other form.
- **`async with` sends what a plain `def` declares:** an `AsyncStream`, `AsyncLines`, or an
  `AsyncResponse` with `stream=True`. Everything else needs `async def`.
- **Sync result types, `none_on` and `WithResponse` on a stream, and custom readers with
  `stream = True`** are errors at import time too. Each message names what to use instead. Streaming readers would need an
  async form of `Reader`.
- **Bodies are read before author code sees them.** A `BaseResponse` whose body has not been
  read raises an error that names `await response.read()`. Before `flow()` of an auth object
  gets a 4xx or 5xx response, the client reads it, because a flow cannot wait. Sync clients do
  the same, so that the connection is free while a flow renews a token.
- **The name `stream` is reserved** in async clients, for `AsyncClient.stream()`. In `Client`
  it would take a name that existing clients may use for an endpoint.
- **A client belongs to one event loop.** Tasks can share it, but it cannot be kept between two
  calls of `asyncio.run()`. One stream belongs to one task.
- **Converting a large JSON body blocks other tasks.** wirecall does not start threads for it,
  and the functions that users pass, such as converter hooks, must not block.
- **asyncio is supported. trio is tested but not promised.** Leaving a stream early on trio can
  show a warning about the generators of the HTTP library.

## Streams

- **Calling** checks the arguments and builds the request. **Entering** starts the deadline,
  sends, checks the status and ends the deadline. **Leaving** closes the connection.
- A stream can be entered once. Iterating or using `response` before raises an error. An
  unopened `AsyncResponse` raises one for every attribute, and becomes the real response
  when it is entered.
- **An interrupted stream cannot go on.** After an error, a timeout or a cancellation inside
  `anext()`, the next one raises a `RuntimeError`, as in [sync streams](results.md#streaming-rules),
  so that lost data does not look like the end.
- `await api.send(request, stream=True)` is the low-level way. It returns an open response,
  which the caller must close.
- **No async generators.** `AsyncItems` is a class with `__anext__`, because Python finishes
  a dropped async generator late. `iter_bytes()` and `iter_lines()` return it too.
- **Shared decoding.** `BytePieces`, `TextPieces`, `LineSplitter`, `JsonLines` and `Events` take pieces
  and give items, for both kinds of stream.

## Uploads

`AsyncContent` wraps an async iterable. An iterator or an open async file can be read once,
so it is not sent again. Async files cannot be parts of a form; pass the path instead.

## Waiting

`async_wait_until()` is the async form of [`wait_until()`](waiters.md). The condition stays an ordinary function. A stream it gets by mistake is closed in a task of its own on asyncio, waited for however often the call is cancelled, because a shielded scope of anyio does not stop `task.cancel()` and `asyncio.shield()` reports a failed close by itself in Python 3.14.

## Tokens

- `AuthSteps` runs `async_flow()` if an auth object has it and the client is async, and
  `flow()` otherwise. Both get error responses whose body has been read, unless the caller
  streams them.
- A subclass that overrides only `flow()` keeps its effect. If it would have to wait for a
  token, that is an error which asks for `async_flow()`.
- Signing a body with `iter_content()` in `flow()` reads files on the event loop. Large files
  can be signed in `async_flow()`, from a worker thread.
- `RefreshingAuth` awaits async functions and runs others in a worker thread. So the [OAuth2 helpers](oauth2.md), which block, need no async form. These threads are not those that anyio shares with everything else: each event loop has a limiter of its own for them, of `TOKEN_THREADS` (64). Each `RefreshingAuth` runs at most one fetch in a loop, so the cap matters only for servers with one auth per signed-in user, where it keeps thousands of fetches from starting thousands of threads. A `save` that waits for work of the loop with `anyio.from_thread.run()` could otherwise take every shared thread, while that work needs one.
- **The fetch has its own task**, so a deadline or a cancellation ends the wait of one call
  and not the fetch. Its token is kept, because a login service may accept a refresh token
  only once. Later calls join the running fetch. If it fails, every waiting call gets the
  error, and the next call tries again. Only the end of the event loop stops a fetch.
- anyio has no tasks without a block, so this uses `asyncio.create_task()`, or a system task
  on trio.
- **One fetch per event loop.** An object that is shared between loops can fetch once
  in each.
- **Recursion** is found with a context variable, in sync clients too. It follows a call into
  its tasks and worker threads. It stops counting when the fetch ends, so a task that
  outlives it can ask for a token.
- A sync client rejects an async token function when it is created, or at the first call if
  the function only returns an awaitable.

## Transport

`AsyncHttpxTransport` follows the [rules for every transport](sending.md#requests-responses-and-transport),
and:

- It waits up to `pool_timeout`, 60 s by default, for a free connection. The deadline of a
  call shortens it, and the connect timeout does not apply. In a trial with the limits of the
  sync transport, 500 of 1000 calls of 1 s that started together failed with `PoolTimeout`.
  `None` sets no other limit. It is not the default, because calls would then hang without an
  error if streams held every connection.
- It reads request bodies in a worker thread, one piece at a time, because files block.
- When a task is cancelled, its connection is closed and nothing more is read. The request is
  not retried, and the cancellation is not turned into an exception of wirecall. The source of the
  body, an async generator that may hold cancel scopes or context variables, is closed in the task
  that read it, as before. The `close` of the transport, which is called
  once, runs in a task of its own, so nothing stops it halfway. The caller waits for it, and its
  error is raised once, to that caller. A cancelled caller waits for up to `RELEASE_TIMEOUT` (5 s),
  shielded, and then its cancellation goes on; an error of the close goes to the log, and if the
  close has not ended, it goes on alone, with a warning. Another `close()` waits for the same
  release, unless the first caller gave up on it.
- It silences the logs of httpx2 through a context variable, which must never stay set across
  a `yield`. Another task could not reset it.

## Comparing the two forms

`assert_same_api(PetStore, AsyncPetStore)` in `wirecall.testing` analyses the endpoints of both
classes as a client does, applies the [fixed rules](#the-two-forms) to the sync
one, and lists every difference. It was tried on the generated clients for GitHub and Stripe.

- It compares values without `==`, such as markers of other people, by their attributes.
  Functions must be the same object.
- `List[int]` and `list[int]` are the same type, and so are `Optional[int]` and `int | None`.
- It also compares the class settings. Of the converters it compares the class and the names
  of parameters, because nothing else can be compared in general.
- A sync endpoint called `stream` cannot exist in an async client. The message says so.

## Testing

`tests/forms.py` derives an async client from a sync one by the fixed rules, so the cases of
`test_sending.py` run on both forms. `test_async.py` covers what only async clients do, on
asyncio and partly on trio. Two tests keep a second task ticking, during uploads and during
a slow token function, and fail if the event loop is blocked.
