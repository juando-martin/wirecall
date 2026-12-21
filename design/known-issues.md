# Known issues

Dec 21, 2026

Reviews by people and by models flag more than gets fixed. This page keeps what was flagged and **not**
fixed, so that nothing lives only in a conversation:

- **Open bugs:** real, but small enough to wait.
- **Open risks:** could happen in a rare setup; nothing has shown it yet.
- **Decisions:** flagged as a problem, but the behaviour is intended. The reason is in the design
  chapter linked from each row.

**Rule:** a finding that is declined, set aside or left for later goes here when it is declined, with
the review it came from and the reason. A fix removes its row, in the same commit.

Each row was checked against the code of Dec 21, 2026.

## Open bugs

| Area | Issue | Source |
| --- | --- | --- |
| Converter | Data for a dataclass field with `init=False` is ignored without an error: `{"x": 1, "y": 5}` for a class whose `y` has `init=False` gives `y` its default | Code review, Dec 19 |
| Generator | `prefixItems` is typed as a list of the union of its items, `List[Union[int, str]]`, not as a tuple of their types | Code review, Dec 19 |
| Generator | An `enum` whose only value is `null` is typed `Any`, not `None` | Code review, Dec 19 |
| Generator | An error response with a body that is not JSON, such as XML, gets no error model and no note | Code review, Dec 19 |
| Generator | A relative server address, such as `/v1`, is noted ("server without a complete address") but not resolved against the address of the definition | Code review, Dec 19 |
| Waiters | A `Retry-After` that is an HTTP date is turned into seconds with the clock of the moment it is read, not the clock that the waiter took at its start. They differ only if the condition or the call enters or leaves `fake_clock()` | Terra, code review of waiters, Dec 21 |
| OAuth2 | After a 401, the flow fetches the new token and only then waits for the rate limit of the request that it sends again. A token that lives less than that wait could expire before it is used, and the second 401 is final | Terra, design review of OAuth2, Dec 21 |
| OAuth2 | A fetch that waits for the lock of `RefreshToken` counts the life of its new token from before that wait, so the token is renewed somewhat earlier than needed. Safe, but one request more | Terra, design review of OAuth2, Dec 21 |

## Open risks

| Area | Risk | Source |
| --- | --- | --- |
| OAuth2, async | `RefreshToken` runs in a worker thread of anyio. If every worker thread is busy with token functions whose `save` calls `anyio.from_thread.run()` for something that itself needs a worker thread, neither can go on. The design asks for a `save` that returns soon; a limiter of its own for token functions would remove the risk | Terra, design review of OAuth2, Dec 21 |

## Decisions

| Area | Flagged | Kept because | Where |
| --- | --- | --- | --- |
| Sending | A plain `flow()` cannot read an error body that the caller streams | The caller asked to stream it; `async_flow()` can read it, and the error says so | [Sending](implemented/sending.md) |
| Rate limiting | A request whose sleep ends after `max_wait` is still sent if there is room | Failing would throw away a request that can be sent now | [Rate limiting](implemented/rate-limiting.md) |
| OAuth2 | A `token_type` that is missing or `null` counts as `bearer` | Many servers leave it out | [OAuth2](implemented/oauth2.md#reading-the-answer) |
| OAuth2 | A token measured by another clock, as before or after `fake_clock()`, has no known expiry, and only a 401 renews it | Fetching again would add requests that a test does not expect | [OAuth2](implemented/oauth2.md) |
| OAuth2 | Async clients in two event loops can each fetch a token at the same time | As before the helpers; a 401 gets a new token if the server ended the older one | [OAuth2](implemented/oauth2.md) |
| OAuth2 | A sync call can overrun its deadline by the fetch of a token | As every token function; `save` should return soon | [OAuth2](implemented/oauth2.md) |
| Webhooks | A `v1` entry that does not decode is skipped, and another may still match | As the libraries of Standard Webhooks and Stripe; a valid signature is the proof | [Webhooks](implemented/webhooks.md#the-signatures) |
| Webhooks | A `webhook-id` with a dot is refused, unlike in the reference libraries | The signed text joins id and timestamp with dots | [Webhooks](implemented/webhooks.md#the-signatures) |
| Webhooks | A payload model that the client also sends reads a missing nullable field as `UNSET` | The rule of every model used in both directions; two classes would need a third name | [Webhooks](implemented/webhooks.md#generated-code) |
| Webhooks | GitHub webhooks keep no `match`, and are found by name | Some declare `action` as any text, so picking by body could be wrong | [Webhooks](implemented/webhooks.md#generated-code) |
| Webhooks | Schemas called `Webhooks` or `Callbacks` get other names | `webhooks.py` defines those classes | [Webhooks](implemented/webhooks.md#the-generator) |

## Not itemized yet

These reviews set aside findings that are not listed one by one. Their full answers are kept in
`scratch/review-answers/`, which git ignores:

- Code review of Dec 19: 15 findings judged "not a bug, or no real effect", most of them documented
  choices.
- Pagination and server-sent events, Dec 20: about 17 of 21 findings of Terra and 9 of 11 of GPT-5.3
  Codex, judged documented choices, malformed input, or older code.
