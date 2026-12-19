# Wirecall: typed, declarative HTTP clients for Python — design

Dec 19, 2026 · @Juando · revision 12

## Summary and goals

The library turns annotated method stubs into HTTP calls. The method signature, its type hints and its decorator carry everything needed to build the request and read the response. A library author writes models and stubs; the library supplies the plumbing. The package is called `wirecall`.

Goals:

- **Signature as the single source of truth.** Path, query, header and body come from parameter names and annotations. The result type comes from the return annotation.
- **Zero code for the common case.** A method whose body is `...`, `pass` or only a docstring is generated in full.
- **Escape hatches without leaving the model.** A generator method can change the request, see the raw response, and send again. Plain methods can wrap endpoints freely.
- **Real Python methods.** IDEs and type checkers see the author’s signatures, so the generated client stays discoverable and checkable.
- **Explicit resource handling.** Streaming results close their connection when exhausted or closed.
- **Independent of the HTTP backend.** No `httpx2` type appears in the public API.
- **Safe defaults.** Calls time out, secrets stay out of logs, and by default a request is retried only if it is idempotent or was never sent.

Version 1 is synchronous. Async, pagination, server-sent events and OpenAPI are planned for later; see Scope and roadmap.

## Evaluation of the idea

The idea is sound and proven: several Python libraries already use this pattern. What sets this design apart is the generator body, which puts the whole exchange with the server in one typed method. Its main risks are static typing and how much the defaults infer.

### Prior art

