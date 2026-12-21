# Testing

## Tools for authors

The `wirecall.testing` module serves both the library’s own tests and those of clients written with it.

**`MockTransport`** replays canned responses and records requests. It tests a client without a network.

```python
mock = MockTransport()
mock.on("GET", "/v2/pet/1", json={"id": 1, "name": "Rex", "photoUrls": []})

api = PetStore("https://petstore.swagger.io/v2", transport=mock)
assert api.pets.get(1).name == "Rex"
assert mock.requests[0].method == "GET"
```

`on()` also accepts `status`, `headers` and `content`, or, as its third argument, a `MockResponse`, an exception to raise, a function of the request, or a list of these to give in turn. `content` may be a list of pieces, which arrive one by one, to test streams and broken connections. A request that matches nothing fails the test with the list of registered routes. `AsyncMockTransport` does the same for async clients.

**`ScriptServer`** is a small server on `127.0.0.1`, built on raw sockets. The test decides exactly which bytes are sent and when, so it can stall, send half a body or hang up, which ordinary test servers do not do:

```python
got_first = threading.Event()

def stalls(conn):
    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 8\r\n\r\none\n")
    got_first.wait(3)                    # hold line 2 until line 1 has been read
    conn.sendall(b"two\n")

with ScriptServer(stalls) as server, LogApi(server.url) as api:
    with api.tail() as lines:
        assert next(lines) == "one"      # arrives although the body is incomplete
        got_first.set()
        assert next(lines) == "two"
```

**`fake_clock()`** replaces the clock that the library uses for retries, `Retry-After`, rate limits, the expiry of tokens, waiters and deadlines, so those tests do not wait. Rate limits forget what another clock counted. `response.wait()` follows it too, and so do async clients. The fake clock does not affect socket timeouts or a `time.sleep()` in author code.

**`assert_same_api()`** checks that the two forms of a client declare the same; see [Async clients](async.md#comparing-the-two-forms).

## How the library is tested

| Layer | Covers | Runs |
| --- | --- | --- |
| `MockTransport` | Parameters, converters, errors, auth, retries, redirect rules, generators | Always; most of the tests |
| `ScriptServer` | `HttpxTransport` on a real connection: prompt streaming, chunked uploads, decompression, timeouts, broken connections, TLS, no secrets in backend logs | Always |
| A real API | The complete Petstore client, against a local container | Nightly and before a release, with `tools/check.py --petstore`; skipped without Podman or Docker |
| mypy and pyright | Sample clients that must pass in strict mode, and wrong ones that must fail | Always |

- **Published examples.** Webhook signatures are tested with the examples that GitHub and Standard
  Webhooks publish, besides those made in the tests, so that a test cannot agree with a wrong
  implementation of itself.
- **No internet.** The normal test run uses only the local machine. The public Petstore is shared and changes without notice, so it is not used.
- **Events, not sleeps.** Tests synchronize client and server with events, as above, so they are fast and do not fail at random.
- **Free ports.** Servers listen on port 0 and let the system choose, so tests can run in parallel.
- **Two servers are two origins**, because the port is part of the origin. This tests the rules on credentials and `resend_body_to` with real redirects.
- **TLS** tests use a temporary certificate authority, such as the one from the `trustme` package, and include client certificates.
- **One suite for every transport.** The rules in [Requests, responses and transport](sending.md#requests-responses-and-transport) are written as a reusable suite, which every transport must pass. `MockTransport` runs the parts that apply to it, so that it cannot drift from real behaviour. How async clients are tested is in [Async clients](async.md#testing).
