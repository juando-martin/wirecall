# OpenAPI from a client

Dec 22, 2026 · implemented, for 0.7.0; reviewed

Writes an OpenAPI 3.1 definition from the endpoints of a client class. It is for those who write a
client by hand for an API without a definition, or with a wrong one: other tools then give
documentation, a mock server, clients in other languages, and a comparison with the definition of
the server.

The rule for everything below: **say only what the client knows.** What it does not know is left
out with a note, because a wrong definition is worse than a gap.

## The API

```python
from wirecall.openapi import export

notes: list[str] = []
definition = export(PetStore, title="Pet store", version="1.0.0", notes=notes)   # a dict
```

```console
$ wirecall export shop.client:PetStore -o openapi.json [--check] [--title T] [--api-version V]
```

- The result is plain JSON data, the same every time. The command writes JSON, which is also YAML.
- The command imports the module of the client, so it runs its code.
- `schemas={Money: {...}}` gives the schema of a class that the client cannot describe.
- `security={"bearer": {...}}` adds the schemes and requires any one of them everywhere, except on
  endpoints with `auth=None`. Without it, nothing is said, because `auth` belongs to an instance.

## Operations

| In the client | In the definition |
| --- | --- |
| `base_url`, also of an endpoint | `servers` |
| Attribute of the service, `pets` | `tags`; `operationId` is `pets.get`, from the attributes, so a service attached twice has two |
| Docstring | First paragraph `summary`, the next ones up to a section such as `Args:` `description` |
| `@deprecated` | `deprecated: true` |
| `error_models` of all levels | Responses `404`, `4XX`, `default` |
| `examples` in JSON | `examples` of the response |

- **The success status is not known**, so the response is `2XX`, unless `examples` has 2xx
  statuses. `None` and `Headers` give a response without content, and `Response` one with `*/*` and a note.
- **`none_on`** gives a response with that status and no content described.
- **Generators:** the result need not be what the server sent, so only the request is described.
- **Streams, `Paginated`, `Xml` and custom readers** give their media type without a schema, and a note.
- **Methods without a place in OpenAPI**, such as `PROPFIND`, are left out with a note.
- **Two endpoints with one method and one path**, where the names of placeholders do not count: the
  first stays, and the other is left out with a note. If only their results differ, and in the media
  type, the responses are joined. The requests may then differ in one fixed value of the query or
  the body, such as `stream` in many AI APIs: both values are described, two booleans as `boolean`,
  for which the generator makes two methods again if one answers with events. OpenAPI cannot say which value gives which answer.
  Endpoints are not joined if only one of them has a body in its answer, or if one status and media
  type has two schemas.

## Parameters

- Path, query and header parameters from the plan of the endpoint, and the values that services
  bind in the path. `multi=True` gets a note, because OpenAPI has no path values with slashes.
- `repeat` is `form` with `explode`; `csv`, `pipe` and `space` are their OpenAPI styles without it. `json`
  uses `content`. `flat` gives a parameter for each field. `deep` is `deepObject` for flat objects,
  and otherwise, like `mixed`, a parameter without a schema and a note.
- Fixed `query` values are parameters with a `const`, unless a parameter has the same name. Fixed
  headers are left out, with a note that shows only their names: they can hold secrets.
- `required` is whether the parameter has no default; `None` and `UNSET` leave a parameter out, so they
  are not values in its schema.

## Bodies

- One JSON body: its schema; required unless `None` or a default leaves it out.
- Embedded parameters and the option `json` make an object. A fixed key is a `const` and required,
  in place of a property of that name. A fixed key on a model makes a new object schema from its
  properties, not an `allOf` that could contradict it.
- Forms are `application/x-www-form-urlencoded`, or `multipart/form-data` with `multipart=True` or a
  file. If every file is optional, both.
- A raw body has its media type and no schema.

## Schemas

- **Only the default `Converter` is described**, with its names and its options. Another converter
  gives operations without schemas and one note.
- A named class goes once into `components/schemas`. `Page[Pet]` is `PagePet`. Two classes with one name
  get a number. References are set before the fields are looked at, so a class can contain itself.
- **One schema for both directions, unless they must differ.** A field without a default is required,
  and `Optional` allows `null`, although the client leaves out a `None` that is the default. The
  schema is then looser than what is sent, but true. The first version gave each direction its
  exact schema, and almost every model came out twice.
- They must differ for `Decimal`, which is read from numbers and text; for a required field that can be
  `UNSET`; for pydantic models with other names or types when written, and in a `PATCH`; and for
  classes that contain such a one. The second schema is `PriceInput` or `PricePatch`.
- `unknown="error"` is a rule of the client, not of the API, so it is not said.
- Enums and literals use the values that are sent. A union is `anyOf`, because more than one
  member may fit; with one tag that all members require, it is `oneOf` with the `discriminator` and
  its mapping.
- Pydantic models use their own schema for each direction. A generator that extends pydantic's marks the
  schema of each class inside, so an enum or a model has one schema wherever it is used. Titles,
  descriptions and defaults do not count when two schemas of one class are compared.
- A class with a hook has an empty schema and a note, unless `schemas` has one.

## What was dropped

- **`MockTransport(check=True)`**, which would check each request by the declared types. The client
  builds the request from the same types, so a wrong path, name or style passes. It would find
  only values such as `Pet(id="x")`, which type checkers find. Checking against the definition of the
  real server would find more, but needs a validator of JSON Schema. Comparing the export with that
  definition, with an existing tool, serves the same end.
- **Schemas for XML, streams and pages** for now: OpenAPI 3.1 cannot describe the items of a stream, and
  the style of a page says only where some keys are.

## Proof

- The tests compare the definition with what `build_request()` sends, for parameters and bodies. A round
  trip alone could repeat one mistake in both directions.
- The Petstore example is exported, a client generated from that and exported again: the same paths,
  parameters, models and required fields.
- The tests check the rules of OpenAPI that an exporter can break: references, unique operations and
  paths, parameters of the path, media types. **No validator from outside has seen the result yet.**

## Left out

A documentation generator and a server: tools exist for both. OpenAPI 3.0. Links, callbacks and
webhooks, which a client class does not declare.
