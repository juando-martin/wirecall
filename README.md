# wirecall

Typed, declarative HTTP clients for Python. You write the signatures of an API as
Python methods, and wirecall sends the requests and converts the answers.

```python
from dataclasses import dataclass
from typing import List, Optional

from wirecall import GET, POST, Client, Service, service


@dataclass
class Pet:
    id: int
    name: str
    status: Optional[str] = None


class Pets(Service, path="/pet"):
    @GET("/{pet_id}", none_on=404)
    def get(self, pet_id: int) -> Optional[Pet]:
        """Return a pet, or None if it does not exist."""
        ...

    @GET("/findByStatus")
    def find_by_status(self, status: List[str]) -> List[Pet]: ...

    @POST()
    def add(self, pet: Pet) -> Pet: ...


class PetStore(Client):
    pets = service(Pets)


with PetStore("https://petstore.example.com/v2", timeout=10) as api:
    print(api.pets.get(1))  # Pet(id=1, name='Rex', status=None)
```

`pet_id` goes into the path, `status` into the query string and `pet` into a JSON
body. The return type says how to read the response.

## Features

- **Real methods.** Editors and type checkers see your signatures. The library is
  checked with mypy and pyright.
- **Early errors.** A placeholder without a parameter, or a type that cannot be
  converted, is reported when the module is imported.
- **Your own models.** Dataclasses, annotated classes, `TypedDict` and pydantic
  models work as they are. There are adapters for clients built on pydantic or
  cattrs.
- **XML.** `Xml[Model]` reads and sends XML with dataclasses, namespaces included, and needs only
  the standard library.
- **Typed errors.** Errors have models, and problem details (RFC 9457) are read for you.
- **Middleware.** One class wraps every call, for tracing, metrics or headers, in sync and async
  clients alike.
- **Easy tests.** Endpoints can carry example responses, which `MockTransport` answers with.
- **Pagination.** Loop over a long list, and each page is requested when it is needed.
- **Streams and files.** Lines, JSON lines, server-sent events and bytes are available as they arrive.
  Uploads are not read into memory.
- **Retries, rate limits and deadlines.** Retries are off by default. When they are on, a
  request is repeated only if that is safe. A rate limit makes requests wait in place of being
  refused with 429, and a deadline can limit the whole call.
- **Caching.** Answers can be kept in memory, by the rules of HTTP or for a fixed time, and never
  reach another account.
- **Safe defaults.** Calls time out, known secrets are hidden in logs, and
  credentials are sent only to the origin of the API.
- **Webhooks.** `read_webhook()` checks the signature of a webhook, of Standard Webhooks,
  Stripe, Slack or an HMAC, and reads its body into a model.
- **Waiting for jobs.** `wait_until()` calls an endpoint until a condition holds, with an
  interval and a deadline.
- **OAuth2 tokens.** Client credentials and refresh tokens, renewed before they expire, with
  a callback that saves a refresh token that the server replaces.
- **Sync and async.** An async client has the same decorators, options and models, and
  runs the same code for retries, redirects and authentication.
- **OpenAPI.** `wirecall generate` writes readable clients, with dataclasses for the
  models, from an OpenAPI 3 definition. `wirecall export` writes the definition of a client that
  you wrote by hand.
- **Full control when needed.** A generator endpoint can change the request, see the
  raw response and send again.

## Installation

wirecall needs Python 3.11 or later. Install it from PyPI:

```shell
pip install wirecall
```

For the adapters, install `"wirecall[pydantic]"` or `"wirecall[cattrs]"` instead. To
generate clients from definitions in YAML, install `"wirecall[openapi]"`.

It needs only [httpx2](https://pypi.org/project/httpx2/) and
[anyio](https://pypi.org/project/anyio/), which httpx2 needs too.

## A few more examples

Authentication, retries and errors:

```python
from wirecall import BearerAuth, NotFound, Retry

api = PetStore(
    "https://petstore.example.com/v2",
    auth=BearerAuth("my-token"),
    retry=Retry(attempts=3),
    deadline=30,
)
try:
    api.pets.find_by_status(["sold"])
except NotFound as error:
    print(error.status_code, error.message)
```

A stream, where each line is converted as soon as it arrives:

```python
from wirecall import Stream


class Events(Client):
    @GET("/events")
    def follow(self) -> Stream[Pet]: ...


with Events("https://petstore.example.com/v2").follow() as pets:
    for pet in pets:
        print(pet.name)
```

An async client. Its streams are opened with `async with`:

```python
from wirecall import AsyncClient, AsyncService, AsyncStream


class AsyncPets(AsyncService, path="/pet"):
    @GET("/{pet_id}")
    async def get(self, pet_id: int) -> Pet: ...

    @GET("/events")
    def follow(self) -> AsyncStream[Pet]: ...


class AsyncPetStore(AsyncClient):
    pets = service(AsyncPets)


async def main() -> None:
    async with AsyncPetStore("https://petstore.example.com/v2") as api:
        rex = await api.pets.get(1)
        async with api.pets.follow() as pets:
            async for pet in pets:
                print(pet.name, rex.name)
```

A client for an API with an OpenAPI definition; see the
[guide](https://wirecall.readthedocs.io/en/latest/openapi.html):

```shell
wirecall generate petstore.json --output src/petstore
```

This writes the models (`models.py`), a sync client (`client.py`) and an async one
(`async_client.py`).

Tests without a network:

```python
from wirecall.testing import MockTransport

mock = MockTransport()
mock.on("GET", "/v2/pet/1", json={"id": 1, "name": "Rex"})

api = PetStore("https://petstore.example.com/v2", transport=mock)
assert api.pets.get(1) == Pet(1, "Rex")
assert mock.requests[0].method == "GET"
```

[examples/petstore.py](https://github.com/juando-martin/wirecall/blob/main/examples/petstore.py) is a complete client for the Swagger
Petstore, and
[examples/async_petstore.py](https://github.com/juando-martin/wirecall/blob/main/examples/async_petstore.py)
is its async form.

## Documentation

The guides and the API reference are at <https://wirecall.readthedocs.io/en/latest/>.
Start with [Getting started](https://wirecall.readthedocs.io/en/latest/getting-started.html).
The site follows the `main` branch, so it can be ahead of the latest release.

[DESIGN.md](https://github.com/juando-martin/wirecall/blob/main/DESIGN.md) explains how the library works and why.

## Status

This is an early version, and its interfaces may change before 1.0.
[CHANGES.md](https://github.com/juando-martin/wirecall/blob/main/CHANGES.md) lists
the changes. Its newest parts are XML, middleware, bound service paths and `wirecall export`.

## Development

```shell
uv sync --all-extras                          # needs uv, https://docs.astral.sh/uv/
uv run python tools/docs.py serve             # read the documentation locally
uv run python tools/check.py                  # lint, types, tests and docs
uv run python tools/check.py --all-pythons    # also test on Python 3.11 to 3.14
uv run python tools/check.py --petstore       # also test against a real server
```

The last one needs Podman or Docker. See [Contributing](https://github.com/juando-martin/wirecall/blob/main/docs/contributing.rst).

## Licence

[Apache-2.0](https://github.com/juando-martin/wirecall/blob/main/LICENSE). Copyright (C) 2026 Juan Domingo Martín.
Versions up to 0.2.1 were released under GPL-3.0-or-later.

The author of wirecall claims no rights over the code that `wirecall generate` writes. You may
use it under any terms, without attribution. It still imports wirecall, which keeps its own
licence, and names and descriptions that come from an API definition may belong to its authors.
