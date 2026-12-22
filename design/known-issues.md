# Known issues

Dec 21, 2026

Reviews by people and by models flag more than gets fixed. This page keeps what was flagged and **not**
fixed, so that nothing lives only in a conversation:

- **Open bugs:** real, but small enough to wait.
- **Open risks:** could happen in a rare setup; nothing has shown it yet.
- **Decisions:** flagged as a problem, but the behaviour is intended. The reason is in the design
  chapter linked from each row.
- **Not bugs:** findings that were wrong, listed so that they are not raised again.

**Rule:** a finding that is declined, set aside or left for later goes here when it is declined, with
the review it came from and the reason. A fix removes its row, in the same commit.

Each row was checked against the code of Dec 21, 2026, most of them with a test. The sources are:

| Short name | Review |
| --- | --- |
| Library, Dec 19 | Terra, code review of the whole library, 51 findings |
| Pages code, Dec 20 | Terra and GPT-5.3 Codex, code review of pagination and server-sent events, 32 findings |
| Pages design, Dec 20 | Terra, design review of pagination and server-sent events, 24 findings |
| OAuth2, Dec 21 | Terra, design and code reviews of the OAuth2 helpers |
| Waiters, Dec 21 | Terra, code review of the waiters |
| Fixes, Dec 21 | Terra and `/code-review`, reviews of the fixes for 0.6.0 |
| Design 0.7.0, Dec 21 | Terra, design review of problem details, middleware and query models, 12 findings |
| 0.7.0, Dec 22 | `/code-review` of each feature and Terra of the three together, reviews of the code for 0.7.0 |
| OpenAPI export, Dec 22 | Two `/code-review` rounds and two of Terra, reviews of the export |
| Release review, Dec 22 | `/code-review` and Terra, everything since 0.6.0, before 0.7.0 |
| Risks, Dec 21 | Six `/code-review` rounds and Terra, reviews of the fixes of three open risks after 0.6.0 |

## Open bugs

None. Of the 15 that the reviews of Dec 19 to 21 left open, 13 were fixed for 0.6.0 (see
`CHANGES.md`). One became a decision below, because its fix broke the meaning of `expires_in`. Of
another, relative servers, only the servers of operations were fixed; that of the whole definition
is a decision below.

## Open risks

Three more were fixed after 0.6.0: threads for token functions, releasing a cancelled response,
and memory for one huge piece of a body. One is left.

| Area | Risk | Source |
| --- | --- | --- |
| Rate limiting, OAuth2 | After a 401, the wait for room before the new token takes no place. If another request takes the room first, the request with the new token waits again, within what is left of `max_wait`, so a token that lives less than that wait could expire. Taking the place before the token is fetched would hold it during the fetch | Fixes, Dec 21 |

## Decisions

