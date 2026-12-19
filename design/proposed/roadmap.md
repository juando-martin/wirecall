# Roadmap

None of this is implemented.

**The final goal is to generate readable client code from an OpenAPI definition**, in sync
and async form. Features that let generated endpoints stay without a body matter most for
it: pagination, typed error bodies and waiters.

| Feature | Shape it could take | Order |
| --- | --- | --- |
| Pagination | An add-on reader: a `Paginated[Model]` return type that iterates over items across pages, driven by a strategy: next link, cursor or page number | 1.x |
| Server-sent events | An add-on reader: `Stream[Event]`, with `Event[Model]` for JSON payloads | 1.x |
| Typed error bodies | `error_model = ApiError` on the client, available as `error.body`, and a type per status on an endpoint: `errors={409: ConflictBody}` | 1.x |
| Standard error format | Parse `application/problem+json` (RFC 9457) into fields of `HTTPError` | 1.x |
| Bound service paths | `api.users(5).orders`, where the service keeps `user_id` for all its endpoints | 1.x |
| Async endpoints with logic | An object that sends, in an ordinary `async def` body. See [async-call.md](async-call.md) | Later |
| Waiters | A reusable polling helper: call until a condition holds, with an interval and a deadline | Later |
| Example responses | Examples declared on an endpoint, which `MockTransport` returns without setup | Later |
| Query models | A dataclass marked `Query[...]` expands into parameters | 1.x |
| XML and other formats | Add-on markers and readers for typed XML bodies and results | Later |
| WebDAV | A separate package: the WebDAV verbs, XML models and a `207 Multi-Status` result type | Later |
| Rate limiting | A client-side limiter shared by all endpoints | Later |
| OAuth2 grants | `Auth` classes for client credentials and authorization code | Later |
| Middleware | Composable client-level hooks; until then, override `Client.send()` or wrap a `Transport` | Later |
| OpenAPI | Generate service classes and models from a spec; see the [first findings](openapi.md). In the other direction, derive a spec, documentation and a mock server that checks requests from the parsed endpoints | Later |
