# wirecall

Typed, declarative HTTP clients for Python. You write the signatures of an API.
The library sends the requests and converts the answers.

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
    def get(self, pet_id: int) -> Optional[Pet]: ...

    @GET("/findByStatus")
    def find_by_status(self, status: List[str]) -> List[Pet]: ...

    @POST()
    def add(self, pet: Pet) -> Pet: ...


class PetStore(Client):
    pets = service(Pets)


with PetStore("https://petstore.example.com/v2", timeout=10) as api:
    print(api.pets.get(1))
```

- Methods keep their signatures, so editors and type checkers understand them.
- Mistakes in a declaration are reported when the module is imported.
- Streams, files, retries, deadlines and token refresh are built in.
- Every call has a timeout, secrets are hidden in logs, and credentials go only to
  the origin of the API.

The library needs Python 3.11 or later and is synchronous. It has not been
released yet, and its interfaces may change before 1.0.

## Documentation

The guides and the reference are in `docs/`. To build and read them:

```shell
uv sync --all-extras
uv run python tools/docs.py serve
```

`examples/petstore.py` is a complete client. `DESIGN.md` explains the decisions.

## Licence

GPL-3.0-or-later
