# Converter and models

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

## Built-in converter

`Converter(field_name=None, omit_none=True, unknown="ignore", coerce=False, decimal_as_number=False, unions="strict")` is the default implementation of the protocol. It supports:

- dataclasses, with `field_name` mapping Python names to JSON keys (`camel_case` provided) and `Annotated[str, JsonName("...")]` overriding one field
- generic dataclasses such as `Page[Pet]`
- other classes with annotated attributes (see [Annotated classes](#annotated-classes))
- `TypedDict`, checked on receipt, with its keys kept as written in both directions. Generic ones such as `Box[int]` work too. Python does not tell whether a subclass inherits a key or declares it again with the same type variable. It counts as inherited, but it is an error if the base was filled with `Any` or `object`, because type checkers let a subclass narrow those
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

## Annotated classes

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
4. A dataclass field with `init=False` is sent like any other, and read back after `__init__`, by `object.__setattr__`, so frozen classes work too. Without it in the data, it keeps what `__init__` gave it.
5. A class with no annotated fields is never converted by guesswork. It raises a `TypeError` that names the class and suggests a hook.
6. A registered hook always wins.

The documentation recommends `@dataclass` for new models: it costs one line and adds `__repr__` and `__eq__`. Annotated classes are for code that has its own `__init__` or cannot be edited. The documentation also warns that every public annotated attribute is sent, including one such as `password`. Types that map to a single JSON value, such as `Money` to `"10 EUR"`, need a hook.

## Checking types

Hooks belong to a converter, and the converter belongs to the client, so convertibility is checked when the client class is created (see [When checks run](endpoints.md#when-checks-run)). A custom converter can take part by providing an optional `check(tp)` method that raises `TypeError`.

## Custom types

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

## Unions

Members are tried in order and the first that fits wins. When reading JSON, an earlier member can therefore hide a later one: `Union[str, datetime]` would always give a `str`. Such a union is rejected at import time, with a message that suggests the other order; `Union[datetime, str]` is fine. Parameters are not affected, since sending follows the runtime type.

Order is not enough for models, since ignoring unknown keys lets a `Dog` fit `Cat`. A union of several models must therefore be distinguishable, or it is rejected at import time. One of these is enough:

- a shared field typed as a different `Literal` in each model, which is detected automatically
- `Annotated[Union[Cat, Dog], Discriminator("petType")]`
- a required field in each model that the others do not have

`Union[Literal["cat"], str]` counts as a `Literal` here, so that enums which accept new values still work as tags. `1` and `True` are different tags, but `1` and `1.0` are the same, because JSON does not tell them apart.

If the data does not have the `Literal` field, a required field that only one model has decides. A value that no model has is an error. If the model of the tag does not fit, the members that are not models, such as a `dict`, are still tried.

`Converter(unions="best")` accepts any union of models. It tries them all, those that declare most of the keys in the data first, and takes the first that fits. This is for generated clients, whose definitions contain unions that nobody can tell apart by design. It is not the default, because an author can do better.

## Absent and null fields

With `omit_none=True`, a model field that is `None` is left out of request bodies if `None` is also its default. Otherwise it is sent as `null`, because leaving it out would change its meaning: with `limit: Optional[int] = 10`, the receiver would read a missing field as `10`, and a required field would be missing.

In a `dict`, keys and `None` values are kept as they are: neither `field_name` nor `omit_none` applies. Its values are still converted, so it may contain dates or models. Keys that are not strings are encoded like query values. Two keys that become the same, such as `1` and `"1"`, are an error in both directions, because one value would be lost.

Leaving out `None` is wrong for PATCH, where `null` clears a field and absence leaves it alone. A field whose type includes `Unset` keeps the two apart:

```python
@dataclass
class PetPatch:
    name: Union[str, Unset] = UNSET
    status: Union[str, None, Unset] = UNSET

api.pets.update(1, PetPatch(status=None))     # {"status": null}
```

For these fields `UNSET` is omitted and `None` is sent as `null`, whatever `omit_none` says. On PATCH (`partial=True`), pydantic models are dumped with `exclude_unset=True` and without `exclude_none`, which has the same effect. On other methods they follow the `omit_none` rule above. `exclude_none` is not used, because it ignores the defaults.

## Adapters

- `PydanticConverter`: delegates everything to a `TypeAdapter`, for clients built entirely on pydantic.
- `CattrsConverter`: wraps a configured `cattrs.Converter`, for authors who already use cattrs.

Both are optional extras, so the core needs only `httpx2`, and `anyio`, which `httpx2` needs too.
