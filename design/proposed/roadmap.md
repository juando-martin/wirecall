# Roadmap

None of this is implemented.

wirecall can [generate clients](../implemented/openapi.md) from an OpenAPI definition. Features
that give those clients more without a body matter most now, and so do those that many clients
need. The table is in the order in which they should come, the most useful first. Those with a link have a proposal. [Rate limiting](../implemented/rate-limiting.md), [OAuth2 helpers](../implemented/oauth2.md),
[waiters](../implemented/waiters.md) and [webhooks](../implemented/webhooks.md), which came first, are
implemented.

| | Feature | Shape it could take |
| --- | --- | --- |
| 1 | Standard error format | Parse `application/problem+json` (RFC 9457) into fields of `HTTPError`. See [problems-middleware-queries.md](problems-middleware-queries.md) |
| 2 | Middleware | Composable client-level hooks; until then, override `Client.send()` or wrap a `Transport`. Same proposal |
| 3 | Query models | A dataclass marked `Query[...]` expands into parameters; mostly there already with `style="flat"`. Same proposal |
| 4 | Example responses | Examples declared on an endpoint, which `MockTransport` returns without setup. See [examples-and-bound-paths.md](examples-and-bound-paths.md) |
| 5 | Bound service paths | `api.users(5).orders`, where the service keeps `user_id` for all its endpoints. Same proposal |
| 6 | Async endpoints with logic | An object that sends, in an ordinary `async def` body. See [async-call.md](async-call.md); the waiters already cover the most common case, polling |
| 7 | XML and other formats | Add-on markers and readers for typed XML bodies and results |
| 8 | OpenAPI from a client | Derive a spec, documentation and a mock server that checks requests from the parsed endpoints |
| 9 | WebDAV | A separate package: the WebDAV verbs, XML models and a `207 Multi-Status` result type. It needs the XML of step 7 |
