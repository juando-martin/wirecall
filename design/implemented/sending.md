# Sending: transport, redirects, authentication and retries

## Requests, responses and transport

The library defines its own message types. Generators, auth and errors use only these, so changing the backend never breaks author code.

| Type | Contents |
| --- | --- |
| `Request` | `method`, full `url`, `headers`, `content` (`bytes`, a binary stream, an iterator of `bytes` or `None`), `replayable`, `timeout`, `deadline`, `endpoint`; helpers `set_query(name, value)` and `set_json(obj)`, which keep the content headers right |
| `Endpoint` | `name` (`Pets.get`), `service`, `method`, the full `path` template and the decorator’s options; `request.endpoint` is `None` for `client.request()` |
| `Response` | `status_code`, `headers`, `url`, `request`, `content`, `text`, `json()`, `parse(tp)`, `raise_for_status()`, `retry_after(default)`, `wait(default)`, `resolve(link)`, `read()`, `iter_bytes(chunk_size)`, `iter_lines()`, `close()`; a context manager |
| `Headers` | Case-insensitive mapping; `get_all(name)` for repeated headers |

A `Request` is complete before any author code sees it: defaults are merged, the URL is encoded and normalized, and the body is serialized. `request.url` is exactly the URL that will be sent.

A signature can therefore cover the exact bytes. Content that is streamed can only be signed if it is `replayable`, that is, if it can be read once to sign and again to send: `bytes`, a `pathlib.Path`, a seekable file, or a multipart body made only of these. Signing anything else raises `BodyNotReplayable`.

On a streamed `Response`, `content`, `text` and `json()` read the rest of the body first. Its `repr()` and that of its `request` hide secrets.

**Default headers.** The library sets `User-Agent: wirecall/<version>` and an `Accept` header that follows the return type, because some servers otherwise answer with HTML or XML: `application/json, */*;q=0.1` where JSON is expected, `application/x-ndjson, */*;q=0.1` for `Stream[Model]`, `application/xml, text/xml;q=0.9, */*;q=0.1` for `Xml[Model]`, and `*/*` elsewhere. Any header set by the author wins, with one exception: a multipart body sets its own `Content-Type`, because the type holds the boundary, unless a `Header` parameter sets it. Forms and bodies with a declared `content_type` win over the defaults of the client and the service, but not over the decorator.

```python
class Transport(Protocol):
    def send(self, request: Request) -> Response: ...    # the body is left unread
    def close(self) -> None: ...
    # plus __enter__ and __exit__, which calls close()
```

Rules for every transport:

- It sends the URL, headers and content as given, adding only what the protocol needs, such as `Host`, `Content-Length` and the `Accept-Encoding` it can decode.
- It returns as soon as the headers have arrived. The core reads the body, in pieces, so that it can enforce the deadline and the size limit.
- It does not check the status, retry or follow redirects. The library does that, so all backends behave alike.
- It decodes `Content-Encoding`, for streamed bodies too. Reading the raw socket would otherwise yield gzip bytes.
- It hands over streamed data as it arrives, without waiting to fill the requested size, and reports a body that ends early as an error.
- It sends content of unknown length, such as an iterator, with `Transfer-Encoding: chunked` on HTTP/1.1. Content of known length gets a `Content-Length`.
- It turns backend exceptions into the library’s own, including those raised while a stream is being read.

