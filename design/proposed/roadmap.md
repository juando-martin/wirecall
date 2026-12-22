# Roadmap

## Proposed

| | Feature | Shape it could take |
| --- | --- | --- |
| 1 | GraphQL | Queries and mutations as endpoints, in the separate module `wirecall.graphql`. See [graphql.md](graphql.md) |

## Implemented

Everything in this table is implemented in 0.7.0, except caching, which comes in the next version.

wirecall can [generate clients](../implemented/openapi.md) from an OpenAPI definition. Features
that give those clients more without a body matter most now, and so do those that many clients
need. The table is in the order in which they should come, the most useful first. The links lead to the designs. [Rate limiting](../implemented/rate-limiting.md), [OAuth2 helpers](../implemented/oauth2.md),
[waiters](../implemented/waiters.md) and [webhooks](../implemented/webhooks.md), which came first, are
implemented.

| | Feature | Shape it could take |
| --- | --- | --- |
| 1 | Standard error format | Parse `application/problem+json` (RFC 9457) into fields of `HTTPError`. See [problems-middleware-queries.md](../implemented/problems-middleware-queries.md) |
| 2 | Middleware | Composable client-level hooks; until then, override `Client.send()` or wrap a `Transport`. Same proposal |
| 3 | Query models | A dataclass marked `Query[...]` expands into parameters; mostly there already with `style="flat"`. Same proposal |
| 4 | Example responses | Examples declared on an endpoint, which `MockTransport` returns without setup. See [examples-and-bound-paths.md](../implemented/examples-and-bound-paths.md) |
| 5 | Bound service paths | `api.users(5).orders`, where the service keeps `user_id` for all its endpoints. Same proposal |
| 6 | XML | Typed XML bodies, results and errors in `wirecall.xml`. See [xml.md](../implemented/xml.md). Other formats can use markers and readers |
| 7 | OpenAPI from a client | A definition from the endpoints of a client class. See [openapi-export.md](../implemented/openapi-export.md) |
| 8 | What WebDAV needs | XML, and `PartialError` for answers that hide failures. See [partial-failures.md](../implemented/partial-failures.md). WebDAV itself stays an example |
| 9 | Caching | `cache=Cache(...)` keeps the answers of `GET` requests, by the rules of HTTP or for a fixed time. See [caching.md](../implemented/caching.md) |
