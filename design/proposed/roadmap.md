# Roadmap

None of this is implemented.

wirecall can [generate clients](../implemented/openapi.md) from an OpenAPI definition. Features
that give those clients more without a body matter most now. The table is in the order in which
they should come. Those with a link have a proposal. [Rate limiting](../implemented/rate-limiting.md) and
[OAuth2 helpers](../implemented/oauth2.md), which came first, are implemented.

| | Feature | Shape it could take |
| --- | --- | --- |
| 1 | Webhooks | What a server sends to you: the generator writes models for the `webhooks` and callbacks of a definition, and a function that checks the signature and reads the body. Signatures differ between APIs, so they need strategies, as pagination does. Speakeasy and Fern have it |
| 2 | Waiters | `wait_until()` calls something until a condition holds, with an interval and a deadline. See [waiters.md](waiters.md) |
| 3 | Async endpoints with logic | An object that sends, in an ordinary `async def` body. See [async-call.md](async-call.md) |
| 4 | Query models | A dataclass marked `Query[...]` expands into parameters |
| 5 | Standard error format | Parse `application/problem+json` (RFC 9457) into fields of `HTTPError` |
| 6 | Bound service paths | `api.users(5).orders`, where the service keeps `user_id` for all its endpoints |
| 7 | Example responses | Examples declared on an endpoint, which `MockTransport` returns without setup |
| 8 | Middleware | Composable client-level hooks; until then, override `Client.send()` or wrap a `Transport` |
| 9 | XML and other formats | Add-on markers and readers for typed XML bodies and results |
| 10 | OpenAPI from a client | Derive a spec, documentation and a mock server that checks requests from the parsed endpoints |
| 11 | WebDAV | A separate package: the WebDAV verbs, XML models and a `207 Multi-Status` result type. It needs the XML of step 9 |
