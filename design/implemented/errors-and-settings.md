# Errors, logging, timeouts and settings

The library raises its own exceptions. Settings resolve from the most specific level to the least.

## Errors

```
WirecallError
├── TransportError          no response arrived, or its body was cut off
│   ├── ConnectError
│   │   └── ConnectTimeout      also a RequestTimeout
│   ├── RequestTimeout
│   │   └── PoolTimeout         no free connection in the pool
│   └── DeadlineExceeded
├── RateLimitExceeded       a request would wait longer than max_wait for a RateLimit; not sent
├── SignatureError          the signature of a webhook is missing, malformed, too old or wrong
├── TokenError              the OAuth2 token endpoint gave no usable token; has .error, .description, .response
├── WaitTimeout             wait_until() reached its deadline; has .last, .calls, .seconds
├── HTTPError               4xx, 5xx or an unfollowed 3xx; has .response
│   ├── ClientError         BadRequest, Unauthorized, Forbidden, NotFound, Conflict,
│   │                       UnprocessableEntity, TooManyRequests
│   └── ServerError
├── DecodeError             body unreadable or not fitting the type; has .response
├── PageError               a loop over pages cannot go on; has .response, if one arrived
├── RedirectError           blocked redirect, or too many; has .response
├── ResponseTooLarge        over max_response_size or max_line_length; has .response
└── BodyNotReplayable       the body would have to be sent or signed again, but cannot be
```

- These do not subclass the backend’s exceptions. The backend’s exception is kept as `__cause__`.
- The text of an `HTTPError`, `str(error)`, holds the method, the redacted URL and the status. It leaves the body out, because exception messages end up in logs and a body can hold tokens or personal data. The client’s `error_body_chars=300` adds the first 300 characters; the default is `0`. The body is always available through `.data`, `.message` and `.response`.
- `HTTPError` also has `.status_code`, `.data` (the decoded JSON body, or `None`) and `.message`, taken from common JSON keys (`message`, `error_description`, `detail`, `error`, `title`) or from a text body.
- An author can map statuses to their own `HTTPError` subclasses on the client: `errors = {404: PetNotFound}`.
- `error.problem` reads a body of the media type `application/problem+json` (RFC 9457) into a `Problem`: `type`, `title`, `status`, `detail`, `instance`, and the other members in `extensions`. Only the media type decides, because plain JSON with a `type` key often means something else. Members of the wrong type are left out, as the RFC says; a body that is not an object, or that was cut at the limit of error bodies, gives `None`. A body that fills the limit exactly counts as cut, because waiting for one more piece to know could hang. `type` is kept as the server wrote it, without resolving a relative reference. The result is kept on the response.
- `errors` also takes problem types as keys, which go before statuses: `errors = {"https://example.com/probs/out-of-credit": OutOfCredit}`. The client then reads the problem before it chooses the class. A key that is `"about:blank"`, empty, or a status outside 300 to 599, and a value that is not an `HTTPError` class, are errors when the class is created. `str(error)` still leaves the problem out, as it leaves out any body.
- `error_models = {404: Missing, "4XX": Problem, "default": Problem}` on an endpoint, a service or the client gives the type of `error.body`. The most specific place decides, and there the most specific key. A body that does not fit gives `None`, because an exception about the exception would hide the real problem; `error.data` still has the JSON.
- For errors identified by the body, override `error_for_response()` on the client or on a service. The service’s version wins, and its default calls the client’s, which applies `errors`:

```python
class PetStore(Client):
    def error_for_response(self, response: Response) -> HTTPError:
        error = super().error_for_response(response)
        if isinstance(error.data, dict) and error.data.get("code") == "QUOTA":
            return QuotaExceeded(response)
        return error
```

- `DecodeError` names the endpoint and the field: `Pets.get: Pet.id: expected int, got str`.
- On an error the body is read, up to 1 MiB, and the connection is released before raising, even for streaming endpoints.

## Logging and redaction

The `wirecall` logger writes one DEBUG line per attempt with endpoint name, method, URL, status and duration, and one INFO line per retry. A wait for a [rate limit](rate-limiting.md) adds a DEBUG line, and a pause after a 429 an INFO line. `wait_until()` adds a DEBUG line for each sleep. It never logs bodies. The loggers of the backend are silenced during a call, because they do not redact (see [Requests, responses and transport](sending.md#requests-responses-and-transport)).

In logs and exception messages these values become `***`: anything set by auth, parameters marked `secret=True`, the `Authorization`, `Cookie` and `Set-Cookie` headers, user info in the URL, and query parameters with well-known secret names such as `api_key`, `token` and `signature`, and the
signature headers of webhooks, such as `Stripe-Signature` and `X-Hub-Signature-256`, and the header of
an `HmacSignature` in the headers that its check gets.

## Timeout and deadline

The default is `(5, 30)`: 5 seconds to connect and 30 between bytes sent or received. `timeout=None` waits forever and has to be written out.

A timeout limits each wait, not the whole call: with retries and a slow server, a call can take minutes. `deadline=20` limits everything from building the request to reading the result, including retries, waits, auth refresh, redirects and every yield of a generator. There is no deadline by default.

- Each attempt’s timeouts are shortened to the time left. When none is left, `DeadlineExceeded` is raised.
- For a streaming result the deadline ends when the stream is returned.
- The core reads bodies in pieces and checks the deadline between them, so a server that sends a byte at a time cannot extend the call. Reading the body starts with the time that the headers left.
- It is checked between blocking operations, so a call can overrun by one of them: a DNS lookup, a single read, or a `time.sleep()` in a generator. `response.wait()` respects the deadline.

## Precedence

| Setting | `with_options` | Decorator | Service class | Client instance | Client class |
| --- | --- | --- | --- | --- | --- |
| `timeout`, `deadline` | yes | yes | yes | yes | yes |
| `headers` | merged | merged | merged | merged | merged |
| `retry` | yes | yes | yes | yes | yes |
| `request_rate_limit` | — | added | added | replaces the class | yes |
| `auth` | yes | yes | — | yes | — |
| `raise_for_status` | — | yes | — | — | — |
| `query`, `json`, `pagination`, `follow_redirects`, `none_on`, `idempotency_key` | — | yes | — | — | — |
| `resend_body_to` | — | yes | — | yes | yes |
| `max_response_size`, `max_line_length`, `error_body_chars` | — | — | — | yes | yes |
| `error_models` | — | yes | yes | — | yes |
| `base_url` | — | yes | — | yes | yes |
| `converter`, `errors` | — | — | — | — | yes |

The leftmost value wins, except for `request_rate_limit`: the limits of the decorator, the service and the client [add up](rate-limiting.md#declaring-a-limit), and `None` on the decorator takes them all away. Headers are merged by name, and a `None` value removes a header set at a less specific level. A `Header[...]` parameter overrides every level. There is one exception: `auth=None` and `retry=None` on a decorator always win, so `with_options()` neither adds credentials to such an endpoint nor turns its retries back on. The `base_url` of an endpoint is for APIs with several servers. It counts only while the client uses the `base_url` of its class, so that a client for a test server never reaches the real one.
