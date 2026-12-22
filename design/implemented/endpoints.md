# Clients, services and endpoints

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

These public building blocks cover most of the API. `AsyncClient` and `AsyncService` are their async forms; see [Async clients](async.md). The URL of a call is `base_url + service paths + endpoint path`, where the service paths run from the outermost service to the innermost. Parts are joined with exactly one `/`. An empty path adds nothing, so `@GET()` on `/pet` calls `/pet`, while `@GET("/")` calls `/pet/`.

| Name | Kind | Role |
| --- | --- | --- |
| `Client` | Base class | Owns the transport, `base_url`, `timeout`, default headers, `auth`, `retry` and the `converter`. It is a context manager that closes the transport it created. It is also a `Service` with an empty path, so endpoints can be declared on it directly. |
| `Service` | Base class | Groups endpoints under a path: `class Pets(Service, path="/pet")`. An instance is bound to one client, available as `self.client`. |
| `service(cls)` | Descriptor | Attaches a service to a client or to another service. It is created on first access and cached per instance. It is typed so that `api.pets` is a `Pets` to a type checker. Nesting concatenates paths: `api.stores.orders` → `/store/order`. |
| `GET`, `POST`, `PUT`, `PATCH`, `DELETE`, `HEAD`, `OPTIONS` | Decorator factories | `@GET(path="", **options)` turns a method into an endpoint. The parentheses are required: a bare `@GET` raises a `TypeError` that says so. |
| `HTTP(method, path="", **options)`, `verb(method, ...)` | Decorator factory, and a maker of them | Endpoints with any other method; see [Other HTTP methods](#other-http-methods). |

Decorator options, each overriding the client’s value for that endpoint only:

- `headers`: fixed headers added to every call
- `query`: fixed query parameters, such as `{"format": "json"}`
- `json`: fixed keys of the JSON object in the body, such as `{"stream": True}` (see [Fixed keys](server-sent-events.md#fixed-keys-in-a-json-body))
- `pagination`: how the pages of a list are linked, for endpoints returning `Paginated[T]` (see [Pagination](pagination.md))
- `timeout`: seconds, or a `(connect, read)` tuple
- `deadline`: seconds allowed for the whole call (see [Timeout and deadline](errors-and-settings.md#timeout-and-deadline))
- `retry`: a `Retry` policy, or `None` to turn retries off; `with_options()` cannot turn them back on
- `request_rate_limit`: one `RateLimit` or several, which count besides those of the service and the client; `None` for endpoints that no limit covers (see [Rate limiting](rate-limiting.md))
- `auth`: an `Auth` object, or `None` for endpoints such as login that must not send credentials
- `raise_for_status`: `False` is allowed only on endpoints returning `Response`
- `stream`: `True` streams the body of an endpoint returning `Response`
- `chunk_size`: maximum size of the pieces of `Stream[bytes]` and `Stream[str]` (default 8192); unrelated to HTTP chunked encoding
- `follow_redirects`: `False` returns the 3xx response itself; allowed only on endpoints returning `Response`, `Headers` or `None`, and on generators
- `resend_body_to`: other origins to which a redirect may resend the body (see [Origins and redirects](sending.md#origins-and-redirects))
- `none_on`: a status or set of statuses read as `None`, such as `none_on=404` (see [Rules shared by all rows](results.md#rules-shared-by-all-rows))
- `stub`: `True` declares the method a stub whatever its body looks like
- `idempotent`: whether the request may be retried automatically; the default depends on the method (see [Retries](sending.md#retries))
- `idempotency_key`: `True`, or a header name, to send a unique key that makes a POST safe to retry (see [Retries](sending.md#retries))
- `examples`: example responses by status, for tests; sending ignores them (see [Testing](testing.md#tools-for-authors))

The decorator returns a real function that wraps the original with `functools.wraps`. Signature, docstring and `help()` are the author’s, with two changes that show callers what they can use: the injected `request` parameter is removed, and the return type of a generator is its result, such as `Optional[Pet]` instead of `Generator[Request, Response, Optional[Pet]]`. Both `__signature__` and `__annotations__` are changed, because Sphinx reads the second. `endpoint_of()` keeps the original. `endpoint_of(Pets.get)` returns the parsed endpoint for introspection and testing.

## Parameters in service paths

A service path may contain placeholders, which every endpoint of the service must supply:

```python
class Orders(Service, path="/users/{user_id}/orders"):
    @GET()
    def list_all(self, user_id: int) -> List[Order]: ...

    @GET("/{order_id}")
    def get(self, user_id: int, order_id: int) -> Order: ...
```

Placeholders of an enclosing service count too.

### Bound values

A service that annotates a placeholder of its own path keeps the value instead, for its endpoints and for the services below it:

```python
class Orders(Service, path="/orders"):
    @GET("/{order_id}")
    def get(self, order_id: int) -> Order: ...

class User(Service, path="/users/{user_id}"):
    user_id: int
    orders = service(Orders)

api.users(5).orders.get(12)        # GET /users/5/orders/12
```

- **What binds.** An annotation with the name of a placeholder of the service’s own path, in the class or a base outside the library. `client` never binds, because annotating it names the type of the client. The name cannot start with `_`, be one that the library uses, or have a value, a method or a service in the class. `PathParam(multi=True)` works as on a parameter.
- **One source for each placeholder.** It is a parameter or a bound value. Both, also through `PathParam("user_id")`, is an error when the class is created, so neither wins in silence.
- **The call** is `BaseService.__call__(*args: Any, **kwargs: Any) -> Self`, which binds all the placeholders of the service at once. Type checkers know the result and everything below it, but not the arguments, nor that a service still needs values. An author who wants typed arguments overrides `__call__` and calls `super().__call__(...)`.
- **Values are checked and encoded at the call**, with the converter of the client, so an empty value or `..` fails there. The text is kept, and changing a mutable value later does not change the path. `user.user_id` gives the value as it was given, and is read-only.
- **The result is a new instance**, which can be shared between threads. `__init__` runs for each one, after the values are set, so state such as a cache is never shared between two users. It also runs once for the unbound service, which has no values. The settings that were given to that one, such as a `timeout`, are copied, before `__init__`, so what that sets wins; other attributes are not copied. The services below are made anew and cached on it, so settings given to those of the unbound one do not count. The new instance itself is not cached.
- **Unbound use** is a `TypeError` on the call of the endpoint, which says what to do: `User.get() needs a value for user_id; call api.users(user_id) first`. In that text, `api` stands for the client.
- **`request.endpoint.path`** and `endpoint_of()` keep the placeholders, so metrics and examples group the calls of all users.
- **Left out:** binding on a client, whose path is empty; indexing, as `api.users[5]`; and bound values outside the path. The generator writes no bound services, because generated services follow the tags of the definition.

## When checks run

Mistakes surface at import time, in two stages:

1. **When the service class is created:** everything the class alone decides, such as body mode, the placeholders of its own path and the values it binds, conflicting markers and options that do not fit together. The decorator itself only records the method, so a service is always checked as a whole, after generic type variables are filled in.
2. **When the client class is created:** everything that depends on its converter or on where a service is attached, such as field names, whether a type can be converted, and placeholders of enclosing services, including the ones that a `PathParam` names. Hooks must be registered before that.

Stage 2 builds one plan for each endpoint, service class and client class, because one service can be attached to clients with different converters. A call looks up its plan by the endpoint function itself, together with the classes of the instance and its client, and never by name. `super().get(id)` in a subclass of a generic service therefore uses the subclass’s types, and still calls the parent’s endpoint when the subclass overrides `get`.

In this document, “import time” means one of these two stages.

A name that does not exist yet is tried again at stage 2, and only if it is still missing on the first call. A model may therefore be defined after the service that uses it. With postponed annotations (`from __future__ import annotations`), models and services must be defined at module level, because names local to a function cannot be resolved.

An endpoint on a class that is neither a `Service` nor a `Client` is never checked, so calling it raises a `TypeError`.

## Other HTTP methods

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

This is enough for cache purging, `QUERY` and WebDAV calls, whose bodies are [typed XML](xml.md). A complete WebDAV client is out of scope for the core and belongs in a separate package built on it; `examples/webdav.py` shows the start of one. Mind this:

- **`207 Multi-Status`.** It passes the status check even when individual items failed. A generator can inspect the response; a stub does not notice, so wrap it in a method that raises [`PartialError`](partial-failures.md).

## Generic services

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

## Names

- Library state lives under the private attribute `_wirecall`.
- Only the base exception, `WirecallError`, carries the library’s name. Other names have no prefix, since the module already qualifies them: `wirecall.NotFound`.
- These names are reserved on every service: `client`, `error_for_response`, `error_models`, `headers`, `timeout`, `deadline`, `retry` and `request_rate_limit`. `Client` adds `auth`, `base_url`, `close`, `converter`, `error_body_chars`, `errors`, `max_line_length`, `max_response_size`, `request`, `resend_body_to`, `send`, `transport` and `with_options`, and `AsyncClient` also `stream`.
- An endpoint or an attached service with a reserved name raises a `TypeError` at import. `auth = service(Auth)` is the likely case; `login` or `sessions` avoids it.
- `headers`, `timeout`, `deadline`, `retry`, `request_rate_limit` and `error_models` may be set as class attributes of a service or client, which is what the “class” columns under [Precedence](errors-and-settings.md#precedence) mean.
- An endpoint named `list` shadows the builtin inside its class, so a later `-> list[Pet]` in the same class fails. The documentation recommends `typing.List`, as above, or a name such as `list_all`.

## Per-call settings

`api.with_options(timeout=3)` returns a shallow copy of the client with other settings. It accepts `timeout`, `deadline`, `headers`, `retry` and `auth`, and it shares the original’s transport and the counts of its rate limits. Closing the copy does not close the transport. The copy starts with no cached services; otherwise `pets` would still belong to the original client and ignore the new settings. An endpoint declared with `retry=None` or `auth=None` keeps that opt-out.

```python
api.with_options(timeout=3, retry=None).pets.get(1)
```

Endpoints do not accept hidden parameters such as `_timeout`, which would pollute every signature.

## Undeclared endpoints

`client.request()` calls an endpoint nobody has declared yet, with the same auth, retries, errors and decoding:

```python
pets = api.request("GET", "/pet/findByStatus", query={"status": "sold"}, returns=List[Pet])
```

It accepts `query`, `headers`, `json`, `content`, `timeout`, `deadline` and `returns`. Without `returns` it reads the response like an endpoint with no annotation.

The path may also be an absolute URL, to follow a “next page” link from a response. Credentials are sent only if it has the same origin as `base_url` (see [Origins and redirects](sending.md#origins-and-redirects)). Any other path is appended to `base_url`, so a link such as `/v2/pet?page=2` would repeat the `/v2`. `response.resolve(link)` turns a link of any form into an absolute URL, relative to the URL of the response.

## One place for every send

Every request passes through `Client.send(request, *, stream) -> Response`, which covers auth, retries and redirects. [Middleware](middleware.md) is the way to add tracing, metrics or headers to it, written once for sync and async clients; `exchange()` observes each attempt. A subclass can also override `send()`, once per kind of client.

`request.endpoint` says which endpoint a request comes from, so metrics can be grouped by `Pets.get` or `/pet/{pet_id}` rather than by thousands of distinct URLs:

```python
class PetStore(Client):
    def send(self, request: Request, *, stream: bool) -> Response:
        name = request.endpoint.name if request.endpoint else "undeclared"
        with metrics.timer(name):
            return super().send(request, stream=stream)
```

## Building without sending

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
- **Readers.** A type brings its own reader through a class method `__reader__(cls, args)`, where `args` are its type arguments. `Paginated` and streams of `Event` are built in and do not use it, because a paginated result sends its requests by itself.
- **Streaming readers** use `response.iter_bytes()` or `response.iter_lines()` and return an object that owns the response. They work only in sync clients. Other readers work in both, because the body has been read before.
- **Types you do not control** use `Annotated[Feed, ReadWith(AtomReader())]` as the return annotation.
- `ReadContext` gives a reader the annotation, the converter, the request and the client, so a reader can send more requests.

There is no global registry: everything is reachable from the annotation. These interfaces are marked provisional until an add-on outside the core uses them.
