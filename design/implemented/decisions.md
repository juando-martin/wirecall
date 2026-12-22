# Decisions and milestones

## Decisions

| Question | Decision | Reason |
| --- | --- | --- |
| Package name | `wirecall` | Typed HTTP calls in general, not only REST or stubs. Unregistered on PyPI on Dec 19, 2026. |
| Class names | No prefix, except `WirecallError` | The module name already qualifies them |
| Headers sent to another origin | A short list of safe ones | A key can be in a header with any name |
| Redirects that resend a body to another origin | Error, unless listed in `resend_body_to` | The server chooses the destination, so the author must approve it |
| Tests that need a server | A scripted local server; no internet | Repeatable, and able to misbehave on purpose |
| Cookies | Off by default | The jar is shared by all copies of a client |
| Minimum Python | 3.11 | Required by httpx2 |
| First backend | `httpx2`, hidden behind `Transport` | Actively released, thread-safe, sync and async; hidden because the httpx project has split and may change again |
| When checks run | At service class creation, then at client class creation | Whole classes are checked, with type variables and hooks known |
| New parameter kinds and return types | `ParamMarker` and `Reader` | The core stays small |
| List query style | Repeated keys, with `QueryParam(style="csv")` | Both are common; the choice belongs to the parameter |
| What goes into the body | Decided by type, not by HTTP method | One rule for every verb |
| POST with only simple parameters | Query string | Predictable; `Form[...]` is explicit |
| Markers | `Form[str]`, with `FormParam(...)` for options | Short in the common case |
| Body modes | Stub and generator; no hooks | Plain methods and generators cover them, and stray bodies become errors |
| Extra query parameters through `**kwargs` | No | They would hide misspelt arguments |
| Classes that are not dataclasses | Converted through their annotated attributes, if `__init__` matches | Existing classes work without hooks, and nothing is guessed |
| `Decimal` in JSON | String; `decimal_as_number=True` | Exact by default |
| Type coercion | Off; `coerce=True` | Keeps unions predictable |
| Per-call overrides | `with_options()`, no `_timeout` | Keeps signatures clean |
| HEAD default | `Headers` | `None` would discard the only useful content |
| `Lines` type | Concrete subclass of `Stream[str]` | Works at run time and for type checkers |
| NDJSON media type | Not checked | Servers mislabel it |
| Other HTTP methods | `HTTP()` and `verb()` in version 1; WebDAV as a separate package | Cheap in the core, while XML and multi-status handling are not |
| XML | A module of its own, `wirecall.xml`, with markers on the usual models | Rare in new APIs, so nobody else pays for it |
| Document types in XML | Refused | Attacks with entities need them, APIs do not |
| Repeated CRUD endpoints | Generic services | Declared once per API |
| 404 for a missing object | `HTTPError`, or `None` with `none_on=404` | The common case needs no generator, but nothing is hidden by default |
| Retrying a POST | `idempotency_key=True`; `unsafe=True` as a last resort | A key lets the server discard duplicates |
| Limit on a whole call | `deadline`, off by default | Timeouts alone do not bound retries |
| Retries | Off by default | Opting in is one argument; hidden retries surprise |
| OAuth2 | Token functions for `RefreshingAuth`, not a new `Auth` class; no browser sign-in | Keeping and sharing tokens stays in one place; signing people in belongs to the web framework |
| A replaced refresh token | Kept, then passed to `save`, then the access token is used; a failing `save` raises | Otherwise a lost token locks the user out without a word |
| Token URLs | https unless `allow_http=True`; no redirects | The client secret would be sent in clear, or elsewhere |
| Waiting for a job | Helper functions `wait_until()` and `async_wait_until()`, not options of an endpoint | They work with every endpoint, also generated ones, and the core does not change |
| The deadline of a waiter | Required, `None` written out; it does not interrupt a call | No number fits all; a call has its own timeout |
| Rate limits of several levels | They add up | A quota for one endpoint does not free it from the quota for all |
| What a rate limit learns from the server | Only a 429 with `Retry-After`, which pauses every call under the same limits | Quota headers differ too much between APIs |
| Who shares the count of a rate limit | Each client with its copies; `shared=True` for all | A limit on a class lives as long as the program, and would join different users and tests |
| A request that would wait too long for a rate limit | `RateLimitExceeded` after `max_wait`, 60 s by default | A daily quota would otherwise hang a call for hours without a word |
| Webhooks | Check the signature and read the body; no server, no framework adapters | Receiving is the job of the web framework; the signature and the model are where receivers go wrong |
| The signature of a webhook | A required argument; `None` written out | A forgotten check would accept anything in silence |
| Picking a webhook from its body | Only by constants that the schema requires and no other webhook could also match; otherwise by name | A wrong guess would hand one event to the code of another |
| Name of the option for rate limits | `request_rate_limit` | `rate_limit` is a service of GitHub, and `limit` sounds like the size of a page |
| Retrying a failed connection | Any method, if nothing was sent in that attempt | A redirect can fail after a POST has taken effect |
| `retry=None` on an endpoint | Wins over `with_options()` | The author knows that the endpoint must not be repeated |
| Body in error messages | Left out; `error_body_chars` adds it | Messages end up in logs |
| `None` in a model field or an embedded body parameter | Omitted only if it is the default | Otherwise leaving it out changes the meaning |
| `.` and `..` in path values | Always an error, even when encoded | Some servers decode before they normalize |
| Size limits | `max_line_length` of 10 MiB; no default `max_response_size` | A cap on whole bodies would break legitimate large downloads |
| One unmarked and one marked body | Import-time error | Adding a parameter must not silently change the body’s shape |
| 3xx in a generator | `parse()` rejects it | An unhandled redirect is not a result |
| Documentation | Sphinx, from Google-style docstrings; strict and offline builds | One source for code and reference; broken links are caught |
| Types in the documentation | In the signature, linked, not repeated in the text | The type hints are the single source of truth |
| Type of `Service.client` | `Any`, narrowed by the author | The only tested form that lets authors narrow it with an annotation under strict pyright |
| Yields per generator | Unlimited | Polling, fallback and resending need it |
| Async API | `AsyncClient` next to `Client`, with the same method names; no module `wirecall.aio` | Names that say what they are, and only `await` differs |
| Sync endpoints when async arrived | Unchanged, generators included | Existing clients keep working |
| Sharing code between sync and async | One `async` core, which sync clients run without an event loop | Each rule exists once. Generated sync code (`unasync`) needs a build step, and a core of generators loses the types |
| Logic in async endpoints | A plain method with `build_request()` and `send()`; no injected object | It already shares the deadline; see [Async clients](async.md#logic-around-a-request) |
| Async streams | A plain `def`, opened with `async with` | `async def` would need `async with await`, and the garbage collector cannot clean up async objects reliably |
| `HTTPError.response` | Annotated as `BaseResponse` | Type checkers would otherwise accept `error.response.wait()` without `await` |
| Wait for a free connection in async clients | `pool_timeout` of 60 s | Many calls at once are normal there |
| Token fetch of an interrupted async call | Goes on, and its token is kept | A login service may accept a refresh token only once |
| Event loops | asyncio supported, trio only tested | Both run through anyio, but few users need trio |
| OpenAPI generator | Inside wirecall, as a command, without new dependencies | One version to install, and the generator can rely on what the library does |
| Models in generated code | Dataclasses only | They need no extra, and work in every client |
| New enum values | Accepted when received, rejected by type checkers when sent | Servers add values |
| A missing required field | An error, unless the configuration allows it | Types that say `Optional` everywhere are no help |
| Other servers of single endpoints | No credentials without `trusted_servers` | The definition may come from anyone |
| Licence | Apache-2.0 for everything, and no rights claimed over generated code | Generated clients import wirecall, so its licence reaches their users |
| Result of a paginated endpoint | An object to loop over, with `pages()` | It serves both the simple case and the cursor that is kept for later |
| Pages in the generator | Only from settings or extensions, with suggestions | A wrong guess would lose items in silence |
| Next page on another server | An error, and nothing is sent | It is a mistake or an attack, and a test client must not reach the real server |
| Reconnecting to events | Never by itself | It could pay for an answer twice, or miss events |
| JSON or events from one operation | Two methods | A method has one result type |
| Ambiguous unions in generated clients | The model that knows most of the keys | Nobody can change those definitions |

## Milestones

Version 1 was planned in steps, with the riskiest assumptions first. All of them are done:

1. **Typing and pipeline prototype.** Own message types, `HttpxTransport`, the plan with its markers and readers, `MockTransport`, `ScriptServer`, the first transport tests, one stub, one generator with two yields, one generic service and one `Stream`. mypy and pyright in strict mode run in CI, and so do the docstring checks and the strict documentation build, so that docstrings are written with the code. Three real cases (polling, a fallback and an edited request) are written both as generators and as plain methods. If `parse()` fails type checking, or the generators are no clearer, generator mode is redesigned before anything else is built.
2. **Release 0.1: mapping.** Parameters, forms, custom verbs, service path parameters, return types, the built-in converter with its hooks, import-time checks, errors, redaction, same-origin rules, bearer, API key and basic auth, and `client.request()`.
3. **Release 0.2: production features.** Retries with idempotency keys, `RefreshingAuth`, deadlines and size limits, file uploads, connection settings and logging.
4. **Release 1.0.** Pydantic and cattrs adapters, the complete guides, and the complete Petstore client as an example and integration test.

CI runs every layer except the real API on each supported Python version.

## Differences found while implementing

All four milestones are implemented. Version 0.1.0 contains them, and 0.1.1 is the first one on PyPI. GitHub Actions runs the checks on every push and the Petstore tests every night. A version tag runs them all, publishes to PyPI and then creates the GitHub release page from `CHANGES.md`. Read the Docs publishes the documentation of `main`. `tools/check.py` runs the same checks locally.

- **Generator mode is kept.** The comparison and its reasons are in [generators.md](generators.md). Only sync clients have generators; see [async clients](async.md#the-two-forms).
- **Plans** are kept per client class, under the declaration, the service class and the full path prefix, because one service can be attached in two places.
- **A generator endpoint without a `request` parameter** is rejected at import time, because it could not yield anything.
- **The Petstore example** follows version 3 of the API, the one in the container. It differs from the version 2 API in [Target usage](endpoints.md#target-usage): renaming sends a query instead of a form, and an image is uploaded as a raw body. The server also answers `createWithList` with a list, although its specification promises one user.
- **Still provisional:** `ParamMarker` and `Reader`, until an add-on outside the library uses them.
