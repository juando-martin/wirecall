# GraphQL

Dec 22, 2026 · proposed

`wirecall.graphql` declares GraphQL queries and mutations like other endpoints:

```python
from wirecall.graphql import Root, mutation, query

@dataclass
class Repo:
    name: str
    stargazerCount: int

class GitHub(Client):
    base_url = "https://api.github.com/graphql"

    @query("repository")
    def repo(self, owner: str, name: str) -> Root[Optional[Repo]]: ...

    @mutation("addStar")
    def star(self, input: AddStarInput) -> Root[AddStar]: ...
```

Calls, authentication, retries, limits, middleware, async clients and tests are those of wirecall.

## Goals

1. **As separate from the library as possible.** The core does not know GraphQL.
2. Simple queries come from the signature, and everything else from a text.
3. Mistakes that can be known without the schema are found when the class is created.

It is not a GraphQL toolkit: it knows no schema. A wrong field name is found by the server.

## How it is separate

- It is one module, `wirecall/graphql.py`, with its own tests and its own page in the docs.
- The core never imports it. `import wirecall` does not load it.
- **It uses only the public interface** of wirecall: no name with an underscore, from any module.
- It adds no dependency, no option of the decorators and no reserved name.

Tests check the second and third point. So it can move to a package of its own, `wirecall-graphql`,
by moving the file. That is not proposed now, because a second package has its own releases and has
to follow the versions of the first.

It needs four small additions to the core, which are general and useful for other add-ons:

| Addition | What it does |
| --- | --- |
| `verb(..., prepare=function)` | Calls the function when an endpoint is checked, with its `EndpointInfo`: name, parameters with their markers, result type, converter. It returns fixed keys of the JSON body, or raises `TypeError`. With it, the decorator takes no `json` option |
| `verb(..., unmarked=marker)` | Says what a parameter without a marker means, for all endpoints of that decorator |
| `RequestBuilder.embed(name, value, inside=key)` | Lets several parameters fill one nested object of the body, here `variables`. Another value under that key is an error |
| `model_fields(type, converter)` | Returns the fields of a model as that converter reads them: Python name, JSON key, and type with its markers. `None` for a type that is no model. The export needs the same knowledge |

All four are provisional, like the other interfaces for extensions.

`model_fields()` asks the converter through an optional method, so existing converters keep working.
The default and the pydantic converter have it. `CattrsConverter` does not, because its hooks can
rename fields without telling; with it, queries need a document. A class with a hook of its own is
no model.

## Two forms

**From the signature.** The argument is the name of one root field; without it, the name of the
method is used, as the converter writes names. The query has every field of the result type:

```graphql
query repo($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) { name stargazerCount }
}
```

**A document**, which is any text with a `{`. It is sent as it is:

```python
@query("""
    query($login: String!) {
        user(login: $login) { ...Person }
        viewer { login }
    }
    fragment Person on User { name bio }
""")
def people(self, login: str) -> Data[People]: ...
```

## Parameters

**A parameter without a marker is a variable** of the same name, written as the converter writes
names. `Annotated[str, Variable("in")]` gives it another name. The type for GraphQL comes from the
Python type, which matters only for the first form:

| Python | GraphQL |
| --- | --- |
| `str`, `int`, `float`, `bool` | `String!`, `Int!`, `Float!`, `Boolean!` |
| `ID`, a `str` with a name for GraphQL | `ID!` |
| A dataclass, a `TypedDict`, a pydantic model, an enum | The name of the class |
| `List[T]`, `Sequence[T]`, `Set[T]` | `[T!]!` |
| `Optional[T]` | The same without the last `!` |
| Anything else, such as `datetime` or `Path` | An error, which asks for the name |

`TypeName` gives a type another name, and works at any depth: `DateTime = Annotated[datetime,
TypeName("DateTime")]`, and then `List[DateTime]`. `ID` is made in this way.

