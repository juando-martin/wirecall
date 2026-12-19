# Generating clients from OpenAPI: first findings

Dec 19, 2026 · findings of a throwaway generator; the real one has no design yet

The final goal of wirecall is to generate readable client code, in sync and async form. This
page says what that code should look like, and what a trial found.

## What it should write

```python
"""Petstore client. Generated from openapi.json; do not edit."""

class Pets(Service, path="/pet"):
    """Everything about your pets."""

    @GET("/findByStatus")
    def find_by_status(
        self, status: Literal["available", "pending", "sold"] = "available"
    ) -> List[Pet]:
        """Find pets by status."""
        ...


class PetStore(Client):
    """Swagger Petstore."""

    converter = Converter(field_name=camel_case)
    pets = service(Pets)
```

The async file differs by the [fixed rules](../implemented/async.md#the-two-forms). Models are
in their own module and shared by both.

1. **One endpoint is a decorator, a signature and a docstring**, followed by `...`. If a
   feature needs a body, the generator cannot use it.
2. **The two forms differ only by fixed rules.** One template writes both, and
   `assert_same_api` checks that they match.
3. **Whatever a definition can express is an option or a type.** See the next table.
4. **Generated files are never edited.** Own methods go into a subclass, so that generating
   again loses nothing.

“Planned” means an idea in the [roadmap](roadmap.md).

| In the OpenAPI definition | In wirecall |
| --- | --- |
| Paths, parameters, JSON, forms and files | Exists, except nested values in forms and queries |
| Security schemes | `BearerAuth`, `ApiKeyAuth`, `BasicAuth` |
| NDJSON | `Stream[Pet]`, `AsyncStream[Pet]` |
| `text/event-stream` | Planned |
| Several response schemas by status | Planned (`errors={409: Conflict}`) |
| A list by pages, often marked with `x-` extensions | Planned: `Paginated[Pet]`, and `AsyncPaginated[Pet]` as a plain `def` like a stream. It needs an async form of `Reader` |
| `202` and asking again | Not expressible; an option `poll=Poll(...)` is an idea |

## The trial

A script of about 600 lines wrote sync clients for wirecall 0.1.2 from three definitions. It
tested these requirements before async clients depended on them. The script is not in the repository.

| | Petstore | GitHub | Stripe |
| --- | --- | --- | --- |
| Endpoints | 19 | 1307 | 612 |
| Models | 6 | 1892 | 4418 |
| Requests that could be built | All | All | All, but without the values listed below |
| mypy strict, with `empty-body` off | Passes | Passes | Passes |
| pyright, default settings | Passes with `...` bodies | Passes | Passes |
| Time to import the client | 0.01 s | 1 s | **27 s**, now fixed |

On the real Petstore server, 18 of 19 calls worked. The other one fails because the server
does not follow its definition. For GitHub, the definition has 1042 examples of JSON
results, and 884 could be read.

## How the requirements did

1. **One endpoint is a decorator, a signature and a docstring.** Holds, with one change: the
   docstring is followed by `...`. pyright reports an error for a method whose body is only a
   docstring and whose result is not `None`.
2. **The two forms differ only by fixed rules.** Holds for all 1938 endpoints: the async file
   could be derived from the sync one by text replacement. `assert_same_api` later confirmed
   it. None of the three definitions has a stream.
3. **Whatever a definition can express is an option or a type.** Does not hold yet; see below.
4. **Generated files are never edited.** Not tested.

## What wirecall needs

In order of importance:

| Problem | How often | Possible solution |
| --- | --- | --- |
| Importing a client with many connected models was slow. Each endpoint checked all the models that it can reach again | Stripe: 27 s | Done: the converter remembers the types that passed |
| Nested values in forms and queries, such as `created[gte]=5` | Stripe: 997 form fields and 88 query parameters left out | A `style="deepObject"` for `Form` and `Query` |
| Unions of models that cannot be told apart are rejected | GitHub 35, Stripe 76 | Allow one member without a required field of its own, which solves 17. The others need a way to choose the best fit. The script used `Any` |
| A field that may be missing or null | GitHub 690, Stripe 2871 | A model that is both read and sent cannot send `null` with `Optional[T] = None`. `Unset` can, but is awkward to read |
| Bodies of errors | GitHub 2306, Stripe 612 | The planned `errors={409: Conflict}` |
| Several result types, by status or media type | GitHub 15 | Not decided |

## What the generator has to decide

- **Wrong definitions.** Most of the 158 GitHub examples that failed lack a field that the
  definition requires, such as `Team.type`. Strict reading turns each such mistake, and each
  new value of an enum, into a failed call. Generated clients probably need a tolerant mode.
- **Names.** The `operationId` gives good names for Petstore and GitHub. Stripe's only repeat
  the path, and it has no tags, so both names and groups came from the path.
- **404.** A definition does not say whether a 404 means “none”, so `none_on` cannot be
  generated. Callers get `NotFound`.
- **Clashes.** Models can be called `File` or `Service`, like names of wirecall. A field
  called `date` hides the type `date` in the same class, so types need a module in front.
- **Size.** The models of Stripe are 62,000 lines in one file.