`HttpxTransport` is the first implementation, built on [httpx2](https://pypi.org/project/httpx2/), the fork of httpx maintained by Pydantic. It provides connection pooling, TLS, proxies, optional cookies, decompression and form and multipart encoding, so the library does not reimplement them. One `httpx2.Client` can be shared between threads, and therefore so can a client of this library. It honours proxy environment variables but does not read `.netrc`.

Reading and testing httpx2 2.18.1 showed six places where the transport must not rely on its defaults:

- `iter_bytes(chunk_size=n)` waits until `n` bytes have arrived. The transport iterates without a size and splits larger pieces itself.
- `iter_lines()` splits like `str.splitlines()`, including on U+2028. The library splits lines itself.
- On a redirect to another origin it removes `Authorization` but not custom key headers. The library follows redirects itself.
- Cookies are added when a request is built, not when it is sent. The transport therefore builds a new `httpx2.Request` for every attempt and redirect.
- `httpx2.URL` normalizes paths, so `request.url` is normalized with it before signing.
- It logs the full URL of every request at INFO, including an API key in the query, and httpcore2 logs response headers such as `Set-Cookie` at DEBUG. The transport drops the records of the `httpx2` and `httpcore2.*` loggers while it is sending or reading. The filter covers only its own calls, so an application that also uses httpx2 directly keeps those logs.

A form body is encoded before author code runs, through httpx2’s encoder, so that a signature can cover it. For a multipart body, the boundary and the headers are fixed at that point, but the parts are encoded while they are sent, so files are not read into memory. Each replay, including the one that signs, produces the same bytes: a `pathlib.Path` is opened again, and a seekable file returns to the offset it had when the request was built. httpx2’s own multipart encoder returns to offset 0 instead, so the library passes it a wrapper around the file. httpx2 is imported in one internal package only; switching to httpx or another backend means replacing that package.

Connection settings belong to the transport, because each backend has its own: `HttpxTransport(verify=True, proxy=None, limits=None, http2=False, cookies=False)`. `verify` accepts an `ssl.SSLContext`, which is how to configure a private certificate authority or a client certificate. `HttpxTransport(client=...)` uses an `httpx2.Client` that you configured and that you close.

Cookies are ignored by default. The transport, and so its cookie jar, is shared by every client made with `with_options()`, where a session cookie of one user could be sent for another. With `cookies=True`, give each user a separate transport.

```python
context = ssl.create_default_context(cafile="/etc/ssl/corp-ca.pem")
context.load_cert_chain("client.pem")

with HttpxTransport(verify=context) as transport:
    api = PetStore(url, transport=transport)
```

A client closes only a transport it created itself, so every transport is also a context manager.

Building requests and decoding bodies does no I/O.

### One core for sync and async

`Sender` and the reading of bodies are written as coroutines, so that [async clients](async.md) share every rule on retries, redirects, authentication and deadlines. They wait only in four operations: send, sleep, get the next piece of a body, and release the connection. In an async client they wait for the event loop. In a sync client they block and never suspend, so `run()` in `_core` finishes the coroutine in one step. It needs no event loop, and works in a thread that already runs one. A real wait in the sync path raises a `RuntimeError`.

The core has no async generators. Python closes a dropped one late, or on whichever event loop runs in the thread. It asks for one piece at a time instead, and public iterators such as `iter_bytes()` are ordinary generators around that.

`Client.send()` and the driver of generator endpoints are not part of the core. They stay ordinary sync methods, because authors override the first and write the bodies that the second runs.

### Order of one call

1. Build the `Request` from the arguments and start the deadline.
2. Run a generator up to its `yield`. A stub goes straight to step 3.
3. Call `Client.send()`, which runs the retry loop. Each attempt is one pass through steps 4 and 5.
4. For the first URL and for each redirect, the request waits for its [rate limits](rate-limiting.md), then auth receives a fresh copy of the request and adds credentials or signs it. Retries and redirects therefore never carry an old signature, and generators never see secrets in their `request`. The request takes its place under the limits only once it is signed.
5. The transport sends. An error response is read before auth sees it. The core reads the body, unless the result is a stream.
6. A generator receives the response and may yield again, which returns to step 3.
7. Apply `none_on`, check the status, then read the result by the return annotation. A generator does this through `parse()`.

### Origins and redirects

Credentials belong to the origin (scheme, host and port) of `base_url`. A user name and password in `base_url` become `BasicAuth` and are removed from the URL; in any other URL that the author gives they are an error. Requests to any other origin are sent without auth, and:

- After a redirect to another origin, or when a generator has changed the URL to one, only `Accept`, `Range`, `If-Range`, `User-Agent` and the standard `Accept-*` and `Content-*` headers are kept. A list of safe headers is used because an API key can be in a header with any name, also `Content-Api-Key`. `Range` and `If-Range` are on it because a resumed download that is redirected to a storage server would otherwise return the whole file.
- `client.request()` with an absolute URL leaves out the client’s default headers, but sends those passed to that call.

Up to 10 redirects are followed; one more raises `RedirectError`. 307 and 308 repeat the method and body; 303, and 301 or 302 after a POST, continue with GET and no body (a HEAD stays a HEAD). After any other method, 301 and 302 also repeat the method and body. A body that cannot be replayed raises `BodyNotReplayable` instead. A redirect from HTTPS to HTTP raises `RedirectError`, and so does a redirect that would repeat a body to another origin, unless `resend_body_to` allows it. On the same origin, auth runs again for each redirect, so signatures match the new URL.

**Resending a body to another origin.** Some APIs redirect uploads to a storage server. The allowed destinations are listed on the endpoint or on the client:

```python
@POST("/upload", resend_body_to={"https://uploads.example.com"})
def upload(self, data: Body[bytes]) -> Result: ...
```

- Each entry is an exact origin: scheme, host and port. For hosts that vary, a function that takes the URL and returns a `bool` can be given instead of a set.
- Only the body is allowed through. Auth and other credentials are still left out, the body must be replayable, and a redirect from HTTPS to HTTP is still an error.
- There is no value for “any origin”. The destination comes from the server’s response, so a compromised or misconfigured server could send the data anywhere.
- The `RedirectError` for a blocked redirect names the origin and this option.

A generator can decide case by case instead (see [Generator](bodies.md#generator-full-control-over-request-and-response)).

## Authentication

An `Auth` object has the same shape as a generator body: it receives the request, yields it, and may look at the response and send again.

```python
class Auth(Protocol):
    def flow(self, request: Request) -> Generator[Request, Response, None]: ...
```

| Class | Behaviour |
| --- | --- |
| `BearerAuth(token)` | `Authorization: Bearer ...`; `token` is a string or a callable |
| `ApiKeyAuth(name, value, location="header")` | API key in a header or, with `location="query"`, in the query |
| `BasicAuth(user, password)` | HTTP Basic |
| `RefreshingAuth(get_token)` | Bearer token from `get_token()`, cached; on a 401 it is renewed and the request is sent once more. If `get_token()` returns a `Token` with `expires_in`, it is also renewed before it expires (see [OAuth2 helpers](oauth2.md#renewal-before-expiry)). Fetches are compared by number, not by the text of the token. A lock lets only one thread refresh at a time, and a thread that waited uses the new token instead of refreshing again. A thread waits no longer than the time left before its deadline, then raises `DeadlineExceeded`. |

A request whose body cannot be replayed is not sent again; the 401 is returned as it is. Before `flow()` gets an error response, the client reads its body, up to the usual limit, and releases the connection, because a flow that renews a token may wait for a rate limit or call a login endpoint. It does not when the caller streams the error. `RefreshingAuth` accepts any function that fetches a token; [`ClientCredentials` and `RefreshToken`](oauth2.md) are such functions for OAuth2. If that function calls an endpoint of the same client, the endpoint needs `auth=None`; otherwise the library raises an error instead of deadlocking. A context variable finds this, also when the function uses worker threads. For async functions, see [async clients](async.md#tokens).

## Retries

Retries are off by default. They are enabled on the client or per endpoint:

```python
PetStore(url, retry=Retry(attempts=3))
```

`Retry(attempts=3, backoff=0.5, max_delay=30, statuses={429, 502, 503, 504}, unsafe=False)`:

- `attempts` counts the first try.
- It retries on those statuses, on connection failures, on timeouts, and when the body is cut off before it has been read in full.
- A `PoolTimeout` is never retried. It means that every connection is in use, most likely because streams were left open, and a retry would not free one.
- Only idempotent endpoints are retried: GET, HEAD, OPTIONS, PUT and DELETE by default, and any endpoint or verb declared with `idempotent=True`. `idempotent=False` excludes one. Everything else, such as POST and PATCH, needs `unsafe=True`, because a retry can repeat its effect.
- What was declared holds for requests with the method of the endpoint. If a generator, a middleware or a plain method sends another method, such as a POST from a GET endpoint, the default of that method decides.
- A `ConnectError` is retried for every method if nothing was sent in that attempt, including requests made by auth and earlier redirects. Otherwise the rule for idempotent endpoints applies: after a POST answered with 303, a failure to connect to the next URL must not repeat the POST.
- With `idempotency_key=True` the endpoint counts as idempotent, so a POST is retried without `unsafe=True`. A UUID is generated when the request is built and sent as `Idempotency-Key` on every attempt, and also if a generator yields the same request again. A string gives another header name, and a `HeaderParam` with that name lets the caller supply the key. A new request that a generator yields has no key, and so is not covered. Use it only if the API documents support: a server that ignores the header would repeat the effect.
- The wait is exponential with full jitter. `Retry-After` takes precedence; if it exceeds `max_delay`, the library gives up at once. The same applies to any wait longer than the time left before the deadline.
- A body that cannot be replayed is never retried, and neither is a stream once it has been handed to the caller. Until then, a streaming endpoint is retried on a status such as 503 like any other.
- When attempts run out, the last response or error is handled as usual.
- A retry also waits for its [rate limits](rate-limiting.md#waiting-too-long). If that wait would be too long, there is no retry, and the last response or error is handled as usual.

Retries repeat one request that failed. Waiting for a job that the server has not finished is the other kind of repetition: every call is answered, and [`wait_until()`](waiters.md) asks again until a condition holds.

In generator mode the policy applies to each `yield` separately.