| Library | Style | HTTP backends | Worth borrowing |
| --- | --- | --- | --- |
| [Uplink](https://pypi.org/project/uplink/) | `Consumer` class; `@get` plus `Path`/`Query` annotations; Retrofit-inspired | Requests, aiohttp, Twisted | Pluggable converters; response and error handler hooks |
| [descanso](https://pypi.org/project/descanso/) (formerly dataclass-rest) | `@rest.get` on methods; body ignored; type hints required | requests, aiohttp | Body parameter named `body` by convention; a separate factory for serialization |
| [decorest](https://pypi.org/project/decorest/) | `@GET` plus stacked `@query`, `@header`, `@body` decorators | requests, httpx | Backend chosen per client; a decorator value can be overridden per call |
| [meatie](https://pypi.org/project/meatie/) | `@endpoint` on typed stubs | requests, httpx, aiohttp | Retries, rate limiting and caching as endpoint options |
| [mxhttp](https://pypi.org/project/mxhttp/) | Annotated stubs; return type drives decoding, with streaming and SSE support | httpx | Import-time checks of marker and type combinations; `Response[T]` wrapper |
| [ahttp-client](https://pypi.org/project/ahttp-client/) | `@get` with `Annotated` parameters; body receives the response; before/after hooks | aiohttp, httpx, requests | mypy plugin; explicit opt-in to retry unsafe methods |
| [rapid-api-client](https://pypi.org/project/rapid-api-client/) | Decorators and annotations over pydantic | httpx | One API for sync and async methods |
| wsvclient | Typed stubs; non-empty bodies rejected | requests | Body chosen by type; `Form[str]` markers; `error_for_response()`; converter hooks; raw `client.request()` |

Typed stubs, return-type decoding, retries and streaming therefore all exist elsewhere; mxhttp is the closest competitor. In the documentation pages we read for these libraries we found no equivalent of the generator body, so that is the feature to lead with. It still has to earn its place: wsvclient replaced the custom bodies of its 0.x series with wrapper methods, so the first milestone compares the two on real cases.

### Strengths

- The signature is ordinary Python, so the generated client documents itself and shows up in IDE completion.
- Behaviour comes from type hints, which authors already write for models.
- The generator mode covers token refresh, signing, caching, fallbacks and custom error handling without a separate middleware system.
- Choosing behaviour by return type keeps streaming opt-in and explicit.

### Risks and how the design answers them

| Area | Risk | Answer |
| --- | --- | --- |
| Static typing | Stubs and generators each break a type-checker rule if designed carelessly. | `response.parse()` and `Stream[T]` (see Typing). The first milestone proves them under mypy and pyright. |
| Stub detection | Bytecode alone confuses `return 5` with a docstring-only body. | Compare bytecode, names and constants. A body that does something and is not a generator is an import error. |
| Backend coupling | Exposing backend types would make a second backend a breaking change. The split of httpx into httpx and httpx2 shows how quickly that can matter. | Own `Request`, `Response` and exceptions behind a `Transport`. |
| Scope | The core grows with every new return type or parameter kind. | Markers and readers are extension points (see Extension points), so additions can live in separate packages. |
| Body inference | A POST with only simple parameters sends a query string, which surprises form-based APIs. | One rule based on the type alone; `Form[...]` and `Body[...]` say otherwise. |
| Converter scope | A home-made converter grows without end. | A small built-in converter behind a protocol, plus pydantic and cattrs adapters. |
| Resource leaks | A stream that is never iterated keeps its connection open. | Every stream supports `close()` and `with`, and closes on garbage collection as a last resort. |

## Target usage

This Swagger Petstore client is the reference example. Every rule below must keep it working unchanged.

```python
from dataclasses import dataclass
from typing import List, Optional

@dataclass
class Pet:
    id: int
    name: str
    photo_urls: List[str]
    status: Optional[str] = None

class Pets(Service, path="/pet"):
    @GET("/{pet_id}")
    def get(self, pet_id: int) -> Pet: ...

    @GET("/findByStatus")
    def find_by_status(self, status: List[str]) -> List[Pet]: ...   # ?status=a&status=b

    @POST()
    def add(self, pet: Pet) -> Pet: ...                              # JSON body

    @DELETE("/{pet_id}")
    def delete(self, pet_id: int) -> None: ...

class PetStore(Client):
    converter = Converter(field_name=camel_case)   # photo_urls <-> photoUrls
    pets = service(Pets)

with PetStore("https://petstore.swagger.io/v2", timeout=10) as api:
    pet = api.pets.get(1)
    api.pets.add(Pet(id=2, name="Rex", photo_urls=[]))
```

Petstore also has a form endpoint and a file upload, which version 1 covers:

```python
    @POST("/{pet_id}")
    def rename(self, pet_id: int, name: Form[str]) -> None: ...

    @POST("/{pet_id}/uploadImage")
    def upload_image(self, pet_id: int, file: File[BinaryIO]) -> ApiResult: ...
```

## Core concepts

These public building blocks cover most of the API. The URL of a call is `base_url + service paths + endpoint path`, where the service paths run from the outermost service to the innermost. Parts are joined with exactly one `/`. An empty path adds nothing, so `@GET()` on `/pet` calls `/pet`, while `@GET("/")` calls `/pet/`.

| Name | Kind | Role |
| --- | --- | --- |
| `Client` | Base class | Owns the transport, `base_url`, `timeout`, default headers, `auth`, `retry` and the `converter`. It is a context manager that closes the transport it created. It is also a `Service` with an empty path, so endpoints can be declared on it directly. |
| `Service` | Base class | Groups endpoints under a path: `class Pets(Service, path="/pet")`. An instance is bound to one client, available as `self.client`. |
| `service(cls)` | Descriptor | Attaches a service to a client or to another service. It is created on first access and cached per instance. It is typed so that `api.pets` is a `Pets` to a type checker. Nesting concatenates paths: `api.stores.orders` → `/store/order`. |
| `GET`, `POST`, `PUT`, `PATCH`, `DELETE`, `HEAD`, `OPTIONS` | Decorator factories | `@GET(path="", **options)` turns a method into an endpoint. The parentheses are required: a bare `@GET` raises a `TypeError` that says so. |
| `HTTP(method, path="", **options)`, `verb(method, ...)` | Decorator factory, and a maker of them | Endpoints with any other method; see Other HTTP methods. |

Decorator options, each overriding the client’s value for that endpoint only:

- `headers`: fixed headers added to every call
- `query`: fixed query parameters, such as `{"format": "json"}`
- `timeout`: seconds, or a `(connect, read)` tuple
- `deadline`: seconds allowed for the whole call (see Timeout and deadline)
- `retry`: a `Retry` policy, or `None` to turn retries off; `with_options()` cannot turn them back on
- `auth`: an `Auth` object, or `None` for endpoints such as login that must not send credentials
- `raise_for_status`: `False` is allowed only on endpoints returning `Response`
- `stream`: `True` streams the body of an endpoint returning `Response`
- `chunk_size`: maximum size of the pieces of `Stream[bytes]` and `Stream[str]` (default 8192); unrelated to HTTP chunked encoding
- `follow_redirects`: `False` returns the 3xx response itself; allowed only on endpoints returning `Response`, `Headers` or `None`, and on generators
- `resend_body_to`: other origins to which a redirect may resend the body (see Origins and redirects)
- `none_on`: a status or set of statuses read as `None`, such as `none_on=404` (see Rules shared by all rows)
- `stub`: `True` declares the method a stub whatever its body looks like
- `idempotent`: whether the request may be retried automatically; the default depends on the method (see Retries)
- `idempotency_key`: `True`, or a header name, to send a unique key that makes a POST safe to retry (see Retries)

The decorator returns a real function that wraps the original with `functools.wraps`. Signature, docstring and `help()` are the author’s, with two changes that show callers what they can use: the injected `request` parameter is removed, and the return type of a generator is its result, such as `Optional[Pet]` instead of `Generator[Request, Response, Optional[Pet]]`. Both `__signature__` and `__annotations__` are changed, because Sphinx reads the second. `endpoint_of()` keeps the original. `endpoint_of(Pets.get)` returns the parsed endpoint for introspection and testing.

### Parameters in service paths

A service path may contain placeholders, which every endpoint of the service must supply:

```python
class Orders(Service, path="/users/{user_id}/orders"):
    @GET()
    def list_all(self, user_id: int) -> List[Order]: ...

    @GET("/{order_id}")
    def get(self, user_id: int, order_id: int) -> Order: ...
```

Placeholders of an enclosing service count too. Binding the value once, as in `api.users(5).orders.list_all()`, is on the roadmap.

### When checks run

Mistakes surface at import time, in two stages:

1. **When the service class is created:** everything the class alone decides, such as body mode, the placeholders of its own path, conflicting markers and options that do not fit together. The decorator itself only records the method, so a service is always checked as a whole, after generic type variables are filled in.
2. **When the client class is created:** everything that depends on its converter or on where a service is attached, such as field names, whether a type can be converted, and placeholders of enclosing services, including the ones that a `PathParam` names. Hooks must be registered before that.

Stage 2 builds one plan for each endpoint, service class and client class, because one service can be attached to clients with different converters. A call looks up its plan by the endpoint function itself, together with the classes of the instance and its client, and never by name. `super().get(id)` in a subclass of a generic service therefore uses the subclass’s types, and still calls the parent’s endpoint when the subclass overrides `get`.

In this document, “import time” means one of these two stages.

A name that does not exist yet is tried again at stage 2, and only if it is still missing on the first call. A model may therefore be defined after the service that uses it. With postponed annotations (`from __future__ import annotations`), models and services must be defined at module level, because names local to a function cannot be resolved.

An endpoint on a class that is neither a `Service` nor a `Client` is never checked, so calling it raises a `TypeError`.

### Other HTTP methods

The seven standard decorators are shortcuts for `HTTP()`, which accepts any method name. `verb()` creates a reusable decorator factory with its own default for `idempotent`:

```python
PROPFIND = verb("PROPFIND", idempotent=True)

class Files(Service, path="/files"):
    @PROPFIND("/{path}")
    def propfind(self, path: Annotated[str, PathParam(multi=True)],
                 depth: Header[str] = "1") -> bytes: ...

    @HTTP("PURGE", "/{path}")
    def purge(self, path: Annotated[str, PathParam(multi=True)]) -> None: ...
```

- The method must be a valid HTTP token, checked at import time. It is sent as written, because method names are case-sensitive.
- An unknown method is treated as not idempotent unless `idempotent=True` says otherwise. Parameters map as for any other method.

This is enough for cache purging, `QUERY` and basic WebDAV calls. Full WebDAV support is out of scope for the core and belongs in a separate package built on it, for two reasons:

- **XML.** The converter handles JSON only. Raw XML works through `BodyParam(content_type="application/xml")` and a `bytes` result.
- **`207 Multi-Status`.** It passes the status check even when individual items failed. A generator can inspect the response; a stub does not notice.

### Generic services

Endpoints that repeat for every resource can be declared once, on a generic service:

```python
T = TypeVar("T")

class Crud(Service, Generic[T]):
    @GET("/{id}", none_on=404)
    def get(self, id: int) -> Optional[T]: ...

    @POST()
    def add(self, item: Body[T]) -> T: ...

class Pets(Crud[Pet], path="/pet"):
    @GET("/findByStatus")
    def find_by_status(self, status: List[str]) -> List[Pet]: ...

class Users(Crud[User], path="/user"): ...
```

- When a subclass fills in the type variables, it gets its own copy of each inherited endpoint with the real types. Mapping, checks and `endpoint_of(Pets.get)` all use those.
- A class with an open type variable is not checked until a subclass fills it in. Attaching a service with an open type variable to a client is a `TypeError`.
- Plain inheritance works the same way. A subclass may override an endpoint, and it inherits `path` unless it gives its own.

### Names

- Library state lives under the private attribute `_wirecall`.
- Only the base exception, `WirecallError`, carries the library’s name. Other names have no prefix, since the module already qualifies them: `wirecall.NotFound`.
- These names are reserved on every service: `client`, `error_for_response`, `headers`, `timeout`, `deadline` and `retry`. `Client` adds `auth`, `base_url`, `close`, `converter`, `error_body_chars`, `errors`, `max_line_length`, `max_response_size`, `request`, `resend_body_to`, `send`, `transport` and `with_options`.
- An endpoint or an attached service with a reserved name raises a `TypeError` at import. `auth = service(Auth)` is the likely case; `login` or `sessions` avoids it.
- `headers`, `timeout`, `deadline` and `retry` may be set as class attributes of a service or client, which is what the “class” columns under Precedence mean.
- An endpoint named `list` shadows the builtin inside its class, so a later `-> list[Pet]` in the same class fails. The documentation recommends `typing.List`, as above, or a name such as `list_all`.

### Per-call settings

`api.with_options(timeout=3)` returns a shallow copy of the client with other settings. It accepts `timeout`, `deadline`, `headers`, `retry` and `auth`, and it shares the original’s transport. Closing the copy does not close the transport. The copy starts with no cached services; otherwise `pets` would still belong to the original client and ignore the new settings. An endpoint declared with `retry=None` or `auth=None` keeps that opt-out.

```python
api.with_options(timeout=3, retry=None).pets.get(1)
```

Endpoints do not accept hidden parameters such as `_timeout`, which would pollute every signature.

### Undeclared endpoints

`client.request()` calls an endpoint nobody has declared yet, with the same auth, retries, errors and decoding:

```python
pets = api.request("GET", "/pet/findByStatus", query={"status": "sold"}, returns=List[Pet])
```

It accepts `query`, `headers`, `json`, `content`, `timeout`, `deadline` and `returns`. Without `returns` it reads the response like an endpoint with no annotation.

The path may also be an absolute URL, to follow a “next page” link from a response. Credentials are sent only if it has the same origin as `base_url` (see Origins and redirects). Any other path is appended to `base_url`, so a link such as `/v2/pet?page=2` would repeat the `/v2`. `response.resolve(link)` turns a link of any form into an absolute URL, relative to the URL of the response.

### One place for every send

Every request passes through `Client.send(request, *, stream) -> Response`, which covers auth, retries and redirects. A subclass can override it for tracing or metrics, once per send. To observe each attempt instead, wrap the `Transport`.

`request.endpoint` says which endpoint a request comes from, so metrics can be grouped by `Pets.get` or `/pet/{pet_id}` rather than by thousands of distinct URLs:

```python
class PetStore(Client):
    def send(self, request: Request, *, stream: bool) -> Response:
        name = request.endpoint.name if request.endpoint else "undeclared"
        with metrics.timer(name):
            return super().send(request, stream=stream)
```

### Building without sending

`build_request(api.pets.get, 1)` returns the `Request` that the call would send, for tests and debugging. Its arguments are type-checked against the endpoint. Auth is not applied, and a generator’s body does not run.

## Extension points

When a class is checked, each endpoint becomes a plan: one marker for every parameter, which writes to the request, and one reader, which turns the response into the result. The built-in kinds use the same two interfaces that other packages can implement.

```python
class ParamMarker:
    def check(self, param: ParamInfo, converter: ConverterProtocol) -> None: ...   # at stage 2
    def apply(self, request: RequestBuilder, value: Any) -> None: ...              # on each call

class Reader(Protocol):
    stream: bool             # leave the body unread?
    accept: str              # default Accept header
    def read(self, response: Response, context: ReadContext) -> Any: ...
```

- **Markers.** Any `ParamMarker` in `Annotated[...]` works, so `Annotated[str, CookieParam("session")]` needs no change in the core. `RequestBuilder` offers the path values, query, headers and body, and rejects a second body.
- **Readers.** A type brings its own reader through a class method `__reader__(cls, args)`, where `args` are its type arguments. That is how `Paginated[Pet]` or an event stream would work.
- **Streaming readers** use `response.iter_bytes()` or `response.iter_lines()` and return an object that owns the response.
- **Types you do not control** use `Annotated[Feed, ReadWith(AtomReader())]` as the return annotation.
- `ReadContext` gives a reader the annotation, the converter, the request and the client, so a reader can send more requests.

There is no global registry: everything is reachable from the annotation. These interfaces are marked provisional until an add-on outside the core uses them.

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

**Default headers.** The library sets `User-Agent: wirecall/<version>` and an `Accept` header that follows the return type, because some servers otherwise answer with HTML or XML: `application/json, */*;q=0.1` where JSON is expected, `application/x-ndjson, */*;q=0.1` for `Stream[Model]`, and `*/*` elsewhere. Any header set by the author wins, with one exception: a multipart body sets its own `Content-Type`, because the type holds the boundary, unless a `Header` parameter sets it. Forms and bodies with a declared `content_type` win over the defaults of the client and the service, but not over the decorator.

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

Building requests and decoding bodies does no I/O. Only a thin driver talks to the transport, so an async driver over `httpx2.AsyncClient` can reuse the rest.

### Order of one call

1. Build the `Request` from the arguments and start the deadline.
2. Run a generator up to its `yield`. A stub goes straight to step 3.
3. Call `Client.send()`, which runs the retry loop. Each attempt is one pass through steps 4 and 5.
4. For the first URL and for each redirect, auth receives a fresh copy of the request and adds credentials or signs it. Retries and redirects therefore never carry an old signature, and generators never see secrets in their `request`.
5. The transport sends. The core reads the body, unless the result is a stream.
6. A generator receives the response and may yield again, which returns to step 3.
7. Apply `none_on`, check the status, then read the result by the return annotation. A generator does this through `parse()`.

### Origins and redirects

Credentials belong to the origin (scheme, host and port) of `base_url`. A user name and password in `base_url` become `BasicAuth` and are removed from the URL; in any other URL that the author gives they are an error. Requests to any other origin are sent without auth, and:

- After a redirect to another origin, or when a generator has changed the URL to one, only `Accept`, `Accept-*`, `Content-*`, `Range`, `If-Range` and `User-Agent` are kept. A list of safe headers is used because an API key can be in a header with any name. `Range` and `If-Range` are on it because a resumed download that is redirected to a storage server would otherwise return the whole file.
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

A generator can decide case by case instead (see Generator).

## Method body modes

The body of the decorated method picks one of two modes.

| Mode | Detected when | Gets the request | Sees the raw response | Result |
| --- | --- | --- | --- | --- |
| Stub | Body is `...`, `pass`, a docstring only, or a bare `raise NotImplementedError` | No | No | Response read by the return annotation |
| Generator | Body contains `yield` | Yes, through a `request` parameter | Yes, before any status check | The generator’s return value |

Any other body raises a `TypeError` at import time, with a message that suggests a generator or a plain method. An `async def` method, with or without `yield`, raises one that says async is not supported yet.

*Diagram: The body mode only changes what runs around the send (call pipeline · 2 body modes, 1 shared send)*

A generator’s `request` parameter must be keyword-only or the last parameter. It is written `*, request: Request = INJECTED`. A stub may not declare one.

### Stub

```python
@GET("/{pet_id}")
def get(self, pet_id: int) -> Pet: ...
```

### Generator: full control over request and response

```python
@GET("/{pet_id}")
def find(self, pet_id: int, *, request: Request = INJECTED) -> Generator[Request, Response, Optional[Pet]]:
    response = yield request
    if response.status_code == 404:
        return None
    return response.parse(Pet)        # checks the status, then reads a Pet
```

To change a request before it is sent, edit it and parse the response in one line:

```python
@GET("/inventory")
def inventory(self, *, request: Request = INJECTED) -> Generator[Request, Response, Dict[str, int]]:
    request.headers["X-Trace-Id"] = self.client.new_trace_id()
    return (yield request).parse(Dict[str, int])
```

Declaring `client: "PetStore"` in the service’s class body gives `self.client` its precise type.

A generator may yield any number of times, so it can send again after looking at a response:

```python
@GET("/report", deadline=300)
def report(self, *, request: Request = INJECTED) -> Generator[Request, Response, Report]:
    response = yield request
    while response.status_code == 202:              # not ready yet
        response.wait(default=1)
        response = yield request
    return response.parse(Report)
```

`response.wait()` sleeps for the time in `Retry-After`, or for `default` seconds without one. It reads both forms of the header, seconds and a date, and treats a date in the past as zero. If the wait is longer than the time left before the deadline, it raises `DeadlineExceeded` at once, so a server that asks for a day cannot hold up the call. `retry_after()` returns the same number without sleeping.

With automatic redirects off, a generator can also follow a redirect itself, for example to inspect the destination before resending a body:

```python
@POST("/upload", follow_redirects=False)
def upload(self, data: Body[bytes], *, request: Request = INJECTED) -> Generator[Request, Response, Result]:
    response = yield request
    if response.status_code in (307, 308):
        target = urljoin(request.url, response.headers["Location"])
        if urlsplit(target)[:2] != ("https", "uploads.example.com"):
            raise ValueError(f"unexpected redirect to {target}")
        request.url = target
        response = yield request          # same method and body, new origin
    return response.parse(Result)
```

The redirect rules about bodies and HTTPS apply only to automatic redirects, so the check is up to the generator. Credentials are still left out for another origin.

Rules:

- `response.parse(tp)` follows the return-type table. It rejects an unfollowed 3xx even with `follow_redirects=False`, so a redirect that the generator did not handle is never read as a result. `parse(tp, check=False)` skips the status check, to read error bodies.
- Returning before the first `yield` skips the call, for example to serve from a cache.
- Each response is closed when the next request is yielded, and the last one when the generator ends, unless the result is a stream that now owns it.
- A transport error is raised inside the generator at the `yield`, so `try`/`except` can implement a fallback.
- The returned value is final. Returning a `Response` from an endpoint whose result type is something else raises a `TypeError` that points to `parse()`.
- Yielding a request whose body is an iterator or a non-seekable stream for a second time raises `BodyNotReplayable`.

### Plain methods

A method without a decorator needs nothing from the library. It is the simplest way to validate input, cache, compute an argument or combine endpoints:

```python
class Stores(Service, path="/store"):
    client: "PetStore"

    @GET("/inventory")
    def _inventory(self, x_trace_id: Header[str]) -> Dict[str, int]: ...

    def inventory(self) -> Dict[str, int]:
        return self._inventory(self.client.new_trace_id())
```

| Need | Use |
| --- | --- |
| Fixed header or query parameter | `headers=` or `query=` |
| Computed argument, validation, cache | A plain method |
| Credentials or signing | `Auth` |
| Something on every call | `Client.send()` |
| The built request or raw response of one endpoint | A generator |

### Detecting a stub

At import time the library compiles reference stubs and compares each method with them in the same interpreter. Two functions match when their `co_code`, `co_names` and `co_consts` are equal, ignoring the docstring constant and any `NOP` instruction. With `-OO`, Python 3.11 and 3.12 leave a `NOP` where the docstring was. Bytecode alone is not enough: on Python 3.13 `return 5` has the same bytecode as a docstring-only body, and `raise ValueError` the same as `raise NotImplementedError`.

A body that compiles to the same code as `pass`, such as `return None`, a bare `return` or a lone annotation, also counts as a stub. Nothing is lost, because such a body does nothing. A body with only an `assert` is rejected normally, but under `-O` Python removes the `assert` and leaves a stub.

This rule was checked on Python 3.11 to 3.14, each also with `-O` and `-OO`; the tests run the same cases on every supported version. `raise NotImplementedError("message")` is not recognised, so it needs `stub=True`.

### Alternatives considered

- **A hook mode:** a plain body that runs before the send. Generators and plain methods already cover it. It also needed a special return value to mean “send now”, and it turned any accidental body into valid code.
- **A context variable** (`current_request()` inside the body). It is implicit and hard to type, and it cannot show the response.
- **Separate `before` and `after` decorators.** They split one endpoint’s logic across functions and duplicate the generator mode.
- **Generators that yield once.** Simpler, but it rules out polling, fallbacks and resending after a token refresh.
- **Returning the raw `Response` from a generator and letting the library read it.** Shorter, but a type error under the declared result type.

## Parameter mapping

Each parameter after `self` goes to exactly one place in the request. The first rule that matches wins.

1. An explicit marker: `Query[T]`, `Header[T]`, `Body[T]`, `Form[T]` or `File[T]`.
2. A name that appears as `{name}` in the path template goes into the path.
3. A *simple* type goes into the query string. Simple types are `str`, numbers, `bool`, `Decimal`, `UUID`, `Enum`, `Literal`, dates and times; a `NewType`, `Optional` or `Union` of these; and a `list`, `tuple` or `set` whose elements are simple. A parameter without an annotation counts as simple.
4. Everything else (models, mappings, lists of models, a bare `list`) goes into the JSON body.

The HTTP method plays no part, so custom verbs follow the same rules. One consequence: `List[int]` on a POST goes into the query, and `Body[List[int]]` sends it as JSON.

`Form[str]` is short for `Annotated[str, FormParam()]`. The long form takes a wire name and options: `Annotated[int, QueryParam("pageSize")]`. `Optional[Form[str]]` means the same as `Form[Optional[str]]`: a marker is also found inside an `Optional`. There is no `Path[T]`, which would clash with `pathlib.Path`; path parameters are matched by name, and `PathParam` is only for options. The markers are `PathParam`, `QueryParam`, `HeaderParam`, `BodyParam`, `FormParam` and `FileParam`.

Checks at import time:

- Every `{field}` in the path, including the service paths, has a parameter.
- At most one parameter reaches the body by rule 4. Several bodies need `Body[...]` markers (see JSON bodies). An unmarked one next to a `Body[...]` is an error too, with a message that says to mark both.
- JSON, raw and form or file bodies are not combined.
- An unmarked body on GET or HEAD is an error, because servers often ignore it. `Body[...]` allows it.
- A model or mapping marked for the path, query, a header or a form is an error, unless the converter has a hook for it.
- Unmarked `bytes` and file objects are errors; they need `Body[...]` or `File[...]`.
- `*args` and `**kwargs` are rejected. Extra query parameters through `**kwargs` would hide misspelt arguments; `client.request()` covers open-ended queries.

### Value encoding

| Value | Path | Query or form | Header | Body |
| --- | --- | --- | --- | --- |
| `None` | error | parameter omitted | header omitted | no body |
| `UNSET` | error | parameter omitted | header omitted | no body |
| `bool` | `true` / `false` | `true` / `false` | `true` / `false` | JSON boolean |
| `Enum` | its value | its value | its value | its value |
| `date`, `datetime`, `time` | ISO 8601 | ISO 8601 | ISO 8601 | ISO 8601 string |
| `list`, `tuple`, `set` | error | key repeated: `?status=a&status=b` | joined with `,` | JSON array |
| model | error | error | error | JSON object via the converter |
| `bytes`, file object, iterator of `bytes` (with `Body[...]`) | — | — | — | sent raw |
| anything else | `to_param(value)`, URL-quoted with no safe characters | `to_param(value)` | `to_param(value)` | via the converter |

**The converter formats parameters too.** The table describes `to_param()` of the built-in converter. It applies registered hooks first, so a hook that turns `Money` into `"10 EUR"` works in a body and in `Query[Money]` alike. A hook whose result is not a single value is an error there.

**Lists in a query.** Repeated keys are the default. `QueryParam(style="csv")` sends `?status=a,b` instead.

**Unsafe path values.** A path value raises a `ValueError` before anything is sent if it encodes to an empty string, or if any of its segments is `.` or `..`, where both `/` and `\` separate segments. The finished path is checked again after substitution, because `/{a}{b}` with two `.` values also makes `..`. There is no option to turn this off. Quoting does not protect against these: an empty ID would turn `DELETE /pet/{pet_id}` into `DELETE /pet/`, and `..` can be normalized into a different endpoint. `../admin` is rejected as well: it is sent as `..%2Fadmin`, which some servers decode before they normalize the path.

**Paths with several segments.** `/` is encoded by default, so `docs/a.txt` becomes `docs%2Fa.txt`. `PathParam(multi=True)` keeps the slashes and encodes each segment separately. Every segment must pass the unsafe-value check above, so `docs/../x`, `docs//x` and a leading slash are rejected; one trailing slash is allowed, since WebDAV uses it for collections.

**Header values** containing a line break raise a `ValueError`.

### JSON bodies

- A single body parameter is the body itself.
- With `BodyParam(embed=True)`, or with two or more `Body[...]` parameters, the body is an object with one key per parameter. This suits small bodies that do not deserve a model:

```python
@POST("/{pet_id}/move")
def move(self, pet_id: int, store_id: Body[int], reason: Body[Optional[str]] = None) -> None: ...
# {"storeId": 7}
```

- Embedded keys follow the converter’s `field_name`, and an embedded `UNSET` is left out. `None` follows the same rule as in model fields (see Absent and null fields): with `omit_none=True` it is left out only if it is also the parameter’s default, and otherwise sent as `null`. If the parameter’s type includes `Unset`, `None` is always sent as `null`.
- `BodyParam(content_type="application/xml")` sends `bytes` or `str` raw with that media type. `bytes`, files and iterators are always raw, by default as `application/octet-stream`. An iterator, as in `Body[Iterator[bytes]]`, is uploaded as it is produced, using chunked transfer encoding, and cannot be replayed for a retry. A `str` without a `content_type` is a JSON string.

### Forms and files

- `Form[...]` parameters alone produce `application/x-www-form-urlencoded`. A POST with only simple parameters and no marker still sends a query string, for predictability.
- Any `File[...]` parameter makes the request `multipart/form-data`, with the `Form[...]` parameters as its other parts.
- A `File[...]` value is `bytes`, a binary file object, a `pathlib.Path`, or `FilePart(content, filename=None, content_type=None)`. File objects are streamed rather than read into memory. The library opens a `pathlib.Path` for each attempt and closes it afterwards, so such an upload can be retried; a file object you pass in stays open and is yours to close.

### Naming

- A name given in the marker, such as `QueryParam("pageSize")`, always wins.
- Otherwise the converter’s `field_name` applies to query, form and file parameters as it does to body fields: with `camel_case`, `page_size` is sent as `pageSize`. Without a `field_name` the Python name is used.
- Path parameters match their placeholder exactly.
- Header names default to the parameter name in Title-Case with dashes: `x_api_key` → `X-Api-Key`.
- Defaults from the signature apply, so `limit: int = 20` always sends `limit=20`, and `limit: Optional[int] = None` sends nothing.
- `QueryParam(secret=True)` and `HeaderParam(secret=True)` hide the value in logs and error messages.

## Return type mapping

The return annotation decides how the response is read and whether it is streamed. The status check runs first, except in a generator, which checks when it calls `parse()`.

| Annotation | Result | Streamed |
| --- | --- | --- |
| `None` | Nothing; a short body is read so that the connection can be reused, and a long one closes it | No |
| *(no annotation)* | JSON if the response is JSON, `str` for `text/*`, otherwise `bytes`; an empty body gives `None`. On HEAD, `Headers`. | No |
| `Response` | The library’s `Response`; add `raise_for_status=False` to inspect errors | Only with `stream=True` |
| `Headers` | The response headers; the usual choice for HEAD | No |
| `WithResponse[T]` | `.data` read as `T`, plus `.status_code`, `.headers` and `.url` | As `T` |
| `bytes` | `content` | No |
| `str` | Text decoded with the Content-Type charset, UTF-8 as fallback; empty body gives `""`; a JSON string value is unquoted | No |
| `int`, `float`, `bool`, `Decimal` | Parsed from JSON or from a plain-text body | No |
| `dict`, `list` | Parsed JSON | No |
| `JsonObject` | Read-only mapping with attribute access; nested objects are `JsonObject`, arrays are tuples. Keys named like a mapping method, such as `items`, need `obj["items"]`. | No |
| A model, `List[Model]`, `Optional[Model]`, `Union[...]`, `Dict[str, Model]` | JSON structured by the converter | No |
| `Lines` | Stream of decoded lines | Yes |
| `Stream[bytes]`, `Stream[str]` | Stream of raw or decoded chunks of `chunk_size` | Yes |
| `Stream[Model]` | NDJSON: one model per non-empty line | Yes |
| `ByteStream` (`io.BufferedReader`) | File-like object over the decompressed body | Yes |
| `TextStream` (`io.TextIOWrapper`) | Same, decoded with the response charset | Yes |

### Rules shared by all rows

- **JSON detection:** `application/json` or any `+json` media type. When the annotation requires JSON, the body is parsed whatever its media type, because many servers mislabel it.
- **NDJSON** media types are not checked, for the same reason.
- **Charset:** the `charset` parameter of Content-Type, else UTF-8. ISO-8859-1 is not assumed for `text/*`.
- **Empty body:** gives `None` if the annotation allows `None`; otherwise, apart from `str`, `bytes` and `Stream`, it raises `DecodeError`.
- **Size limit:** `max_response_size` on the client limits bodies read into memory; by default there is no limit. Streams have no total limit, but `max_line_length` (default 10 MiB) limits each line of `Lines`, `Stream[Model]` and `iter_lines()`, so a server that never ends a line cannot exhaust memory. Both count bytes after decompression and raise `ResponseTooLarge`. Error bodies are read up to 1 MiB.
- **Status check:** 4xx and 5xx raise `HTTPError`, and so does a 3xx that was not followed, such as `304 Not Modified`, unless a stub sets `follow_redirects=False`. In a generator, `parse()` always rejects a 3xx.
- **HEAD** has no body, so only `Headers`, `Response`, `None` and `WithResponse[None]` are allowed, or `Optional` forms of these with `none_on`.
- **`none_on`** turns the listed 4xx statuses, or 304, into `None` before the status check and before `errors` applies. The annotation must allow `None`, or it is an import-time error. With `WithResponse[Optional[T]]`, `.data` is `None`. On `-> None` it makes a DELETE of something already gone succeed. It is not allowed on generators, which can test the status themselves. A wrong base URL also answers 404, so the option is never on by default.
- **Streams own the connection.** They close it when exhausted, on `close()`, at the end of a `with` block, or when garbage-collected.
- **`raise_for_status=False`** with any annotation other than `Response` is an import-time error, because an error body would otherwise be read as the success model.
- **`Iterator[...]`** is rejected at import time with a message naming `Stream[...]`. An `Iterator` has no `close()` or `with` support for type checkers.
- **Unknown annotations** fall through to the converter, so new model systems need only a converter adapter. A type the converter cannot handle is an import-time error.

```python
@GET("/log")
def tail(self) -> Lines: ...

with api.logs.tail() as lines:
    for line in lines: ...
```

### Streaming rules

- **Prompt delivery.** `Lines` and `Stream[Model]` yield each line as soon as it has arrived in full. They never wait for a buffer to fill, which live logs depend on.
- **`chunk_size` is a maximum.** `Stream[bytes]` and `Stream[str]` yield whatever has arrived, up to that size, and never an empty chunk. `Stream[str]` never splits a character between chunks.
- **Line endings.** `Lines` and `Stream[Model]` split on `\n` and `\r\n` only, and strip them, even when `\r\n` arrives in two pieces. `str.splitlines()` is not used, because it also splits on characters such as U+2028, which may appear inside JSON strings. A last line without a line ending is still yielded. `TextStream` also does not split on a lone `\r`, but it keeps line endings, as files do.
- **Broken connections.** A stream cut off before the end of the body raises `TransportError`; it never looks like a normal end. Lines completed before the break are yielded first, and a partial last line is discarded.
- **Bad items.** A line that is not valid JSON or does not fit the model raises `DecodeError` at that item, with its line number, and closes the stream.
- **Transfer encoding is invisible.** `Transfer-Encoding: chunked` is decoded by the transport, and its chunk boundaries are not exposed, because proxies may change them.

The read timeout also applies between pieces of a stream. An endpoint that can stay silent for long needs `timeout=(5, None)`.

## Converter

The converter turns models into JSON-ready data for request bodies, and JSON back into typed values for results. It is a class attribute of the client, so all services of one API share it.

```python
class ConverterProtocol(Protocol):
    def unstructure(self, obj: Any, *, partial: bool = False) -> Any: ...   # model -> JSON-ready data
    def structure(self, data: Any, tp: Any) -> Any: ...                     # JSON data -> instance of tp
    def to_param(self, obj: Any) -> Union[str, List[str], None]: ...        # path, query, header or form value
    def wire_name(self, name: str) -> str: ...                              # photo_urls -> photoUrls
    def dump_json(self, data: Any) -> bytes: ...
    def load_json(self, raw: bytes, tp: Any) -> Any: ...                    # tp: may need exact Decimals
```

`BaseConverter` implements everything except `unstructure` and `structure`, so a custom converter needs only those two. `partial` is true for PATCH. `dump_json` rejects `NaN` and infinities, which Python would otherwise write as invalid JSON.

### Built-in converter

`Converter(field_name=None, omit_none=True, unknown="ignore", coerce=False, decimal_as_number=False)` is the default implementation of the protocol. It supports:

- dataclasses, with `field_name` mapping Python names to JSON keys (`camel_case` provided) and `Annotated[str, JsonName("...")]` overriding one field
- generic dataclasses such as `Page[Pet]`
- other classes with annotated attributes (see Annotated classes)
- `TypedDict`, checked on receipt, with its keys kept as written in both directions
- pydantic v2 models, through `model_dump(mode="json", by_alias=True)` and `model_validate`
- `Enum`, `Literal`, `NewType`, `datetime`, `date`, `time`, `Decimal`, `UUID`, and `bytes` as base64
- `List`, `Set`, `Tuple`, `Dict`, `Optional`, `Union`, `X | Y`, `Annotated`
- `JsonObject`, sent like a `dict`, so a received object can be sent back

`NamedTuple` and attrs classes need a hook or the cattrs adapter.

Sending follows the runtime type of each value; receiving follows the annotation, because JSON does not say which class it represents.

**`Decimal`** is sent as a string, which keeps its exact value. `decimal_as_number=True` sends a JSON number for APIs that require one; it goes through `float` and can lose digits.

Structuring is strict: `"5"` is not an `int`, a `bool` is not an `int`, and a missing required field fails. An `int` is accepted for a `float`. A `Decimal` is read from a JSON string or number; a number is parsed from the JSON text, not through a `float`.

- `coerce=True` relaxes this for servers that send numbers or booleans as strings: `"3"` becomes `3` and `"true"` becomes `True`. Lossy conversions such as `1.5` to `int` still fail. In a union, an exact match is tried before coercion.
- `unknown="error"` rejects JSON keys that the model does not declare, which helps to spot API changes in tests. By default they are ignored.
- Errors name the field that failed: `Pet.tags[2].id: expected int, got str`.

### Annotated classes

A class that is not a dataclass is converted through the annotations in its body:

```python
class Pet:
    id: int
    name: str
    photo_urls: Annotated[List[str], JsonName("pictures")]
    _cache: Dict[str, Any]            # private: ignored

    def __init__(self, id: int, name: str, photo_urls: List[str]) -> None: ...
```

Sending reads each field from the instance. Receiving converts each value and calls `__init__` with keyword arguments, so the class’s own validation runs. The rules are strict, so that both directions always agree:

1. Fields are the public annotated attributes, including inherited ones. `ClassVar` attributes and names starting with `_` are skipped.
2. If the class has an `__init__`, every field must be one of its arguments, and every other argument must have a default. The library never bypasses an `__init__` that does not match, since that could build an invalid object.
3. If the class has no `__init__`, an empty instance is created and its attributes are set. A missing field falls back to its class-level default, or fails if it has none.
4. A class with no annotated fields is never converted by guesswork. It raises a `TypeError` that names the class and suggests a hook.
5. A registered hook always wins.

The documentation recommends `@dataclass` for new models: it costs one line and adds `__repr__` and `__eq__`. Annotated classes are for code that has its own `__init__` or cannot be edited. The documentation also warns that every public annotated attribute is sent, including one such as `password`. Types that map to a single JSON value, such as `Money` to `"10 EUR"`, need a hook.

### Checking types

Hooks belong to a converter, and the converter belongs to the client, so convertibility is checked when the client class is created (see When checks run). A custom converter can take part by providing an optional `check(tp)` method that raises `TypeError`.

### Custom types

Hooks are registered on one converter, never globally:

```python
conv = Converter(field_name=camel_case)
conv.register_structure_hook(Money, lambda data, tp: Money.parse(data))
conv.register_unstructure_hook(Money, str)
conv.register_subclass_resolver(Animal, lambda data: ANIMALS[data["kind"]])

class Shop(Client):
    converter = conv
```

A subclass resolver picks the class to build when the annotation is a base class. Hooks take precedence over built-in handling.

### Unions

Members are tried in order and the first that fits wins. When reading JSON, an earlier member can therefore hide a later one: `Union[str, datetime]` would always give a `str`. Such a union is rejected at import time, with a message that suggests the other order; `Union[datetime, str]` is fine. Parameters are not affected, since sending follows the runtime type.

Order is not enough for models, since ignoring unknown keys lets a `Dog` fit `Cat`. A union of several models must therefore be distinguishable, or it is rejected at import time. One of these is enough:

- a shared field typed as a different `Literal` in each model, which is detected automatically
- `Annotated[Union[Cat, Dog], Discriminator("petType")]`
- a required field in each model that the others do not have

### Absent and null fields

With `omit_none=True`, a model field that is `None` is left out of request bodies if `None` is also its default. Otherwise it is sent as `null`, because leaving it out would change its meaning: with `limit: Optional[int] = 10`, the receiver would read a missing field as `10`, and a required field would be missing.

In a `dict`, keys and `None` values are kept as they are: neither `field_name` nor `omit_none` applies. Its values are still converted, so it may contain dates or models. Keys that are not strings are encoded like query values.

Leaving out `None` is wrong for PATCH, where `null` clears a field and absence leaves it alone. A field whose type includes `Unset` keeps the two apart:

```python
@dataclass
class PetPatch:
    name: Union[str, Unset] = UNSET
    status: Union[str, None, Unset] = UNSET

api.pets.update(1, PetPatch(status=None))     # {"status": null}
```

For these fields `UNSET` is omitted and `None` is sent as `null`, whatever `omit_none` says. On PATCH (`partial=True`), pydantic models are dumped with `exclude_unset=True` and without `exclude_none`, which has the same effect. On other methods they follow the `omit_none` rule above. `exclude_none` is not used, because it ignores the defaults.

### Adapters

- `PydanticConverter`: delegates everything to a `TypeAdapter`, for clients built entirely on pydantic.
- `CattrsConverter`: wraps a configured `cattrs.Converter`, for authors who already use cattrs.

Both are optional extras, so the core keeps `httpx2` as its only required dependency.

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
| `RefreshingAuth(get_token)` | Bearer token from `get_token()`, cached; on a 401 it is renewed and the request is sent once more. A lock lets only one thread refresh at a time, and a thread that waited uses the new token instead of refreshing again. A thread waits no longer than the time left before its deadline, then raises `DeadlineExceeded`. |

A request whose body cannot be replayed is not sent again; the 401 is returned as it is. OAuth2 grant flows are left for later; `RefreshingAuth` accepts any function that fetches a token. If that function calls an endpoint of the same client, the endpoint needs `auth=None`; otherwise the library raises an error instead of deadlocking.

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
- A `ConnectError` is retried for every method if nothing was sent in that attempt, including requests made by auth and earlier redirects. Otherwise the rule for idempotent endpoints applies: after a POST answered with 303, a failure to connect to the next URL must not repeat the POST.
- With `idempotency_key=True` the endpoint counts as idempotent, so a POST is retried without `unsafe=True`. A UUID is generated when the request is built and sent as `Idempotency-Key` on every attempt, and also if a generator yields the same request again. A string gives another header name, and a `HeaderParam` with that name lets the caller supply the key. Use it only if the API documents support: a server that ignores the header would repeat the effect.
- The wait is exponential with full jitter. `Retry-After` takes precedence; if it exceeds `max_delay`, the library gives up at once. The same applies to any wait longer than the time left before the deadline.
- A body that cannot be replayed is never retried, and neither is a stream once it has been handed to the caller. Until then, a streaming endpoint is retried on a status such as 503 like any other.
- When attempts run out, the last response or error is handled as usual.

In generator mode the policy applies to each `yield` separately.

## Errors, configuration and precedence

The library raises its own exceptions. Settings resolve from the most specific level to the least.

### Errors

```
WirecallError
├── TransportError          no response arrived, or its body was cut off
│   ├── ConnectError
│   │   └── ConnectTimeout      also a RequestTimeout
│   ├── RequestTimeout
│   │   └── PoolTimeout         no free connection in the pool
│   └── DeadlineExceeded
├── HTTPError               4xx, 5xx or an unfollowed 3xx; has .response
│   ├── ClientError         BadRequest, Unauthorized, Forbidden, NotFound, Conflict,
│   │                       UnprocessableEntity, TooManyRequests
│   └── ServerError
├── DecodeError             body unreadable or not fitting the type; has .response
├── RedirectError           blocked redirect, or too many; has .response
├── ResponseTooLarge        over max_response_size or max_line_length; has .response
└── BodyNotReplayable       the body would have to be sent or signed again, but cannot be
```

- These do not subclass the backend’s exceptions. The backend’s exception is kept as `__cause__`.
- The text of an `HTTPError`, `str(error)`, holds the method, the redacted URL and the status. It leaves the body out, because exception messages end up in logs and a body can hold tokens or personal data. The client’s `error_body_chars=300` adds the first 300 characters; the default is `0`. The body is always available through `.data`, `.message` and `.response`.
- `HTTPError` also has `.status_code`, `.data` (the decoded JSON body, or `None`) and `.message`, taken from common JSON keys (`message`, `error_description`, `detail`, `error`, `title`) or from a text body.
- An author can map statuses to their own `HTTPError` subclasses on the client: `errors = {404: PetNotFound}`.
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

### Logging and redaction

The `wirecall` logger writes one DEBUG line per attempt with endpoint name, method, URL, status and duration, and one INFO line per retry. It never logs bodies. The loggers of the backend are silenced during a call, because they do not redact (see Requests, responses and transport).

In logs and exception messages these values become `***`: anything set by auth, parameters marked `secret=True`, the `Authorization`, `Cookie` and `Set-Cookie` headers, user info in the URL, and query parameters with well-known secret names such as `api_key`, `token` and `signature`.

### Timeout and deadline

The default is `(5, 30)`: 5 seconds to connect and 30 between bytes sent or received. `timeout=None` waits forever and has to be written out.

A timeout limits each wait, not the whole call: with retries and a slow server, a call can take minutes. `deadline=20` limits everything from building the request to reading the result, including retries, waits, auth refresh, redirects and every yield of a generator. There is no deadline by default.

- Each attempt’s timeouts are shortened to the time left. When none is left, `DeadlineExceeded` is raised.
- For a streaming result the deadline ends when the stream is returned.
- The core reads bodies in pieces and checks the deadline between them, so a server that sends a byte at a time cannot extend the call.
- It is checked between blocking operations, so a call can overrun by one of them: a DNS lookup, a single read, or a `time.sleep()` in a generator. `response.wait()` respects the deadline.

### Precedence

| Setting | `with_options` | Decorator | Service class | Client instance | Client class |
| --- | --- | --- | --- | --- | --- |
| `timeout`, `deadline` | yes | yes | yes | yes | yes |
| `headers` | merged | merged | merged | merged | merged |
| `retry` | yes | yes | yes | yes | yes |
| `auth` | yes | yes | — | yes | — |
| `raise_for_status` | — | yes | — | — | — |
| `query`, `follow_redirects`, `none_on`, `idempotency_key` | — | yes | — | — | — |
| `resend_body_to` | — | yes | — | yes | yes |
| `max_response_size`, `max_line_length`, `error_body_chars` | — | — | — | yes | yes |
| `converter`, `errors` | — | — | — | — | yes |

The leftmost value wins. Headers are merged by name, and a `None` value removes a header set at a less specific level. A `Header[...]` parameter overrides every level. There is one exception: `auth=None` and `retry=None` on a decorator always win, so `with_options()` neither adds credentials to such an endpoint nor turns its retries back on.

## Typing and IDE support

Callers must see the author’s signature and the real result type. Authors must pass mypy and pyright in strict mode without a `type: ignore` on every endpoint. The package ships `py.typed`.

A sketch of the decorators, generators, generic services and `client` below passes mypy 2.5 and pyright 1.1.414 in strict mode, apart from the `Optional` case described under 3. The first milestone proves the real implementation.

### 1. Typed decorators with overloads

```python
P = ParamSpec("P")
R = TypeVar("R")
S = TypeVar("S", bound=Service)

class EndpointDecorator(Protocol):
    @overload   # generator bodies: callers see the generator's return type
    def __call__(self, f: Callable[Concatenate[S, P], Generator[Any, Any, R]]) -> Callable[Concatenate[S, P], R]: ...
    @overload   # stubs: signature unchanged
    def __call__(self, f: Callable[Concatenate[S, P], R]) -> Callable[Concatenate[S, P], R]: ...

def GET(path: str = "", **options: Any) -> EndpointDecorator: ...
```

The generator overload comes first, because a generator function also matches the second one. The real `GET` lists its options explicitly instead of taking `**options: Any`, so a misspelt option is a type error.

### 2. An injected `request` parameter with a default

Written as `*, request: Request = INJECTED`, the parameter is optional for type checkers, so callers are never asked for it. It is hidden from `help()` and `inspect.signature`, but IDEs still list it; `ParamSpec` cannot remove a keyword-only parameter. Passing it explicitly raises a `TypeError`.

### 3. Bodies that match their return type

- **Generators:** `response.parse(tp: type[T]) -> T` returns the declared type. For forms that `type[T]` does not accept, such as `Optional[Pet]`, an overload returns `Any`. Strict mypy rejects returning `Any` directly, so assign it first: `pet: Optional[Pet] = response.parse(Optional[Pet])`. `TypeForm` (PEP 747) should remove this step once type checkers support it.
- **Services:** declaring `client: "PetStore"` in the class body gives `self.client` its precise type, so misspelt attributes are errors. The base class declares `client: Any`. With `client: Client` or a read-only property there, pyright rejects the author’s annotation. Without the annotation, `self.client` is not checked.
- **Markers:** `Form = Annotated[T, FormParam()]` is a generic alias, so `Form[str]` reads as `str` to a type checker.
- **Generic services:** `self` is typed as `Crud[T]`, so `api.pets.get(1)` is seen as `Optional[Pet]`. Both type checkers carry `T` through the decorator.

### 4. Empty bodies under mypy

mypy reports `[empty-body]` for a method whose body is empty but whose return type is not `None`. The documentation recommends a per-module setting for client modules:

```ini
[mypy-myapi.client]
disable_error_code = empty-body
```

A mypy plugin, as ahttp-client ships, waits until users ask for it.

### Stream types

- `Stream[T]` is a concrete generic class: an `Iterator[T]` that is also a context manager with `close()`.
- `Lines` is a subclass of `Stream[str]`, which makes it distinct at run time and correct for type checkers.
- `ByteStream` and `TextStream` are aliases of `io.BufferedReader` and `io.TextIOWrapper`.

## Testing

### Tools for authors

The `wirecall.testing` module serves both the library’s own tests and those of clients written with it.

**`MockTransport`** replays canned responses and records requests. It tests a client without a network.

```python
mock = MockTransport()
mock.on("GET", "/v2/pet/1", json={"id": 1, "name": "Rex", "photoUrls": []})

api = PetStore("https://petstore.swagger.io/v2", transport=mock)
assert api.pets.get(1).name == "Rex"
assert mock.requests[0].method == "GET"
```

`on()` also accepts `status`, `headers` and `content`, or, as its third argument, a `MockResponse`, an exception to raise, a function of the request, or a list of these to give in turn. `content` may be a list of pieces, which arrive one by one, to test streams and broken connections. A request that matches nothing fails the test with the list of registered routes.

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

**`fake_clock()`** replaces the clock that the library uses for retries, `Retry-After` and deadlines, so those tests do not wait. `response.wait()` follows it too. The fake clock does not affect socket timeouts or a `time.sleep()` in author code.

### How the library is tested

| Layer | Covers | Runs |
| --- | --- | --- |
| `MockTransport` | Parameters, converters, errors, auth, retries, redirect rules, generators | Always; most of the tests |
| `ScriptServer` | `HttpxTransport` on a real connection: prompt streaming, chunked uploads, decompression, timeouts, broken connections, TLS, no secrets in backend logs | Always |
| A real API | The complete Petstore client, against a local container | Nightly and before a release, with `tools/check.py --petstore`; skipped without Podman or Docker |
| mypy and pyright | Sample clients that must pass in strict mode, and wrong ones that must fail | Always |

- **No internet.** The normal test run uses only the local machine. The public Petstore is shared and changes without notice, so it is not used.
- **Events, not sleeps.** Tests synchronize client and server with events, as above, so they are fast and do not fail at random.
- **Free ports.** Servers listen on port 0 and let the system choose, so tests can run in parallel.
- **Two servers are two origins**, because the port is part of the origin. This tests the rules on credentials and `resend_body_to` with real redirects.
- **TLS** tests use a temporary certificate authority, such as the one from the `trustme` package, and include client certificates.
- **One suite for every transport.** The rules in Requests, responses and transport are written as a reusable suite, which every transport must pass. `MockTransport` runs the parts that apply to it, so that it cannot drift from real behaviour.

## Documentation

The source is the reference: the API pages are generated from docstrings and type hints with Sphinx. The setup is adapted from the kp-sync project. The main difference is that signatures show their types, and each type links to its definition.

### Docstrings

Every module, class, function and method has a docstring, in Google style and following PEP 257. How much it says depends on who reads it:

| Code | Docstring |
| --- | --- |
| Module | What it is for and what belongs in it; for internal modules, also how it fits into the pipeline |
| Public class | Its purpose, constructor arguments, public attributes, and whether it can be shared between threads or must be closed |
| Public function or method | A summary line; then, where they apply, `Args`, `Returns` or `Yields`, `Raises`, side effects such as I/O or closing a connection, and a short example if the use is not obvious |
| Internal function, method or class | At least a summary line; more when there is a constraint that the code does not show |
| Override, property or special method | One line, or inherited if the contract is the same |
| Public constant or type alias | A docstring directly below it, such as for `UNSET`, `INJECTED` and `Form` |

- The type hints hold the types. `Args` and `Returns` describe meaning, units, defaults and limits, and do not repeat the type.
- Docstrings say what the signature cannot: what `None` means, which errors a caller should expect, who closes a stream. Text that only repeats the name is not enough for a public function.
- `Raises` lists the exceptions that a caller can act on, not every possible one.
- Constructor arguments are described in the class docstring, not in `__init__`.
- Tests need no docstrings if their names are clear.

```python
def wait(self, default: float = 1) -> None:
    """Sleep for as long as the server asked in ``Retry-After``.

    Args:
        default: Seconds to sleep if the response has no such header.

    Raises:
        DeadlineExceeded: The wait is longer than the time left. Raised at
            once, without sleeping.
    """
```

Clients written with the library are documented in the same way. A docstring alone makes a method a stub, so it replaces the `...`:

```python
@GET("/{pet_id}", none_on=404)
def get(self, pet_id: int) -> Optional[Pet]:
    """Return a pet, or ``None`` if it does not exist.

    Args:
        pet_id: The number that the store gave the pet.
    """
```

### Signatures with linked types

Functions and methods are shown with the types of their parameters and result. Types of the library link to their entry in the reference, and standard library types to docs.python.org. Names are short: `Response`, not `wirecall._messages.Response`. A type without a documented target, such as a type variable, is shown as plain text.

A prototype with Sphinx 8 built without warnings, with and without a network, using these settings (all but `module_reference`, which comes from kp-sync):

```python
extensions = ["sphinx.ext.autodoc", "sphinx.ext.napoleon", "sphinx.ext.viewcode",
              "sphinx.ext.intersphinx", "marker_types", "module_reference"]
nitpicky = True
autodoc_typehints = "signature"
autodoc_typehints_format = "short"
autodoc_preserve_defaults = True            # show INJECTED, not its value
python_use_unqualified_type_names = True
python_maximum_signature_line_length = 88   # one parameter per line if longer
intersphinx_mapping = {"python": ("https://docs.python.org/3", "_inventories/python.inv")}
nitpick_ignore_regex = [   # type variables, and packages without an inventory
    (r"py:.*", r"(cattrs|pydantic)\..*"),
    (r"py:(class|obj)", r"(.*\.)?(C|P|R|S|T|ServiceT|ClientT|P\.args|P\.kwargs)"),
]
```

It also showed what settings alone do not solve:

- **Standard library links offline.** Sphinx normally downloads the list of link targets. A copy, `docs/_inventories/python.inv`, is kept in the repository and refreshed by hand, so a build needs no network.
- **Markers.** To Sphinx, `Form[str]` is `Annotated[str, FormParam()]`, shown in full or even as a memory address. A small extension, `docs/_ext/marker_types.py`, shows `Form[str]` again and links both `Form` and `str`. Options of a marker are left out, and `PathParam` is shown as the plain type.
- **Overloads.** `automodule` on the package misses the overloads of re-exported classes, so public classes are listed with `autoclass`. `EndpointDecorator.__call__` also needs an implementation after its overloads, or their types do not link.
- **Generators.** Their result type is shown, because the decorator corrects the annotations (see Core concepts).

### Pages and tools

- **Pages:** getting started, guides (parameters, results and streams, generators, authentication, retries and errors, testing a client), public API, extension points, internal reference, contributing. Each API is marked as stable, provisional or internal; `ParamMarker` and `Reader` start as provisional. The internal reference finds modules by itself through `module_reference.py`, so a new module cannot be forgotten.
- **Look:** the `classic` theme with the responsive stylesheet of kp-sync. Long names wrap, and the sidebar scrolls on its own.
- **Commands:** `python tools/docs.py build` makes a fresh build that fails on any warning, including a broken type link; `--output PATH` chooses the folder. `python tools/docs.py serve --port 8000` shows it on `127.0.0.1` only.
- **No side effects:** importing the package or building the documentation opens no connection and reads no credentials.
- **Dependencies:** Sphinx (`>=8,<9`) is in the optional `docs` extra. Generated HTML is not committed. The source distribution contains everything needed to build it.
- kp-sync’s generated command reference is left out, because the library has no command line.

### Checks

CI fails if:

- a docstring is missing from public code or an argument is left out of `Args`, checked by ruff’s `D` rules with the Google convention (`D107`, for `__init__`, is off). Docstrings of internal code are checked in review.
- the strict build gives a warning, or does not work without a network
- a test of the generated HTML fails. It checks that `Form[str]`, an overload, a generator endpoint, and links to a library type and a standard library type appear as described above.
- an example in the guides fails. They run against `MockTransport`.

## Decisions

| Question | Decision | Reason |
| --- | --- | --- |
| Package name | `wirecall` | Typed HTTP calls in general, not only REST or stubs. Unregistered on PyPI on Dec 19, 2026. |
| Class names | No prefix, except `WirecallError` | The module name already qualifies them |
| Headers sent to another origin | A short list of safe ones | A key can be in a header with any name |
| Redirects that resend a body to another origin | Error, unless listed in `resend_body_to` | The server chooses the destination, so the author must approve it |
| Tests that need a server | A scripted local server; no internet | Repeatable, and able to misbehave on purpose |
| Cookies | Off by default | The jar is shared by all copies of a client |
| Minimum Python | 3.11 | Required by httpx2 |
| First backend | `httpx2`, hidden behind `Transport` | Actively released, thread-safe, sync and async; hidden because the httpx project has split and may change again |
| When checks run | At service class creation, then at client class creation | Whole classes are checked, with type variables and hooks known |
| New parameter kinds and return types | `ParamMarker` and `Reader` | The core stays small |
| List query style | Repeated keys, with `QueryParam(style="csv")` | Both are common; the choice belongs to the parameter |
| What goes into the body | Decided by type, not by HTTP method | One rule for every verb |
| POST with only simple parameters | Query string | Predictable; `Form[...]` is explicit |
| Markers | `Form[str]`, with `FormParam(...)` for options | Short in the common case |
| Body modes | Stub and generator; no hooks | Plain methods and generators cover them, and stray bodies become errors |
| Extra query parameters through `**kwargs` | No | They would hide misspelt arguments |
| Classes that are not dataclasses | Converted through their annotated attributes, if `__init__` matches | Existing classes work without hooks, and nothing is guessed |
| `Decimal` in JSON | String; `decimal_as_number=True` | Exact by default |
| Type coercion | Off; `coerce=True` | Keeps unions predictable |
| Per-call overrides | `with_options()`, no `_timeout` | Keeps signatures clean |
| HEAD default | `Headers` | `None` would discard the only useful content |
| `Lines` type | Concrete subclass of `Stream[str]` | Works at run time and for type checkers |
| NDJSON media type | Not checked | Servers mislabel it |
| Other HTTP methods | `HTTP()` and `verb()` in version 1; WebDAV as a separate package | Cheap in the core, while XML and multi-status handling are not |
| Repeated CRUD endpoints | Generic services | Declared once per API |
| 404 for a missing object | `HTTPError`, or `None` with `none_on=404` | The common case needs no generator, but nothing is hidden by default |
| Retrying a POST | `idempotency_key=True`; `unsafe=True` as a last resort | A key lets the server discard duplicates |
| Limit on a whole call | `deadline`, off by default | Timeouts alone do not bound retries |
| Retries | Off by default | Opting in is one argument; hidden retries surprise |
| Retrying a failed connection | Any method, if nothing was sent in that attempt | A redirect can fail after a POST has taken effect |
| `retry=None` on an endpoint | Wins over `with_options()` | The author knows that the endpoint must not be repeated |
| Body in error messages | Left out; `error_body_chars` adds it | Messages end up in logs |
| `None` in a model field or an embedded body parameter | Omitted only if it is the default | Otherwise leaving it out changes the meaning |
| `.` and `..` in path values | Always an error, even when encoded | Some servers decode before they normalize |
| Size limits | `max_line_length` of 10 MiB; no default `max_response_size` | A cap on whole bodies would break legitimate large downloads |
| One unmarked and one marked body | Import-time error | Adding a parameter must not silently change the body’s shape |
| 3xx in a generator | `parse()` rejects it | An unhandled redirect is not a result |
| Documentation | Sphinx, from Google-style docstrings; strict and offline builds | One source for code and reference; broken links are caught |
| Types in the documentation | In the signature, linked, not repeated in the text | The type hints are the single source of truth |
| Type of `Service.client` | `Any`, narrowed by the author | The only tested form that lets authors narrow it with an annotation under strict pyright |
| Yields per generator | Unlimited | Polling, fallback and resending need it |

## Implementation status

All four milestones are implemented. Version 0.1.0 contains them, and 0.1.1 is the first one on PyPI. GitHub Actions runs the checks on every push and the Petstore tests every night. A version tag runs them all and then publishes to PyPI. Read the Docs publishes the documentation of `main`. `tools/check.py` runs the same checks locally.

- **Generator mode is kept.** The comparison and its reasons are in `design/generators.md`. It is open to review.
- **Plans** are kept per client class, under the declaration, the service class and the full path prefix, because one service can be attached in two places.
- **A generator endpoint without a `request` parameter** is rejected at import time, because it could not yield anything.
- **The Petstore example** follows version 3 of the API, the one in the container. It differs from the version 2 API in Target usage: renaming sends a query instead of a form, and an image is uploaded as a raw body. The server also answers `createWithList` with a list, although its specification promises one user.
- **Still provisional:** `ParamMarker` and `Reader`, until an add-on outside the library uses them.

## Scope and roadmap

### Version 1

Everything above, released in steps. The milestones put the riskiest assumptions first:

1. **Typing and pipeline prototype.** Own message types, `HttpxTransport`, the plan with its markers and readers, `MockTransport`, `ScriptServer`, the first transport tests, one stub, one generator with two yields, one generic service and one `Stream`. mypy and pyright in strict mode run in CI, and so do the docstring checks and the strict documentation build, so that docstrings are written with the code. Three real cases (polling, a fallback and an edited request) are written both as generators and as plain methods. If `parse()` fails type checking, or the generators are no clearer, generator mode is redesigned before anything else is built.
2. **Release 0.1: mapping.** Parameters, forms, custom verbs, service path parameters, return types, the built-in converter with its hooks, import-time checks, errors, redaction, same-origin rules, bearer, API key and basic auth, and `client.request()`.
3. **Release 0.2: production features.** Retries with idempotency keys, `RefreshingAuth`, deadlines and size limits, file uploads, connection settings and logging.
4. **Release 1.0.** Pydantic and cattrs adapters, the complete guides, and the complete Petstore client as an example and integration test.

CI runs every layer except the real API on each supported Python version.

### Later

| Feature | Shape it could take | Order |
| --- | --- | --- |
| Pagination | An add-on reader: a `Paginated[Model]` return type that iterates over items across pages, driven by a strategy: next link, cursor or page number | 1.x |
| Async | An `AsyncClient`, async readers, an async driver and a transport over `httpx2.AsyncClient`; `async def` stubs detected like sync ones. An async generator cannot return a value, so generator mode needs its own design. | 1.x |
| Server-sent events | An add-on reader: `Stream[Event]`, with `Event[Model]` for JSON payloads | 1.x |
| Typed error bodies | `error_model = ApiError` on the client, available as `error.body`, and a type per status on an endpoint: `errors={409: ConflictBody}` | 1.x |
| Standard error format | Parse `application/problem+json` (RFC 9457) into fields of `HTTPError` | 1.x |
| Bound service paths | `api.users(5).orders`, where the service keeps `user_id` for all its endpoints | 1.x |
| Waiters | A reusable polling helper: call until a condition holds, with an interval and a deadline | Later |
| Example responses | Examples declared on an endpoint, which `MockTransport` returns without setup | Later |
| Query models | A dataclass marked `Query[...]` expands into parameters | 1.x |
| XML and other formats | Add-on markers and readers for typed XML bodies and results | Later |
| WebDAV | A separate package: the WebDAV verbs, XML models and a `207 Multi-Status` result type | Later |
| Rate limiting | A client-side limiter shared by all endpoints | Later |
| OAuth2 grants | `Auth` classes for client credentials and authorization code | Later |
| Middleware | Composable client-level hooks; until then, override `Client.send()` or wrap a `Transport` | Later |
| OpenAPI | Generate service classes and models from a spec. In the other direction, derive a spec, documentation and a mock server that checks requests from the parsed endpoints | Later |