GraphQL makes a difference between a variable that is missing and `null`. As in other bodies, `None`
as the default leaves the variable out, and so does `UNSET`. To send `null` too, use `Union[str,
None, Unset] = UNSET`.

These are errors when the class is created: two variables with one name, a name that GraphQL does
not allow, and `Body`, `Form` or `File` parameters, because the module makes the body.

Parameters with another marker keep its meaning, so `x_trace: Header[str]` works. A placeholder of the
path takes the parameter of its name, as in every endpoint.

## Results

- `Root[T]` is the value of the only field of `data`. The first form needs it.
- `Data[T]` is the whole `data`.

Another result type is an error, because it would not look for `errors`. A `null` is allowed if `T`
is `Optional`.

**Fields of a model** become the selection, nested models too, with the names of the converter and
`JsonName`. A field can have fixed arguments: `issues: Annotated[Issues, Args("first: 10")]`.
Generic models work.

These raise when the class is created, and need a document instead: a union, a model that contains
itself or has no fields, a tuple, and `Any` or `dict`, which do not say what to ask for.

## Errors

GraphQL reports errors inside an answer, often with status 200. An answer with `errors` raises
`GraphQLError`, a `PartialError`, also if a part of the data came:

- `errors` is the list as decoded JSON, and `data` what came with it, also as JSON.
- Its text has the endpoint, the number of errors and each `extensions.code` of letters and
  underscores, such as `NOT_FOUND`. It has no messages, because these can repeat values that were
  sent. Its `repr()` has no data either.
- An answer that is not one of GraphQL is a `DecodeError`: no `data`, an empty list of `errors`, or
  data that does not fit the type. `"errors": null` is accepted, although the specification forbids
  it, because some servers send it.

A status of 400 or more raises `HTTPError` as always. Its `data` has the errors.

## Retries

`@query` declares a `POST` that can be repeated, so `Retry` applies to it. `@mutation` is like any
other `POST`: `Retry` repeats it only with `unsafe=True`, or if the connection could not be opened.
That is why the kind of a document is checked: a mutation in `@query` is an error when the class is
created.

As always, a 401 that renews a token and a 307 send again what the server refused. Errors inside an
answer are never retried.

## Checks of a document

Only its tokens are read, not its whole grammar: strings, comments, brackets, and the head of the
operation.

- Brackets match, and there is exactly one operation, of the right kind, and any number of
  fragments. `subscription` is an error.
- Each variable has the form `$name: Type`. Each one that a parameter gives is declared, and each
  variable with `!` and no default has a parameter.

Like all checks of wirecall, they run when the class of a client is created, and for a service when
a client has it. If an annotation names a class that does not exist yet, they run at the first call.
The result belongs to the client class, so two clients with other converters can share a service.

## With the rest

- **Caching** does not apply, because the requests are `POST`.
- **Tests:** all endpoints have one path. `examples=` on the endpoint gives each its own answer in
  `MockTransport`.
- **`wirecall export`** can describe only one operation for all of them, which says little. It leaves
  out endpoints whose decorator has `prepare`, with a note.
- **An API with REST and GraphQL** has a service for the second: `class Graph(Service,
  path="/graphql")`.

## Proof

A prototype of about 250 lines makes both forms work, in sync and async clients. With its additions
to the core, the tests of the library pass.

## Steps

1. The four additions to the core, each with its own tests that have nothing to do with GraphQL.
2. Documents, variables, `Data`, `Root`, errors, checks.
3. Queries from the signature.
4. `examples/github_graphql.py`, tested without a network.

## Tests

- Both forms, with each converter, sync and async; the exact text of the queries.
- The checks, with brackets and `$` inside strings, block strings and comments, and default values
  that are objects.
- `null`, missing and default variables.
- A mutation is not repeated after a 503 and a lost connection; a query is.
- That the module uses only public names, and that `import wirecall` does not load it.

## Left for later

Checking against a schema and generating models, for which ariadne-codegen exists; subscriptions;
uploads; several operations in one request; persisted queries and `GET`; cursors with `Paginated`;
unions in the first form.
