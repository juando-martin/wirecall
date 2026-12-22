# Changes

## Unreleased

**Before you upgrade:** the names `cache` and `cache_size` are now reserved on clients, and `cache` on
services too. An endpoint, a service or another attribute with one of them raises a `TypeError` when
the class is created. Rename it.

- Caching: `cache=Cache()` on a client, a service or an endpoint keeps the answers of `GET` requests in
  memory, by the rules of HTTP, and `Cache(ttl=60)` for a fixed time. It is off by default. A change
  forgets the answers of its own path only; `clear_cache(client, "/pets")` forgets another one, and
  `cache_info(client)` shows what is kept. If the credentials can change between calls,
  `Cache(key=...)` has to say whose answers they are.
- `response.from_cache` tells whether a body was kept from an earlier answer.
- `wirecall export` describes two endpoints as one operation if they differ only in one fixed value,
  such as `stream`, and in the media type of the answer. Before, it left the second one out.

## 0.7.0 (2026-12-22)

**Before you upgrade:** these raise a `TypeError` when the client class is created, though 0.6.0
accepted them. The entries below say more.

- A client with an endpoint, a service or another attribute called `middleware`. Rename it.
- A function in `errors` that makes the exception. Use a subclass of `HTTPError`, or override
  `error_for_response()`.
- A query model with markers on its fields that cannot take effect, which were ignored. Remove them.
- Two parameters of an endpoint that send one query name.
- A service that annotates a placeholder of its own path, if its endpoints have that parameter too.
  Remove one of the two.

**Changes:**

- **Fixed in this version, so upgrade if you use generators with `Retry`:** in 0.6.0 and before, a
  request could be retried, and so take effect twice, when a generator sent a `POST` or `PATCH`
  from an endpoint declared with an idempotent method such as `GET`, or a new request without the
  key from an endpoint with `idempotency_key`. Now the method that is sent decides, unless the
  request has the key. `Retry(unsafe=True)` still repeats everything. So a `GET` that a generator
  sends from a `POST` endpoint is now retried too.
- Problem details: `error.problem` reads an error body of the media type `application/problem+json`
  (RFC 9457) into a `Problem`, with `type`, `title`, `status`, `detail`, `instance` and
  `extensions`. `errors` on a client takes problem types as keys, before statuses.
- `errors` on a client is checked when the class is created: its keys must be statuses from 300
  to 599 or problem types, and its values `HTTPError` classes. Anything else, such as a function that
  makes the exception, is now an error; override `error_for_response()` for that.
- Middleware: subclasses of `Middleware` wrap every call of a client, for sync and async clients
  alike. `call()` is a generator around the retries, redirects and auth of one call, and may change
  the request before it is signed; `exchange()` hears each message exchanged with the transport,
  with copies of the request and of the headers of the response. Set `middleware` on the client
  class, the constructor or `with_options()`. The name `middleware` is now reserved on clients, so an
  endpoint, a service or another attribute of that name has to be renamed.
- Query models: a model in `Query[...]` (a dataclass, an attrs class, a pydantic model or a
  `TypedDict`) sends each field as a query parameter, without naming a style. Fields may carry a
  `QueryParam` with a name, a list style and `secret=True`, which used to be ignored, so a secret
  field was sent under its Python name and shown in logs. The default `style` of `QueryParam` is
  now `None`: `"flat"` for a model and `"repeat"` for anything else. Markers on fields that cannot
  take effect are now an error when the class is created: in a model sent with `style="deep"` or
  `"json"`, with a style for nested data, or of another kind such as `Header`.
- Two parameters of an endpoint that would send one query name are an error when the class is
  created.
- Example responses: the endpoint option `examples` maps statuses to bodies as the server sends
  them. `MockTransport(examples=True)` answers with them when no route fits, and
  `mock.use_example()` picks another status. `check_examples()` in `wirecall.testing` tells which
  examples do not fit their types. `Endpoint.key` gives `"GET /pets/{pet_id}"`, by which a
  `MockTransport(examples=...)` mapping finds them.
- `MockResponse` can be imported from `wirecall` too, so that a client with examples does not
  import `wirecall.testing`.
- The generator writes the example responses of a definition into `examples.py`, which the client
  does not import. `examples = false` in the configuration turns it off.
- A JSON body nested deeper than Python can follow is a `DecodeError` in `parse()` and
  `response.json()`, and `None` in `error.data`, `error.body` and `error.message`. Before, it
  raised `RecursionError`, also in place of the `HTTPError` of an error response.
