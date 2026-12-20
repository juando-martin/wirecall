# Roadmap

None of this is implemented.

wirecall can [generate clients](../implemented/openapi.md) from an OpenAPI definition. Features
that give those clients more without a body matter most now. The table is in the order in which
they should come. Those with a link have a proposal. [Rate limiting](../implemented/rate-limiting.md),
which came first, is implemented.

| | Feature | Shape it could take |
| --- | --- | --- |
| 1 | OAuth2 helpers | Functions for `RefreshingAuth` that get a token with client credentials or a refresh token, and renewal before the token expires. See [oauth2.md](oauth2.md) |
| 2 | Webhooks | What a server sends to you: the generator writes models for the `webhooks` and callbacks of a definition, and a function that checks the signature and reads the body. Signatures differ between APIs, so they need strategies, as pagination does. Speakeasy and Fern have it |
| 3 | Waiters | `wait_until()` calls something until a condition holds, with an interval and a deadline. See [waiters.md](waiters.md) |
| 4 | Async endpoints with logic | An object that sends, in an ordinary `async def` body. See [async-call.md](async-call.md) |
| 5 | Query models | A dataclass marked `Query[...]` expands into parameters |
| 6 | Standard error format | Parse `application/problem+json` (RFC 9457) into fields of `HTTPError` |
| 7 | Bound service paths | `api.users(5).orders`, where the service keeps `user_id` for all its endpoints |
| 8 | Example responses | Examples declared on an endpoint, which `MockTransport` returns without setup |
| 9 | Middleware | Composable client-level hooks; until then, override `Client.send()` or wrap a `Transport` |
| 10 | XML and other formats | Add-on markers and readers for typed XML bodies and results |
| 11 | OpenAPI from a client | Derive a spec, documentation and a mock server that checks requests from the parsed endpoints |
| 12 | WebDAV | A separate package: the WebDAV verbs, XML models and a `207 Multi-Status` result type. It needs the XML of step 10 |
