# OAuth2 helpers

Dec 20, 2026 · proposal

`RefreshingAuth` already fetches a token, keeps it, shares it between threads and tasks, and fetches
another after a 401. For OAuth2 (RFC 6749) it lacks the request that gets the token, renewal before
the token expires, and a way to save a refresh token that the server replaces:

```python
api = Api(url, auth=RefreshingAuth(
    ClientCredentials("https://auth.example.com/oauth2/token", "id", "secret", scope="read")
))
```

```python
api = Api(url, auth=RefreshingAuth(
    RefreshToken("https://auth.example.com/oauth2/token", "id", "secret",
                 refresh_token=settings.load(), save=settings.store)
))
```

Both work in sync and async clients without a second form.

**The sign-in in a browser stays out**, and so do the password and device grants. An application that
signs people in does that with its web framework, and gives the refresh token to wirecall.

## What real APIs do

Six of ten public definitions declare OAuth2. Discord and Plaid offer client credentials. Asana, Box,
Discord, Spotify and the train example offer the authorization code, which ends in a refresh token.

## Three parts

| Part | Role |
| --- | --- |
| `Token` | What a token function can return in place of a string |
| `RefreshingAuth` | Renews before the token expires, if it knows when |
| `ClientCredentials`, `RefreshToken` | Token functions: objects that are called without arguments, send one request and return a `Token` |

There is no new `Auth` class. Keeping and sharing tokens stays in one place.

### Token

```python
@dataclass(frozen=True)
class Token:
    access_token: str
    expires_in: Optional[float] = None       # seconds from now
    refresh_token: Optional[str] = None
```

Its `repr()` hides both tokens. Functions written by hand can return it too, and so can an endpoint:
`def log_in(self, ...) -> Token` reads the usual JSON, unless the converter renames fields. Functions that return a string keep working. `BearerAuth`
calls its function for each request and keeps nothing, so it accepts only strings.

### Renewal before expiry

- A token is renewed when 90 % of its life is over, but at most 60 s before its end. An hour gives
  60 s of margin, and a token for 5 minutes 30 s.
- Life is counted from **before** the token was asked for, on the monotonic clock, so a slow answer does
  not make it look younger. This clock can stand still while a computer sleeps. Then the server answers 401,
  and that renews the token as before.
- A token that has just been fetched is always used once, however old it looks. So nothing loops.
- Without `expires_in`, or with one that is not more than zero, only a 401 renews the token.
- **Only one fetch**, as now. Renewal reuses the lock and the shared fetch. One thing changes
  inside: each fetch gets a number, and that is compared, not the text of the token. Some servers and
  functions return the same token again while it is valid, and the calls that waited would then each
  fetch again.
- Async clients in two event loops can still fetch once in each, as now. The older token may then be the one that
  is kept. If the server has ended it, the 401 gets a new one.
- The token is checked for each attempt, after a wait for a [rate limit](../implemented/rate-limiting.md).

## The request

| Argument | Meaning |
| --- | --- |
| `token_url` | The complete URL of the token endpoint. It has to be `https`, and a user name in it is an error |
| `allow_http` | `True` also accepts an `http` URL, for a test or internal server. The secret is then sent in clear. `False` by default, also for `localhost` |
| `client_id`, `client_secret` | The application. `RefreshToken` also works without a secret, for public clients |
| `scope` | Scopes, separated by spaces. Left out if not given |
| `client_auth` | `"basic"`, the default, or `"body"`: where the id and the secret go |
| `params` | More form fields, such as `{"audience": "..."}`. Names that the helper sets itself are an error |
| `timeout` | As for a client; `(5, 30)` by default. The whole request also has a deadline of 60 s |
| `transport` | A `Transport` for a proxy, a private certificate authority or a test. You close it |

`RefreshToken` also has `refresh_token` and `save`, both by keyword.

- It is a `POST` with a form body and `Accept: application/json`, because GitHub otherwise answers with
  a form.
- **Basic** encodes the id and the secret as form values first, as the RFC says. This matters
  only for special characters. `client_auth="body"` is for servers that do not accept Basic, or that
  forget to decode it. Without a secret, the id always goes into the body.
- **Redirects are not followed**, because they would carry the secret elsewhere. A 3xx is an error.
- **It has its own small client**, so nothing of the API's client applies: its headers, converter,
  limits or auth. Its requests hide secrets in logs like all others.
- Without `transport`, each fetch opens a connection and closes it. Tokens are rare, and
  nothing is left for anybody to close.