- Async clients: `RefreshingAuth` runs token functions that block in threads of their own, at most
  64 per event loop, not in those that anyio shares. A `save` that waits for work of the loop could
  otherwise take every shared thread while that work needed one, and both would wait for ever.
- Async responses: a cancelled task still releases its connection. The close of the transport runs
  in a task of its own, so nothing stops it halfway. A cancelled task waits for it for up to 5
  seconds; then it goes on alone, with a warning in the log, and its error goes to the log too.
- A huge piece of a body is no longer copied before the size limit is checked, and the line
  splitter looks for one line ending after the other. Before, a single large piece from a transport
  could take several times its size in memory for a moment.
- Bound service paths: a service that annotates a placeholder of its own path, as in
  `user_id: int`, is called with the value, which its endpoints and the services below it then use:
  `api.users(5).orders.get(12)`. A service that already had such an annotation, and endpoints with
  that parameter, is now an error when the class is created; remove one of the two.
  `assert_same_api()` compares the bound values too.
- XML: `Xml[Model]` from the new module `wirecall.xml` reads and sends XML bodies, results and
  `error_models` with dataclasses and markers such as `XmlElement` and `XmlAttribute`. It handles
  namespaces, lists inside an element, flags and unknown elements, refuses document types, and
  needs only the standard library. `examples/webdav.py` shows it with WebDAV.
- `WaitTimeout`, `TokenError` and exceptions of your own that extend `WirecallError` can be copied
  and pickled, so they pass from one process to another. An exception with a response can only be
  copied.
- `wirecall export module:Class -o openapi.json` and `wirecall.openapi.export()` write the OpenAPI
  3.1 definition of a client class. It says only what the class knows, and lists the rest.
- `PartialError`, for methods around endpoints that report a success although parts failed, such as
  bulk calls and `207 Multi-Status`. It has the whole answer and the failures.
- A field that is `None` in a model sent flat in the query is left out, whatever the converter writes.
  Before, it could be sent as an empty parameter, as in `?status=`, with `PydanticConverter` and
  `CattrsConverter`, or if `None` was not its default. Send `""` for an empty one.
- When closing a connection fails, the log has only the type of the error, because its text could
  hold a URL with a secret.
- `error_models` accepts types that bring a reader of their own, with `ReadWith` or `__reader__`.
  `error.body` is `None` when such a reader raises a `ValueError`, `TypeError` or similar.

## 0.6.0 (2026-12-21)

- Webhooks: `read_webhook(body, headers, signature=StandardWebhooks(secret), model=Event)` checks
  the signature of a webhook on its raw bytes and reads the body into a model. `HmacSignature`,
  `StripeSignature` and `SlackSignature` cover other senders, and a failed check raises the new
  `SignatureError`. Generated clients get `webhooks.py`, with a `Webhook` for each webhook and callback
  of the definition. Its `Webhooks` class, a `WebhookSet`, picks the webhook by constants of the body
  that no other webhook could have, or `find()` picks it by name, for APIs such as GitHub that name the
  event in a header. The set reads with the converter settings of the client.
- The headers of webhook signatures are hidden in logs and `repr()`, as `Authorization` is, and so is
  the header of an `HmacSignature` in the headers that a check gets.
- Server-sent events: `Stream.last_event_id` and `AsyncStream.last_event_id` give the id to send as
  `Last-Event-ID` after a stream breaks, also one that came in a block without data.
- A dataclass field with `init=False` is read from the data after `__init__`, so a model that was
  written is read back the same. Before, its value in the data was ignored.
- `max_line_length` counts the bytes of UTF-16 and UTF-32 lines as they arrive. Before, it counted
  their UTF-8 form, so a line could be up to twice the limit.
- After a 401, `RefreshingAuth` fetches the new token after the wait for the rate limit, not before,
  so that a short-lived token is still valid when it is sent. If the request could not be sent again
  within `max_wait` or the deadline, the 401 is the result, and no token is fetched.
- Waiters read a date in `Retry-After` with the clock that they started with, as their deadline.
- The docstring of `OffsetPages` says that `start` is where the API begins counting, 0 or 1. To skip
  items, give the offset in the call.
