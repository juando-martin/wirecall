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

## Open bugs

| Area | Issue | Source |
| --- | --- | --- |
| Converter | Data for a dataclass field with `init=False` is ignored without an error: `{"x": 1, "y": 5}` for a class whose `y` has `init=False` gives `y` its default | Library, Dec 19 |
| Converter | With pydantic models, a nested JSON array is written again as text at each level, so a long string inside many levels costs its length times the depth | Library, Dec 19 |
| Lines | In UTF-16 and UTF-32, `max_line_length` counts the UTF-8 form of a line, not the bytes that arrived, so a line can be up to twice the limit | Library, Dec 19; Pages code, Dec 20 |
| Events | A block with only `id:` and no data yields no event, so a caller that resumes with `Last-Event-ID` cannot learn that id. The splitter keeps it, but the stream does not show it | Pages design, Dec 20 |
| Pages | `OffsetPages(start=…)` with `total`: the end is reached at `start + total`, not at `total`. Right for an API whose offsets begin at 1, wrong for one that begins at 0 and a `start` that skips items. Then some pages are fetched past the end | Pages code, Dec 20 |
| Pages | A link to the next page that differs only in its `#fragment` counts as a new request, although the fragment is not sent. A server that does that repeats a page until something else ends the loop | Pages code, Dec 20 |
| Generator | `prefixItems` is typed as a list of the union of its items, `List[Union[int, str]]`, not as a tuple of their types | Library, Dec 19 |
| Generator | An `enum` whose only value is `null` is typed `Any`, not `None` | Library, Dec 19 |
| Generator | An error response with a body that is not JSON, such as XML, gets no error model and no note | Library, Dec 19 |
| Generator | A relative server address, such as `/v1`, is noted ("server without a complete address") but not resolved against the address of the definition | Library, Dec 19 |
| Generator | A `stream` parameter that allows only `false`, on an endpoint that answers only with events, is still sent as `true` | Pages code, Dec 20 |
| Generator | `stream: {allOf: [{type: boolean}, {const: false}]}` gives a `create_stream` method that sends `true`: the values of `allOf` parts are joined, not intersected | Pages code, Dec 20 |
| Generator | With `events = "data"`, a data object with a property `data: {const: "[DONE]"}` is taken for the end mark, and the type becomes `Event[str]` | Pages code, Dec 20 |
| Waiters | A `Retry-After` that is an HTTP date is turned into seconds with the clock of the moment it is read, not the clock that the waiter took at its start. They differ only if the condition or the call enters or leaves `fake_clock()` | Waiters, Dec 21 |
| OAuth2 | After a 401, the flow fetches the new token and only then waits for the rate limit of the request that it sends again. A token that lives less than that wait could expire before it is used, and the second 401 is final | OAuth2, Dec 21 |
| OAuth2 | A fetch that waits for the lock of `RefreshToken` counts the life of its new token from before that wait, so the token is renewed somewhat earlier than needed. Safe, but one request more | OAuth2, Dec 21 |

All the generator bugs above need unusual definitions; none of the 13 public ones that are tested has them.

## Open risks

| Area | Risk | Source |
| --- | --- | --- |
| OAuth2, async | `RefreshToken` runs in a worker thread of anyio. If every worker thread is busy with token functions whose `save` calls `anyio.from_thread.run()` for something that itself needs a worker thread, neither can go on. The design asks for a `save` that returns soon; a limiter of its own for token functions would remove the risk | OAuth2, Dec 21 |
| Async bodies | Releasing a response is not shielded from cancellation, and it is marked as released first. The httpx transport closes at once, but the async `close` of a transport of one's own can be interrupted and is then not called again | Library, Dec 19 |
| Bodies and lines | A piece of a body is copied whole before the size limit is checked, and the line splitter splits a whole piece at once. httpx gives small pieces, but a large one, as from a transport of one's own or a decompressed piece, can briefly take several times its size | Library, Dec 19; Pages code, Dec 20 |

## Decisions

| Area | Flagged | Kept because | Where |
| --- | --- | --- | --- |
| Sending | A plain `flow()` cannot read an error body that the caller streams | The caller asked to stream it; `async_flow()` can read it, and the error says so | [Sending](implemented/sending.md) |
| Sending | An endpoint with its own `base_url` gets the credentials of the client | Whoever writes `base_url` by hand chooses the server. The generator gives such endpoints `auth=None` unless `trusted_servers` lists them | [`docs/sending.rst`](../docs/sending.rst), [OpenAPI](implemented/openapi.md#other-parts) |
| Sending | `auth=None` on the server of the client leaves out only the credentials, not the headers of the client | A login endpoint still needs headers such as the version of the API. Only endpoints on another server lose both | [`docs/sending.rst`](../docs/sending.rst) |
| Deadlines | A call can overrun its deadline by one blocking step: a connection and the wait for headers, or one read of the body | The deadline is checked between blocking steps, and each timeout is shortened to the time left | [Errors and settings](implemented/errors-and-settings.md#timeout-and-deadline) |
| Sizes | Streams have no total size limit | A long stream is often the point; `max_line_length` bounds each line | [Results](implemented/results.md) |
| Converter | `Union[Literal["a"], str]` counts as a tag, also where the required keys of another model would fit better | Enums that accept new values must still work as tags | [Converter](implemented/converter.md) |
| Rate limiting | A request whose sleep ends after `max_wait` is still sent if there is room | Failing would throw away a request that can be sent now | [Rate limiting](implemented/rate-limiting.md) |
| OAuth2 | A `token_type` that is missing or `null` counts as `bearer` | Many servers leave it out | [OAuth2](implemented/oauth2.md#reading-the-answer) |
| OAuth2 | A token measured by another clock, as before or after `fake_clock()`, has no known expiry, and only a 401 renews it | Fetching again would add requests that a test does not expect | [OAuth2](implemented/oauth2.md) |
| OAuth2 | One `RefreshingAuth` in two event loops, or in a sync and an async client, can fetch a token in each at the same time | As before the helpers; a 401 gets a new token if the server ended the older one | [OAuth2](implemented/oauth2.md) |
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

## Not bugs

Findings that were checked and are wrong, or have no effect:

- **Library, Dec 19:**
  - Discarding the rest of a body hides a passed deadline. The result is known by then; the
    deadline only decides whether the connection is reused.
  - A `Response` made with `content=` ignores `max_response_size`. Only tests make one; the client
    sets the limits on the responses that it gets.
  - A `Response` made with `content=` and `close=` does not call `close` when it is read. It does on
    `close()` and at the end of `with`.
- **Pages code, Dec 20:**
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
- **Pages design, Dec 20:** the other 23 points were adopted in the code, or are decisions above.
