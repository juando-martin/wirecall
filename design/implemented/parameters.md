# Parameters and request bodies

Each parameter after `self` goes to exactly one place in the request. The first rule that matches wins.

1. An explicit marker: `Query[T]`, `Header[T]`, `Body[T]`, `Form[T]` or `File[T]`.
2. A name that appears as `{name}` in the path template goes into the path.
3. A *simple* type goes into the query string. Simple types are `str`, numbers, `bool`, `Decimal`, `UUID`, `Enum`, `Literal`, dates and times; a `NewType`, `Optional` or `Union` of these; and a `list`, `tuple` or `set` whose elements are simple. A parameter without an annotation counts as simple.
4. Everything else (models, mappings, lists of models, a bare `list`) goes into the JSON body.

The HTTP method plays no part, so custom verbs follow the same rules. One consequence: `List[int]` on a POST goes into the query, and `Body[List[int]]` sends it as JSON.

`Form[str]` is short for `Annotated[str, FormParam()]`. The long form takes a wire name and options: `Annotated[int, QueryParam("pageSize")]`. `Optional[Form[str]]` means the same as `Form[Optional[str]]`: a marker is also found inside an `Optional`. There is no `Path[T]`, which would clash with `pathlib.Path`; path parameters are matched by name, and `PathParam` is only for options. The markers are `PathParam`, `QueryParam`, `HeaderParam`, `BodyParam`, `FormParam` and `FileParam`.

Checks at import time:

- Every `{field}` in the path, including the service paths, has a parameter.
- At most one parameter reaches the body by rule 4. Several bodies need `Body[...]` markers (see [JSON bodies](#json-bodies)). An unmarked one next to a `Body[...]` is an error too, with a message that says to mark both.
- JSON, raw and form or file bodies are not combined.
- An unmarked body on GET or HEAD is an error, because servers often ignore it. `Body[...]` allows it.
- A model or mapping marked for the path, query, a header or a form is an error, unless the converter has a hook for it.
- Unmarked `bytes` and file objects are errors; they need `Body[...]` or `File[...]`.
- `*args` and `**kwargs` are rejected. Extra query parameters through `**kwargs` would hide misspelt arguments; `client.request()` covers open-ended queries.

## Value encoding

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

**Lists in a query.** Repeated keys are the default. `QueryParam(style="csv")` sends `?status=a,b` instead; `"pipe"` and `"space"` use other separators.

**Objects in a query or a form.** There is no standard, so a model needs a style: `"deep"` (`total[gte]=5`, `items[0][name]=x`, `tags[]=a`), `"flat"` (each key is a parameter) `"json"`, or `"mixed"` (JSON only for objects, for fields that also take a text). Lists of plain values get `[]` and not an index, which servers accept more widely. In a form, and for a `dict` in the query, a model without a style stays an error at import time, because any guess would be wrong for most servers.

**Query models.** Since 0.7.0 a model in `Query[...]`, without a style, is sent `"flat"`: a search with many options is one argument, and each field is a parameter. A model is a dataclass, an attrs class, a pydantic model or a `TypedDict`. The rules, from the [design](../proposed/problems-middleware-queries.md#query-models):

- A field may carry a `QueryParam` with a name, a list style (`"repeat"`, `"csv"`, `"pipe"`, `"space"`) and `secret=True`. A nested style there, or another marker such as `HeaderParam`, is an error when the class is created.
- Field markers work only in a flat model. In another style, such as `"json"`, a secret field would travel inside one value, so they are an error there; mark the whole parameter `secret=True` instead.
- The key of a field is the one the converter writes: `field_name`, `JsonName`, or for pydantic the serialization alias, then the alias; a name in its marker wins. Markers are read from the type hints with their extras, also inside `Optional[...]` and `NotRequired[...]`, or from the metadata of a pydantic field.
- A model that the converter writes with an unstructure hook of its own is not read field by field. If the hook gives one value, such as `"12EUR"`, the parameter stays one parameter, as before 0.7.0. If it gives an object, it is sent flat, with the keys the hook wrote. Markers on such a model are an error when the class is created, because the hook may rename or drop the fields they are for. If a converter still writes a marked field under another key, the call fails before anything is sent, so a secret is never sent unmarked.
- A pydantic `RootModel` is one value, not a query model.
- Two parameters that would send one name, across models and plain parameters, are an error when the class is created. A `"deep"` parameter sends `name[key]`, so it does not clash with a parameter sent as `name`.
- A field without a text form, such as a nested model, is an error only when a call gives it a value, as before. Generated clients send such models with `style="flat"`, and their nested fields are often empty.

**Unsafe path values.** A path value raises a `ValueError` before anything is sent if it encodes to an empty string, or if any of its segments is `.` or `..`, where both `/` and `\` separate segments. The finished path is checked again after substitution, because `/{a}{b}` with two `.` values also makes `..`. There is no option to turn this off. Quoting does not protect against these: an empty ID would turn `DELETE /pet/{pet_id}` into `DELETE /pet/`, and `..` can be normalized into a different endpoint. `../admin` is rejected as well: it is sent as `..%2Fadmin`, which some servers decode before they normalize the path.

**Paths with several segments.** `/` is encoded by default, so `docs/a.txt` becomes `docs%2Fa.txt`. `PathParam(multi=True)` keeps the slashes and encodes each segment separately. Every segment must pass the unsafe-value check above, so `docs/../x`, `docs//x` and a leading slash are rejected; one trailing slash is allowed, since WebDAV uses it for collections.

**Header values** containing a line break raise a `ValueError`.

## JSON bodies

- A single body parameter is the body itself.
- With `BodyParam(embed=True)`, or with two or more `Body[...]` parameters, the body is an object with one key per parameter. This suits small bodies that do not deserve a model:

```python
@POST("/{pet_id}/move")
def move(self, pet_id: int, store_id: Body[int], reason: Body[Optional[str]] = None) -> None: ...
# {"storeId": 7}
```

- Two parameters with the same key are an error, and so are two for one placeholder of the path. An embedded parameter cannot have a media type of its own.
- Embedded keys follow the converter’s `field_name`, and an embedded `UNSET` is left out. `None` follows the same rule as in model fields (see [Absent and null fields](converter.md#absent-and-null-fields)): with `omit_none=True` it is left out only if it is also the parameter’s default, and otherwise sent as `null`. If the parameter’s type includes `Unset`, `None` is always sent as `null`.
- The option `json={"stream": True}` of an endpoint puts fixed keys into the object, whatever the arguments say. See [Fixed keys](server-sent-events.md#fixed-keys-in-a-json-body).
- `BodyParam(content_type="application/xml")` sends `bytes` or `str` raw with that media type. `bytes`, files and iterators are always raw, by default as `application/octet-stream`. An iterator, as in `Body[Iterator[bytes]]`, is uploaded as it is produced, using chunked transfer encoding, and cannot be replayed for a retry. A `str` without a `content_type` is a JSON string.

## Forms and files

- `Form[...]` parameters alone produce `application/x-www-form-urlencoded`. A POST with only simple parameters and no marker still sends a query string, for predictability.
- Any `File[...]` parameter makes the request `multipart/form-data`, with the `Form[...]` parameters as its other parts.
- A `File[...]` value is `bytes`, a binary file object, a `pathlib.Path`, or `FilePart(content, filename=None, content_type=None)`. File objects are streamed rather than read into memory. The library opens a `pathlib.Path` for each attempt and closes it afterwards, so such an upload can be retried; a file object you pass in stays open and is yours to close.

## Naming

- A name given in the marker, such as `QueryParam("pageSize")`, always wins.
- Otherwise the converter’s `field_name` applies to query, form and file parameters as it does to body fields: with `camel_case`, `page_size` is sent as `pageSize`. Without a `field_name` the Python name is used.
- Path parameters match their placeholder exactly.
- Header names default to the parameter name in Title-Case with dashes: `x_api_key` → `X-Api-Key`.
- Defaults from the signature apply, so `limit: int = 20` always sends `limit=20`, and `limit: Optional[int] = None` sends nothing.
- `QueryParam(secret=True)` and `HeaderParam(secret=True)` hide the value in logs and error messages.
