# Roadmap

None of this is implemented.

wirecall can [generate clients](../implemented/openapi.md) from an OpenAPI definition. Features
that give those clients more without a body matter most now.

| Feature | Shape it could take | Order |
| --- | --- | --- |
| Rate limiting | `limit=RateLimit(10, per=1.0)` on a client, a service or an endpoint: wait before sending, in place of being refused with 429. The wait counts for the deadline, and tasks and threads share the limit. Open question: whether to read headers such as `X-RateLimit-Remaining`. meatie has it | 1.x |
| Webhooks | What a server sends to you: the generator writes models for the `webhooks` and callbacks of a definition, and a function that checks the signature and reads the body. Signatures differ between APIs, so they need strategies, as pagination does. Speakeasy and Fern have it | 1.x |
| Standard error format | Parse `application/problem+json` (RFC 9457) into fields of `HTTPError` | 1.x |
| Bound service paths | `api.users(5).orders`, where the service keeps `user_id` for all its endpoints | 1.x |
| Async endpoints with logic | An object that sends, in an ordinary `async def` body. See [async-call.md](async-call.md) | Later |
| Waiters | A reusable polling helper: call until a condition holds, with an interval and a deadline | Later |
| Example responses | Examples declared on an endpoint, which `MockTransport` returns without setup | Later |
| Query models | A dataclass marked `Query[...]` expands into parameters | 1.x |
| XML and other formats | Add-on markers and readers for typed XML bodies and results | Later |
| WebDAV | A separate package: the WebDAV verbs, XML models and a `207 Multi-Status` result type | Later |
| OAuth2 grants | `Auth` classes for client credentials and authorization code | Later |
| Middleware | Composable client-level hooks; until then, override `Client.send()` or wrap a `Transport` | Later |
| OpenAPI from a client | Derive a spec, documentation and a mock server that checks requests from the parsed endpoints | Later |