- Generated clients: `prefixItems` gives `Tuple[...]` when the length is fixed, and `List[Any]` when
  any items may follow; before, the type was too narrow. An enum of only `null` gives `None`. A
  relative server of an operation is joined with the server of the client. Error bodies that are not
  JSON or text get a note. The key `stream` is never sent with a value that its schema forbids, also
  through `allOf`. Data with a property `data` is not taken for the end of a stream.

## 0.5.1 (2026-12-21)

- `RefreshToken`: a call that waited while another fetched a token gets it with the life that it has
  left, or fetches its own if that token expired while it waited. Before, `RefreshingAuth` counted
  the whole life from when that call began to wait, and could send a token that had expired, by up to
  the time that the token request took.

## 0.5.0 (2026-12-21)

- Rate limits: `request_rate_limit=RateLimit(10, per=1.0)` on a client, a service or an endpoint
  makes requests wait in place of being refused with 429. The limits of all three add up. After a
  429 with `Retry-After`, every call under the same limits pauses. A request that would wait longer
  than `max_wait` raises the new `RateLimitExceeded` without being sent.
- OAuth2 helpers: `RefreshingAuth(ClientCredentials(url, id, secret))` and
  `RefreshingAuth(RefreshToken(url, id, secret, refresh_token=..., save=...))` send the request for
  a token. `RefreshingAuth` renews a token before it expires if its function returns the new `Token`
  with `expires_in`. A replaced refresh token is kept and passed to `save`. Errors of the token
  endpoint raise the new `TokenError`. Generated clients show the helper that fits an OAuth2 scheme.
- Waiters: `wait_until(call, done, interval=2, deadline=300)` and `async_wait_until()` call
  something until a condition holds, obey `Retry-After`, and raise the new `WaitTimeout` with the
  last result at the deadline.
- **Changed:** `request_rate_limit` is a reserved name on services and clients. An endpoint or a
  service that has it needs another name.
- **Changed:** the `flow()` of an auth object in a sync client gets an error response with its body
  read and its connection released, as in async clients.

## 0.4.0 (2026-12-20)

- Lists in pages: the option `pagination` with `CursorPages`, `LinkPages`, `OffsetPages` or
  `NumberPages`, and the results `Paginated` and `AsyncPaginated`. A `PageError` says that a loop
  cannot go on, for example because the next link leads to another server.
- Server-sent events: `Stream[Event[Chunk]]` and `AsyncStream[Event[Chunk]]`.
- The option `json={"stream": True}` puts fixed keys in a JSON body.
- `wirecall generate` writes paginated endpoints, if `[[pagination]]` in the settings or the extension
  of Fern or Speakeasy says how the pages are linked. It lists the endpoints that look like it.
- **Changed:** `wirecall generate` reads server-sent events as `Stream[Event[...]]`, not as `Lines`. An
  endpoint that answers with JSON or with events gets two methods, such as `create` and
  `create_stream`. The new settings `result_media` and `events` of an operation adjust this.

## 0.3.0 (2026-12-20)

- The licence is now Apache-2.0. Versions up to 0.2.1 stay under GPL-3.0-or-later. The author
  claims no rights over the code that `wirecall generate` writes.
- `wirecall generate` writes sync and async clients for an OpenAPI 3 definition, with
  dataclasses for its models. YAML needs the new extra `wirecall[openapi]`.
- `QueryParam` and `FormParam` can send nested values: the styles `deep`
  (`total[gte]=5`), `flat`, `json` and `mixed`. Lists can also be joined with `pipe` and `space`.
- `error_models` on an endpoint, a service or a client gives the types of error bodies,
  and `HTTPError.body` returns them.
- `Converter(unions="best")` reads unions of models that have nothing to tell them apart.
- A field such as `kind: Union[Literal["cat"], str]` also tells the models of a union apart.
- `base_url` on an endpoint, for APIs with several servers. With `auth=None`, such a server
  gets neither the credentials nor the headers of the client.
- `multipart=True` on an endpoint sends a form without files as `multipart/form-data`, and
  `FormParam(content_type=...)` gives the media type of a field.
- `MultiAuth` sends several credentials at once.
- `Json[str]` and `Json[bytes]` send and read JSON, where the plain types are raw. `JsonBody`
  is their marker.
- `Upload` is the type of what a file parameter accepts.
- After a redirect to another origin, only the known `Content-*` and `Accept-*` headers are
  kept. Before, a header such as `Content-Api-Key` went to the other server too.
