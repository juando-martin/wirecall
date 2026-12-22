# Example responses and bound service paths

Dec 22, 2026 · proposal, for 0.8.0; items 4 and 5 of the [roadmap](roadmap.md)

Two features that make clients easier to use and to test, without touching the core that sends:

1. [Example responses](#example-responses): an endpoint carries example responses, and
   `MockTransport` returns them without setup. The generator takes them from the definition.
   Implemented; see [testing](../implemented/testing.md#tools-for-authors).
2. [Bound service paths](#bound-service-paths): `api.users(5).orders.list_all()`, where a service
   keeps the values of the placeholders in its path for all the endpoints below it.
   Implemented; see [endpoints](../implemented/endpoints.md#bound-values).

They share one thing: the key of an endpoint is its method and its path with placeholders, such
as `GET /users/{user_id}/orders`, the same as `request.endpoint` gives and as OpenAPI uses. They
are built one after the other, each on its own branch.

## Example responses

Today a test sets up every response it needs:

```python
mock = MockTransport().on("GET", "/pet/1", json={"id": 1, "name": "Rex", "photoUrls": []})
```

The URL must be written out, with its values, and a test of code that calls ten endpoints sets up
ten routes. An OpenAPI definition often has examples for its responses, which nothing uses.

### The API

An endpoint option, `examples`, maps statuses to bodies as they travel, after the converter:

```python
class Pets(Service, path="/pet"):
    @GET("/{pet_id}", examples={
        200: {"id": 1, "name": "Rex", "photoUrls": []},
        404: MockResponse(404, json={"title": "Not found"},
                          headers={"Content-Type": "application/problem+json"}),
    })
    def get(self, pet_id: int) -> Pet: ...
```

```python
mock = MockTransport(examples=True)
api = PetStore(transport=mock)
assert api.pets.get(7).name == "Rex"          # no route set up: the 200 example
mock.use_example(api.pets.get, 404)           # every later call of it gets the 404 one
```

- **Examples are opt-in.** `MockTransport()` uses none, as today, so declaring an example never
  makes an existing test pass where a request used to fail it. `examples=True` uses those of
  the decorators.
- A value is JSON data (a `dict`, a `list`, a `str`, a number, a `bool` or `None`), sent with
  `Content-Type: application/json`; `None` is sent as `null`. A `MockResponse` is for anything
  else: another media type,
  raw `bytes`, headers, pieces of a stream. `MockResponse` moves from `wirecall.testing` to
  `wirecall`, and stays importable from `wirecall.testing`, so that a client does not import the
  testing module.
- Keys are statuses from 100 to 599. A `MockResponse` must have the status of its key.
- `MockTransport(examples=...)` also takes a mapping by endpoint key, used before the decorators,
  for clients that the author cannot change and for generated ones:

```python
from petstore.examples import EXAMPLES      # written by the generator
mock = MockTransport(examples=EXAMPLES)     # {"GET /pet/{pet_id}": {200: {...}}, ...}
```

- `mock.use_example(endpoint, status)` picks the example that later calls of an endpoint get.
  `endpoint` is a key, or an endpoint of an instance (`api.pets.get`), which knows the paths of
  the services around it. An endpoint of a class (`Pets.get`) does not, since a class may be
  attached in several places, so it is a `TypeError`. With an endpoint, an unknown status is a
  `KeyError` at once. With a key, the transport has not seen the decorator yet, so the first
  request of that endpoint fails the test instead.
- `AsyncMockTransport` takes the same.

### Rules

- **Which answer a request gets**, in this order: a route of `on()` that fits; the example that
  `use_example()` picked; the lowest 2xx example, first from `examples=` of the transport, then
  from the decorator. Otherwise the request fails the test, as today, and the message also says
  which endpoint it came from and that it has no example.
- **Only the first request of a call** gets an example. The next pages of a paginated result and
  the requests of a redirect copy `request.endpoint`, but get only routes; otherwise a page with
  a link to the next one would be answered with itself for ever. A retry is the same request,
  so it gets the same example; an example of a 503 is retried until the attempts run out.
- **The endpoint of a request** is `request.endpoint`. Requests of `client.request()` have none,
  so they get only routes.
- **Bodies are data, not models.** An example is what the server sends, so it shows the names on
  the wire (`photoUrls`), and the client reads it with its converter, as a real response. A model
  instance as an example would need the converter in the mock, and could not show a wrong body.
- **Examples are not checked when the class is created.** Definitions often have examples that do
  not fit their own schemas, and a generated client must import anyway. A wrong example fails
  the test that uses it, when the client reads it. `wirecall.testing.check_examples(PetStore,
  examples=None)` converts every 2xx JSON example, of the decorators and of the mapping, to the
  data type of the endpoint's result, and every other one to its error model if there is one. It
  raises with a list of those that fail. Endpoints whose result it cannot judge without running
  them are listed as skipped: generators, streams, `Response`, and examples that are not JSON. An
  author calls it in one test.
- **Sending ignores `examples`.** It changes nothing for a real transport. The option is only
  checked: keys, statuses, and values that are JSON data or a `MockResponse`.
- **HEAD** gets the headers of the example and no body, as with routes.
- **Paginated endpoints** get the example as one page, usually without a link to a next one.

### Generated clients

- The generator writes `examples.py`, if the definition has examples for any response: one
  `EXAMPLES` dictionary, by endpoint key, then by status. It imports nothing but `MockResponse`,
  and `client.py` does not import it, so a program that does not test never loads it.
- **Keys are those of the generated endpoints,** not of the definition: the method and the whole
  path with the names of the Python parameters, `GET /bookings/{booking_id}` for the definition's
  `/bookings/{bookingId}`, since that is what `request.endpoint.path` gives.
- Per operation and status: the example of the media type that the generated endpoint reads,
  which the generator has already chosen; examples of the other media types are skipped. The
  `example` of that media type, or else the first of its `examples`. A `$ref` to
  `components/examples` is followed; an `externalValue` is skipped with a note. Examples on
  schemas are not used: they describe one field, not a body.
- An example larger than 64 KiB as JSON is skipped with a note, so the file stays quick to load.
  So is one nested more than 50 levels deep: each level is a bracket in the code, and Python
  reads only so many.
  Examples are copied as they are, and the command says so when it writes the file: a
  definition may hold sample data that should not be in a repository.
- Status ranges (`2XX`) and `default` have no status to answer with, so they are skipped.
- Two endpoints with one key get no examples, with a note: the two methods of an operation that
  answers with events or without, and operations whose paths differ only by a fixed query, such
  as `/responses/compact?beta=true` beside `/responses/compact` in OpenAI's definition. A mock
  could not tell which of their examples to give.
- JSON media types (`application/json` and `+json`) give data. Others give a `MockResponse` with
  that media type, and a text body if the example is a string; anything else is skipped with a
  note.
- YAML turns some values into Python objects, such as dates. They are written back as the text
  of the definition (ISO 8601). A value that has no JSON form is skipped with a note.
- The order is that of the definition, and the files stay the same for the same input.
- `examples = false` in the configuration writes no `examples.py`. A generated `examples.py` that is
  no longer needed is removed, as other generated files are, and `--check` reports it.

### Left out

- Answers made up from the schemas, as Prism does. That needs a generator of data, and the
  examples of the author are what a test wants to show.
- Several examples per status, chosen by name. One per status is enough to start; the key leaves
  room for it.
- Examples that depend on the request, such as the `pet_id` of the URL. A route with a function
  does that today.

## Bound service paths

Today a placeholder in a service path is a parameter of every endpoint below it:

```python
class Orders(Service, path="/users/{user_id}/orders"):
    @GET()
    def list_all(self, user_id: int) -> List[Order]: ...

    @GET("/{order_id}")
    def get(self, user_id: int, order_id: int) -> Order: ...

api.orders.get(5, 12)
```

### The API

A service declares the placeholders of its own path as annotations of the class, and is called
to bind them:

```python
class Orders(Service, path="/orders"):
    @GET()
    def list_all(self) -> List[Order]: ...

    @GET("/{order_id}")
    def get(self, order_id: int) -> Order: ...

class User(Service, path="/users/{user_id}"):
    user_id: int
    orders = service(Orders)

    @GET()
    def get(self) -> UserModel: ...

class Api(Client):
    users = service(User)

api.users(5).orders.get(12)        # GET /users/5/orders/12
user = api.users(5)
user.get(); user.orders.list_all()
assert user.user_id == 5
```

- `BaseService.__call__(self, *args: Any, **kwargs: Any) -> Self` returns a new instance of the
  service with the values bound. Positional values follow the order of the placeholders in the
  path. A type checker therefore knows the result, `User`, and all below it; only the values of
  the call are not checked statically. An author who wants that writes a `__call__` with typed
  parameters that calls `super().__call__(...)`.
- A bound value is an attribute of the instance: `user.user_id`.
- `Annotated[str, PathParam(multi=True)]` works as an annotation, as on a parameter.

### Rules

- **Which annotations bind.** Only those whose name is a placeholder of the service's own path,
  declared on the class or on a base below the library's own classes. Annotations of
  `BaseService` and `Client`, such as `headers`, never bind, so `/{headers}` with an endpoint
  parameter keeps working. A bound name must not start with `_`.
- **A placeholder is filled** by the parameter of the endpoint with its name, as today, or by the
  value bound to the nearest service whose own path has it. Every placeholder needs one of the
  two, checked when the client class is created, as today.
- **Both is an error** when the class is created: an endpoint with a parameter that fills
  `user_id` below a service that binds `user_id`. A parameter fills a placeholder by its name or
  by `PathParam("user_id")`, so the check looks at the placeholder, not at the Python name.
  Neither may win in silence.
- **The checks at both stages know the bindings.** When the service class is created, its own
  placeholders that it binds need no parameter; when the client class is created, those of the
  services around it. The plans keep the whole path with its placeholders.
- **One name, one placeholder.** A name may appear once in the whole path, as today, so
  `/orgs/{id}` above `/repos/{id}` stays an error, and a binding never has to choose.
- **All at once.** A call binds every placeholder that the service binds; a missing or an extra
  value is a `TypeError`. Binding a service whose own placeholders are bound again is a
  `TypeError`: `api.users(5)(6)` is a mistake. Values that a service got from the services above
  it do not count: `api.users(5).orders(12)` binds `order_id` of `Orders`.
- **Values are checked at the binding**, with the converter of the client and the rules of path
  values: an empty value or `..` is a `ValueError` there, not on a later call. The text is made
  once, there, and is what every call sends; a mutable value changed later does not change it.
- **Bound attributes are read-only.** `user.user_id = 6` is an `AttributeError`, so the attribute
  and the text sent never disagree. It gives the value as it was given. Each instance has its
  own values; a child gets a copy of those above it and adds its own.
- **An unbound service** whose endpoints need a bound value raises a `TypeError` when one of them
  is called: `User.get() needs a value for user_id; call api.users(user_id) first`.
  `api.users.get()` passes a type checker; nothing can tell the two apart statically without a
  second class.
- **Below a bound service**, every service is bound too: `service.__get__` passes the values
  down. A bound instance is never changed, so it can be shared between threads and tasks.
  Services below it are cached on it, as on any instance. `api.users(5)` itself is a new object
  each time, and not cached, so a loop over a million users does not keep a million services.
- **`with_options()`** gives a client without cached services, as today; a service bound to the
  old client keeps the old client. `api.with_options(timeout=3).users(5)` is the way.
- **`request.endpoint.path`** keeps the placeholders, `/users/{user_id}/orders`, so metrics,
  middleware and examples group the calls of all users together.
- **A client cannot bind**: its path is empty. `api(5)` is a `TypeError`. A service whose path has
  no placeholders it binds says so when it is called.
- **Names.** A bound name must not be an endpoint, an attached service, another attribute with a
  value, or a reserved name of the service. `client` never binds instead, because services annotate
  it with the type of their client. Its annotation is checked as a path parameter: a type that has no text form is an
  error when the client class is created.
- **The two forms.** `assert_same_api()` compares the bound names and their types too.
- **Everything that takes an endpoint** takes one of a bound service: `build_request`,
  `wait_until`, `endpoint_of` (which gives the path with placeholders) and `use_example`.

### Compatibility

- Services with placeholders and no annotations work as before.
- A service that already has an annotation with the name of a placeholder of its own path, and
  endpoints with that parameter, becomes an error. That is unlikely, and is listed in CHANGES.
- The generator writes no bound services. Generated services follow the tags of the definition,
  and their endpoints keep the placeholders as parameters; grouping them by resource would change
  every generated client. A later option could.

### Left out

- Binding on a client, such as a tenant in the base URL. `base_url` and `with_options()` do it.
- Indexing, as `api.users[5]`. A call reads better with names (`api.repos(owner="a", repo="b")`)
  and the type checker sees `__call__` as easily.
- A bound value used anywhere but the path, such as a header. A service has `headers` for fixed
  ones.

## Tests

Example responses:

- Without `examples=`, a request of an endpoint with examples still fails the test.
- A route of `on()` wins over an example; `use_example()` wins over the default one; the
  transport's `examples=` over the decorator's; the lowest 2xx is the default.
- A JSON `None` example sends `null`.
- The next page of a paginated example and a redirect get no example.
- A JSON example is read with the client's converter (wire names), in both forms.
- A `MockResponse` example with another media type, with a problem body that maps to its error
  class, and with pieces for a stream.
- A request without an example fails with the endpoint named.
- `client.request()` gets no example; a retry gets the same one.
- HEAD gets no body. A paginated endpoint gets one page.
- `use_example()` with an endpoint from an instance, from a bound service and as a key; one from a
  class is a `TypeError`; an unknown status raises at once, or at the first request for a key.
- Wrong `examples` options: a status out of range, a `MockResponse` with another status, a value
  that is not JSON data.
- `check_examples()` lists an example that does not fit its result type and one that does not
  fit its error model, lists generators and streams as skipped, takes a mapping, and passes on
  good ones.
- The generator: keys with renamed placeholders and service paths, `example`, `examples`, `$ref`,
  `externalValue`, `2XX` and `default` skipped, only the media type that the endpoint reads, a
  text media type, a YAML date, an example over the size limit, `examples = false`, a stale
  `examples.py` removed, no `examples.py` without examples, the same files twice, and the
  Petstore and GitHub definitions imported with their examples, each key matching an endpoint.

Bound service paths:

- `api.users(5).orders.get(12)` sends `/users/5/orders/12`, sync and async; by position and by
  name; two placeholders in one path; placeholders on two levels.
- A placeholder filled by a parameter, as before, beside a bound one in another service.
- `api.users(5).orders(12).items.list_all()`, where both services bind.
- A bound attribute cannot be set; a mutable value changed after binding does not change the
  path.
- `/{headers}` with an endpoint parameter still works; a bound name with `_` is an error.
- A parameter and a binding for one name is an error when the class is created, also when the
  parameter has another name and `PathParam("user_id")`.
- Missing, extra and repeated values; binding a bound service; binding a client.
- An empty value and `..` raise at the binding; `PathParam(multi=True)` keeps slashes.
- An unbound service raises when an endpoint that needs a value is called, and works for
  endpoints that do not.
- Services below a bound one are cached on it, and are not shared between `api.users(5)` and
  `api.users(6)`; two threads bind at once.
- `request.endpoint.path` keeps the placeholders; `build_request`, `wait_until` and
  `endpoint_of` take endpoints of a bound service.
- A bound name that is a reserved name, an endpoint or a service is an error; a type without a
  text form is an error.
- `assert_same_api()` finds a binding that differs between the two forms.
- A generic service with a bound placeholder, filled in by a subclass.

## Review

Terra (GPT-6.1) reviewed this proposal on Dec 22, 2026, and found 12 problems, all taken:
examples became opt-in; later pages and redirects get none; `use_example()` takes no endpoint
of a class; `None` is JSON `null`; `check_examples()` takes the mapping and skips what it cannot
judge; generated keys follow the generated paths, the chosen media type, a size limit and the
removal of a stale file; bindings of a child are told from those above it; both stages of
checks know the bindings; annotations of the library never bind; one name per path; conflicts
are found by placeholder; bound attributes are read-only. It found one service class with a
runtime check for unbound use a reasonable trade.
