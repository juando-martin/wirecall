# Wirecall: typed, declarative HTTP clients for Python — design

Dec 21, 2026 · @Juando · revision 22

This page gives the goals and says where everything is. What exists and what is only an
idea are kept apart.

## Summary and goals

The library turns annotated method stubs into HTTP calls. The method signature, its type hints and its decorator carry everything needed to build the request and read the response. A library author writes models and stubs; the library supplies the plumbing. The package is called `wirecall`.

Goals:

- **Signature as the single source of truth.** Path, query, header and body come from parameter names and annotations. The result type comes from the return annotation.
- **Zero code for the common case.** A method whose body is `...`, `pass` or only a docstring is generated in full.
- **Escape hatches without leaving the model.** A generator method can change the request, see the raw response, and send again. Plain methods can wrap endpoints freely.
- **Real Python methods.** IDEs and type checkers see the author’s signatures, so the generated client stays discoverable and checkable.
- **Explicit resource handling.** Streaming results close their connection when exhausted or closed.
- **Independent of the HTTP backend.** No `httpx2` type appears in the public API.
- **Safe defaults.** Calls time out, secrets stay out of logs, and by default a request is retried only if it is idempotent or was never sent.

Clients can be synchronous or asynchronous. `wirecall generate` writes readable clients from an OpenAPI definition, which was the final goal. See the [roadmap](design/proposed/roadmap.md) for what may come.

## Implemented

This is how version 0.7.0 works, and why.

| Document | What it covers |
| --- | --- |
| [Background](design/implemented/background.md) | Similar libraries, strengths and risks |
| [Clients, services and endpoints](design/implemented/endpoints.md) | **Start here.** The reference example, the main classes, options, names, checks at import time and extension points |
| [Parameters and request bodies](design/implemented/parameters.md) | Where each argument goes: path, query, headers, JSON, forms and files |
| [Results and streams](design/implemented/results.md) | What each return type means |
| [Pagination](design/implemented/pagination.md) | Lists in pages: how the pages are linked, the loops over them and their limits |
| [Server-sent events](design/implemented/server-sent-events.md) | Events as items of a stream, and fixed keys in a JSON body |
| [Converter and models](design/implemented/converter.md) | Dataclasses, pydantic, hooks, unions, and absent or null fields |
| [Method bodies](design/implemented/bodies.md) | Stubs, generators and plain methods |
| [Generators or plain methods?](design/implemented/generators.md) | The comparison that kept generators |
| [Sending](design/implemented/sending.md) | Transport, redirects, authentication and retries |
| [Middleware](design/implemented/middleware.md) | `call()` around every call and `exchange()` for each message, for sync and async clients |
| [OAuth2 helpers](design/implemented/oauth2.md) | Tokens with client credentials or a refresh token, renewal before expiry, and saving a replaced refresh token |
| [Webhooks](design/implemented/webhooks.md) | `read_webhook()`: checking the signature of a webhook and reading its body; generated `webhooks.py` |
| [XML bodies](design/implemented/xml.md) | `wirecall.xml`: markers, namespaces, absent and empty elements, safety |
| [OpenAPI from a client](design/implemented/openapi-export.md) | Writing a definition from the endpoints of a client |
| [Answers that hide failures](design/implemented/partial-failures.md) | `PartialError`, for 207 and bulk endpoints |
| [Waiters](design/implemented/waiters.md) | `wait_until()`: calling until a condition holds, with an interval, a deadline and `Retry-After` |
| [Rate limiting](design/implemented/rate-limiting.md) | Waiting before sending in place of a 429: who counts what, pauses, and waits that are too long |
| [Caching](design/implemented/caching.md) | Keeping the answers of `GET` requests: for how long, whose they are, and what a change forgets |
| [Async clients](design/implemented/async.md) | How the async form differs from the sync one, streams, tokens and cancellation |
| [Errors, logging, timeouts and settings](design/implemented/errors-and-settings.md) | Exceptions, hidden secrets, deadlines, and which setting wins |
| [Generating clients from OpenAPI](design/implemented/openapi.md) | The command, what it writes and why, and its results with 13 public definitions |
| [Typing and IDE support](design/implemented/typing.md) | How type checkers see endpoints |
| [Testing](design/implemented/testing.md) | Tools for authors, and how the library is tested |
| [Documentation](design/implemented/documentation.md) | Docstrings and the generated pages |
| [Problem details, middleware and query models](design/implemented/problems-middleware-queries.md) | The design of the three as it was reviewed, with what was rejected |
| [Example responses and bound service paths](design/implemented/examples-and-bound-paths.md) | The same for these two |
| [Decisions and milestones](design/implemented/decisions.md) | Each decision with its reason, and the steps of version 1 |

## Proposed

| Document | Status |
| --- | --- |
| [Roadmap](design/proposed/roadmap.md) | Everything that may come, in order |

When a proposal is implemented, its text moves to the documents above, and the proposal is
deleted.

## Known issues

[Known issues](design/known-issues.md) lists what reviews flagged and was not fixed: small open bugs,
rare risks, and behaviour kept on purpose, each with its source. A declined finding goes there when it
is declined.