- Unions inside unions are read quickly. The time doubled with each level.
- Reading a body gets only what is left of the deadline after the headers, not all of it again.
- Two parameters for one placeholder or one key of the body are an error when the class is
  created, and so is a media type for an embedded body. Before, one of them was ignored.
- `Converter` reads generic `TypedDict` classes and those that inherit from one, tells `Literal[1]` from `Literal[True]`,
  and tries the other members of a union, such as a `dict`, if the model of the tag does not fit.
- If the data does not have the tag of a union, a required field that only one model has
  decides. Before, the data was rejected.
- Two keys of a `dict` that become the same, such as `"1"` and `"01"` as `int`, are an error.
  Before, the last one won.
- All the digits of a `Decimal` that pydantic reads through an `AliasPath` are kept.
- Threads that use a service for the first time at once get the same object.
- A line as long as `max_line_length` may end with `\r\n`, and a negative chunk size is an error.
- `assert_same_api` compares what iterators yield, and `read_request` does not take
  `X-Content-Length` for `Content-Length`.

## 0.2.1 (2026-12-19)

- A synchronous stream that has failed no longer looks finished. The first error is raised
  as before, but reading on now raises a `RuntimeError` and not the normal end of the
  data, also after the `DecodeError` of a bad item. This concerns `Stream`, `Lines`,
  `ByteStream`, `TextStream`, `iter_bytes()` and `iter_lines()`.
- Async streams raise the same `RuntimeError`. Before, they repeated `TransportError`, so a
  loop that caught it and read on never ended.
- To try again after an error, open a new stream by calling the endpoint again.

## 0.2.0 (2026-12-19)

- `AsyncClient` and `AsyncService`, for endpoints written with `async def`. Retries,
  redirects, authentication and deadlines follow the same rules as in `Client`.
- `AsyncStream` and `AsyncLines`, which are opened with `async with`, and
  `AsyncClient.stream()` for streams that are not declared.
- In async clients, raw bodies can be async iterables, and `BearerAuth` and
  `RefreshingAuth` accept async functions. Own auth classes can add `async_flow()`.
- `Stream.response` gives the status and headers of a stream.
- `AsyncHttpxTransport`, `AsyncResponse`, `AsyncAuth`, `AsyncTransport` and
  `wirecall.testing.AsyncMockTransport`.
- `wirecall.testing.assert_same_api` checks that the sync and the async form of a client
  have the same endpoints.
- `HTTPError.response` is annotated as the new `BaseResponse`. Nothing changes at run
  time, but type checkers now reject `error.response.wait()` and other methods that only
  a synchronous `Response` has.
- Importing a client with many connected models is much faster, because each model is
  checked once and not for every endpoint.
- The guide and the example put `...` after the docstring of an endpoint, which pyright
  needs.

## 0.1.2 (2026-12-19)

Fixes of problems found in a review of 0.1.1:

- An API key in the query string stays hidden in logs and errors when a redirect
  or a followed link repeats it.
- Credentials and headers are sent to a `base_url` with an international host name.
- Headers given to `client.request()` survive a redirect within another origin.
- A `deadline` also covers calls that return `None` or `Headers`, and the error
  responses of streaming calls.
- `Client.send()` applies the timeout and the deadline of the client to a request
  that has no timeout of its own.
- `timeout` and `deadline` given to `client.request()` win over `with_options()`.
- An error status is reported even if its body is broken or arrives too late.
- A charset that Python cannot use for text is treated as UTF-8.
- Uploads, forms and bodies with a declared type keep their own `Content-Type` when
  the client has a default one.
- `client.request()` keeps `query` if the URL has a fragment.
- `camel_case` keeps underscores at the start of a name.
- `PathParam` can name a placeholder of an enclosing service. A name that does not
  exist is now reported when the client class is created, not the service class.
- Pydantic models: strict models can be read, `Decimal` keeps its digits, fields
  that are `UNSET` are left out, and `validation_alias` is understood in unions.
- `TypedDict`: `Required` and `NotRequired` work with postponed annotations and in
  tagged unions.
- Unions can be told apart by a `Literal` of an enum member.
- Models can derive from a filled-in generic class, such as `Page[Pet]`.
- A dataclass with a required `InitVar` is rejected early as a result type.

## 0.1.1 (2026-12-19)

First version on PyPI. The library itself has not changed.

## 0.1.0 (2026-12-19)

First version: declarative endpoints, services, the built-in converter and the
pydantic and cattrs adapters, streams, authentication, retries, deadlines,
redirect rules, and the testing tools.