- The object is an ordinary function that blocks. An async client runs it in a worker thread, as
  it does with every such function, so no async form is needed. `transport` is therefore always
  a sync one.

### Reading the answer

- `access_token` has to be a string that is not empty. `expires_in` can be a number or a number in a
  string, as some servers send it. Anything else there, also `NaN`,
  counts as unknown.
- A `refresh_token` that is `null` or empty counts as missing. If it is anything else than a string, that is a
  `TokenError`, and the old one stays.
- `token_type` has to be `bearer`, in any case of letters, or be missing. The RFC forbids using a type that
  one does not know.
- An answer with `error` and no `access_token` is an error even with status 200, as GitHub sends it.

### Errors

`TokenError` is a `WirecallError` with `.error` (a code such as `invalid_grant`, or `None`),
`.description` and `.response`. It is not an `HTTPError`: `except BadRequest` around a call is about the
API, not about the login.

- Its text has the URL without its query, the status, and the code if it is one of those in the RFC. Other
  codes are only in `.error`, and the description only in `.description`, like the [other exceptions](../implemented/errors-and-settings.md#errors).
- `error.error == "invalid_grant"` tells an application that the user has to sign in again.
- Failures without an answer stay `TransportError`. So the `retry` policy of the call covers them
  already, because the fetch is part of an attempt. The helpers have no retries of their own.
  A `TokenError` is not retried, also not for a 503.
- After a lost answer, the old refresh token is sent again at the next try. The server may have
  replaced it already and refuse, or even end the session. Not retrying would not help: the next call
  has no other token to send either.

## Replaced refresh tokens

Some servers give a new refresh token with each answer, and the old one stops working. `RefreshToken`
keeps the new one in memory and calls `save(new)` with the string. It calls it only if the token has
changed. An answer without a refresh token means that the old one stays.

- **First keep, then save, then use.** The new token is in memory before `save` runs, and the access
  token is handed over after it.
- **If `save` raises, the call raises the same error.** Otherwise nobody would notice until the program
  starts again and the user is locked out. The next fetch calls `save` again *before* it asks for
  anything. So a broken database does not use up one refresh token after another.
  `save` can therefore get the same token twice. If it raises a `TransportError`, because it uses wirecall
  itself, the `retry` policy of the call counts for it too.
- **One renewal at a time.** The object has a lock of its own, because `RefreshingAuth` can fetch once
  in each event loop. The second renewal then uses the token from the first.
- `save` is an ordinary function. An `async` one is an error when the object is made. In an async
  client it can run one on the loop: `save=lambda token: anyio.from_thread.run(store, token)`. This was
  tried with asyncio.
- **One process.** Two processes with the same refresh token make each other's invalid, and some
  servers then end the whole session. The guide says so. A shared store with a lock could come
  later.
- **One object for each user, and it has to live on.** The access token is not saved, so a new object
  begins with a renewal. A web application that made one for each request would renew each time, and two
  requests of one user could use up each other's token. It should keep the `RefreshingAuth` of each
  user, and pass it to `with_options(auth=...)` of one client.
- If the program ends between the answer and `save`, the new token is lost. Nothing on this side can
  prevent that.

## In the generator

The docstring of a generated client shows how to log in, today always with `BearerAuth("token")`
for OAuth2. If the definition has a complete `https` URL for the token, it can show the helper
that fits: `ClientCredentials` for `clientCredentials`, and `RefreshToken` for `authorizationCode`, with
`refreshUrl` if there is one. `BearerAuth` stays as another way. This is only text for the reader. The
code never sends a secret to a URL from a definition by itself.

## Tests

- An `http` URL is an error when the object is made, unless `allow_http=True`.
- The exact request, for both helpers, both kinds of `client_auth`, special characters, no secret,
  `scope` and `params`.
- Answers: without `expires_in`, with it as text, zero and nonsense; other token types; errors with 400, 200,
  3xx, HTML and an empty body. No secret in any message, `repr()` or log.
- With `fake_clock()`: renewal at the right moment, one fetch for many threads and tasks, and a server that
  returns the same token twice.
- `save`: called only for a new token, before the access token is used; a failure is raised, and then
  saved before the next request.
- Two event loops with one `RefreshToken` send the replaced token the second time.
- All existing tests of `RefreshingAuth` stay unchanged.

## Left for later

A store for several processes, client authentication with signed tokens or certificates, the discovery of
URLs (RFC 8414), and the other grants.