| Area | Flagged | Kept because | Where |
| --- | --- | --- | --- |
| Query models | A converter that writes a marked field under its key and also copies it under another key sends the copy unmarked | The check catches a field that a converter renames or drops, which is what hooks do; copying a field on purpose defeats any check short of comparing every value (0.7.0, Dec 22) | [Parameters](implemented/parameters.md) |
| Middleware | A `call()` that moves a request to another origin sends the query and the body there, secrets in the query included; only credentials and unsafe headers are held back, and `resend_body_to` does not apply | Middleware is the author's code, as a generator body is, and a generator that moves the URL follows the same rule; the middleware wrote the URL it sends (Design 0.7.0 and its `/code-review`, Dec 21) | [Middleware](implemented/middleware.md) |
| Async | asyncio code that swallows a cancellation without `uncancel()` still counts as cancelled when it closes a response: the wait for the release is limited to 5 s, and an error of the close is logged, not raised | asyncio asks code that swallows a cancellation to call `uncancel()`; `task.cancelling()` is the only way to see a cancellation that was delivered once (Risks, Dec 21) | [Async](implemented/async.md) |
| OAuth2, async | If 64 token functions each wait for a fetch of another `RefreshingAuth` through `anyio.from_thread.run()`, the inner fetches find no thread and all wait | The cap keeps one auth per signed-in user from starting thousands of threads; 64 nested fetches at once is far from usual use (Risks, Dec 21) | [Async](implemented/async.md) |
| Lines | For UTF-16 and UTF-32 bodies, a line is copied from the decoded piece before its length is checked | The decoder has already turned the whole piece into text, so the copy at most doubles it, and only for wide charsets (Risks, Dec 21) | [Results](implemented/results.md) |
| Sending | A plain `flow()` cannot read an error body that the caller streams | The caller asked to stream it; `async_flow()` can read it, and the error says so | [Sending](implemented/sending.md) |
| Sending | An endpoint with its own `base_url` gets the credentials of the client | Whoever writes `base_url` by hand chooses the server. The generator gives such endpoints `auth=None` unless `trusted_servers` lists them | [`docs/sending.rst`](../docs/sending.rst), [OpenAPI](implemented/openapi.md#other-parts) |
| Sending | `auth=None` on the server of the client leaves out only the credentials, not the headers of the client | A login endpoint still needs headers such as the version of the API. Only endpoints on another server lose both | [`docs/sending.rst`](../docs/sending.rst) |
| Deadlines | A call can overrun its deadline by one blocking step: a connection and the wait for headers, or one read of the body | The deadline is checked between blocking steps, and each timeout is shortened to the time left | [Errors and settings](implemented/errors-and-settings.md#timeout-and-deadline) |
| Async | A cancellation waits up to 5 s for the close of a transport; a close that takes longer goes on alone, with a warning | The close is called once, so it runs in a task of its own and is never stopped halfway; the short wait keeps a cancelled caller from closing the client under it | [Async](implemented/async.md) |
| Sizes | Streams have no total size limit | A long stream is often the point; `max_line_length` bounds each line | [Results](implemented/results.md) |
| Converter | `Union[Literal["a"], str]` counts as a tag, also where the required keys of another model would fit better | Enums that accept new values must still work as tags | [Converter](implemented/converter.md) |
| Rate limiting | A request whose sleep ends after `max_wait` is still sent if there is room | Failing would throw away a request that can be sent now | [Rate limiting](implemented/rate-limiting.md) |
| OAuth2 | A `token_type` that is missing or `null` counts as `bearer` | Many servers leave it out | [OAuth2](implemented/oauth2.md#reading-the-answer) |
| OAuth2 | A token measured by another clock, as before or after `fake_clock()`, has no known expiry, and only a 401 renews it | Fetching again would add requests that a test does not expect | [OAuth2](implemented/oauth2.md) |
| OAuth2 | One `RefreshingAuth` in two event loops, or in a sync and an async client, can fetch a token in each at the same time | As before the helpers; a 401 gets a new token if the server ended the older one | [OAuth2](implemented/oauth2.md) |
| OAuth2 | A call to `RefreshToken` that waited for the lock and then fetched its own token is renewed somewhat early: `RefreshingAuth` counts its life from before the wait. Safe, one request more | `expires_in` means seconds from now. Counting exactly would need the helper to say when it asked, which `Token` cannot carry | [OAuth2](implemented/oauth2.md) |
| OAuth2 | A sync call can overrun its deadline by the fetch of a token | As every token function; `save` should return soon | [OAuth2](implemented/oauth2.md) |
| Pages | An `Idempotency-Key` that the caller gives is sent with every page | It is the caller's choice. A server that answers each page with the first one then makes the loop raise `PageError` | [Pagination](implemented/pagination.md#rules-for-each-request) |
| Pages | An empty page ends `OffsetPages` without `step`, whatever `total` says | The offset could not grow | [Pagination](implemented/pagination.md) |
| Pages | Two equal pages in a row are an error, for lists of objects without `more`, `total` or `pages` | Some servers answer every number after the last one with the last page | [Pagination](implemented/pagination.md#rules-for-each-request) |
| Pages | `null` in place of the list counts as an empty list | Servers written in Go send it for an empty list | [Pagination](implemented/pagination.md#rules-for-each-request) |
| Pages | A server that invents new cursors for ever is not stopped, and there is no limit to the number of pages | It cannot be told from a long list | [Pagination](implemented/pagination.md#rules-for-each-request) |
| Events | `[DONE]` ends a stream of JSON data, even when no definition says so | It is not valid JSON, so it can mean nothing else | [Server-sent events](implemented/server-sent-events.md) |
| Events | No automatic reconnection, and a POST that streams is not retried after it was sent | It could pay for an AI answer twice | [Server-sent events](implemented/server-sent-events.md#no-automatic-reconnection) |
| Events | The read timeout applies between events, and comments count as data, so a server that sends a byte now and then keeps a stream open | That is what comments for keeping the connection alive are for | [Server-sent events](implemented/server-sent-events.md#no-automatic-reconnection) |
| Events | The type of `data` does not depend on the name of the event | Unions fit the APIs tested; `Event[str]` is the way out. Types by name can come later without a change | [Server-sent events](implemented/server-sent-events.md) |
| Generator | Whether events are described as a whole or only by their data is guessed | The guess is noted, and `events = "data"` or `"envelope"` in the settings decides | [Server-sent events](implemented/server-sent-events.md#in-the-generator) |
| Generator | Without `events` in the settings, an object whose only properties are among `event`, `data`, `id` and `retry`, with `data` the constant `[DONE]`, is taken for the end of the stream | That is how definitions describe the end as a whole event; `events = "data"` decides otherwise | [Server-sent events](implemented/server-sent-events.md#in-the-generator) |
| Generator | A relative server of the whole definition, such as `/api/v3` of Petstore, gives no `base_url` | It is relative to where the definition was found, which the command does not know, because it reads only files. The command notes it, and the client takes `base_url=` when it is created. A relative server of an operation is joined with the server of the client | [OpenAPI](implemented/openapi.md#other-parts) |
| Generator | A `stream` key that is always `true` leaves out the method for the JSON answer | The definition allows no other value; the command notes it | [Server-sent events](implemented/server-sent-events.md#in-the-generator) |
| Generator | `step: "$request.limit"` of Fern pagination is not used; the items are counted | `step` of `OffsetPages` is a place in the answer, and counting gives the same unless the server filters pages | [Pagination](implemented/pagination.md#in-the-generator) |
| Generator | A model used both ways keeps optional `readOnly` and `writeOnly` fields | A second class for each costs more than it helps | [OpenAPI](implemented/openapi.md) |
| Generator | An optional body with required fields cannot be left out | The signature would no longer say which fields are needed. The command notes it | [OpenAPI](implemented/openapi.md) |
| Generator | `default` is the result if there is no 2xx or 3xx response, although it may describe errors | A definition with only `default` usually means the answer | [OpenAPI](implemented/openapi.md#results) |
| Generator | If every error status has the same model, one `"default"` replaces the list, and also covers other statuses | Shorter code; a model for some statuses is almost always the model for all | [OpenAPI](implemented/openapi.md#other-parts) |
| Webhooks | A `v1` entry that does not decode is skipped, and another may still match | As the libraries of Standard Webhooks and Stripe; a valid signature is the proof | [Webhooks](implemented/webhooks.md#the-signatures) |
| Webhooks | A `webhook-id` with a dot is refused, unlike in the reference libraries | The signed text joins id and timestamp with dots | [Webhooks](implemented/webhooks.md#the-signatures) |
| Webhooks | A payload model that the client also sends reads a missing nullable field as `UNSET` | The rule of every model used in both directions; two classes would need a third name | [Webhooks](implemented/webhooks.md#generated-code) |
| Webhooks | GitHub webhooks keep no `match`, and are found by name | Some declare `action` as any text, so picking by body could be wrong | [Webhooks](implemented/webhooks.md#generated-code) |
| Webhooks | Schemas called `Webhooks` or `Callbacks` get other names | `webhooks.py` defines those classes | [Webhooks](implemented/webhooks.md#the-generator) |
| Errors | An exception with a response, such as `HTTPError`, cannot be pickled, only copied | A response holds its client and its connection, and its request can hold credentials, which must not end up in a pickle by accident (0.7.0, Dec 22) | [Errors and settings](implemented/errors-and-settings.md) |
| OpenAPI export | With `none_on`, the schema of the success does not allow `null`, although the client accepts one | The `Optional` is there for the other status, and `null` would be wrong for almost every API (OpenAPI export, Dec 22) | [Export](implemented/openapi-export.md) |
| OpenAPI export | A list without a default is a required parameter, although an empty one sends nothing | The class says that it is required, and a definition has no other place to say so (OpenAPI export, Dec 22) | [Export](implemented/openapi-export.md) |
| OpenAPI export | With `examples` for some success statuses, the definition names only those, not `2XX` as well | They are what the class says that the server answers (OpenAPI export, Dec 22) | [Export](implemented/openapi-export.md) |
| OpenAPI export | A dataclass used directly and inside a pydantic model still has two schemas if pydantic reads it differently, such as with other names | One schema would be wrong for one of the two (OpenAPI export, Dec 22) | [Export](implemented/openapi-export.md) |
| Middleware | An `exchange()` that changes the body object of its copy of the request changes the one that is sent | Bodies can be streams, so they cannot be copied; `exchange()` is for listening (Release review, Dec 22) | [Middleware](implemented/middleware.md) |
| Sending | An auth that removes the idempotency key from the request does not stop the retries that the key allows | The key is what the endpoint asked for, and an auth has no reason to remove it (Release review, Dec 22) | [Sending](implemented/sending.md) |
| Async | A body from an async generator whose own cleanup never ends keeps `close()` waiting | It has to be closed in the task that read it, without a cancel scope around it (Release review, Dec 22) | [Async](implemented/async.md) |
| Bound paths | An endpoint cannot have a parameter with the name of a bound value, not even one marked `Query` | One name for two values would confuse; rename it, with `QueryParam(name=...)` for the name that is sent (Release review, Dec 22) | [Endpoints](implemented/endpoints.md) |

## Not bugs

Findings that were checked and are wrong, or have no effect:

- **0.7.0, Dec 22:**
  - A problem body over 1 MiB that a transport gives already in memory is still parsed. It is
    complete, not cut, so reading it is right; the limit is about what the client reads.

- **Library, Dec 19:**
  - Discarding the rest of a body hides a passed deadline. The result is known by then; the
    deadline only decides whether the connection is reused.
  - A `Response` made with `content=` ignores `max_response_size`. Only tests make one; the client
    sets the limits on the responses that it gets.
  - A `Response` made with `content=` and `close=` does not call `close` when it is read. It does on
    `close()` and at the end of `with`.
- **Pages code, Dec 20:**
  - A link to the next page that differs only in its `#fragment` would count as a new request.
    A `Request` drops the fragment of its URL, so the request is the same.
  - A page that answers with a redirect is an error even with `follow_redirects=False`. A redirect
    is not a page.
  - `UTF-16-LE` in capitals splits lines wrongly. The response always gives the lowercase name.
  - A byte order mark counts towards the line limit, and a lone `\r` at the end makes a line one
    byte longer than the limit. A few bytes against a limit of 10 MiB.
  - `retry` with 19 digits or more is ignored. That would be millions of years.
  - An empty `id:` gives `None`, not `""`. Both mean that no `Last-Event-ID` is sent.
  - A scalar `itemSchema` for events gives `Event[Any]`. In OpenAPI 3.2 it describes the whole event,
    which is an object.
  - A pagination extension with a wrong path or two inputs of one type is not used. The command
    notes it; it does not repair extensions.
- **Fixes, Dec 21:**
  - An error response that offers JSON and XML gets no note about the XML. The client asks for
    JSON, so the server answers with it.
- **XML, Dec 22:**
  - An empty list that is sent is read back as the default of its field, if that is another list. An
    empty list leaves no trace in XML, and a list with such a default is rare.
- **Pages design, Dec 20:** the other 23 points were adopted in the code, or are decisions above.
- **OpenAPI export, Dec 22:**
  - `wirecall export` writes the file in place, so a disk that fills up leaves it cut. Running it again
    writes it whole; a temporary file would lose permissions and links.
  - The export fills the caches of the plans and of the converter, as the first call does.
