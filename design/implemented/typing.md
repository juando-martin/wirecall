# Typing and IDE support

Callers must see the author’s signature and the real result type. Authors must pass mypy and pyright in strict mode without a `type: ignore` on every endpoint. The package ships `py.typed`.

A sketch of the decorators, generators, generic services and `client` below passes mypy 2.5 and pyright 1.1.414 in strict mode, apart from the `Optional` case described under 3. The tests check the real implementation in the same way.

## 1. Typed decorators with overloads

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

## 2. An injected `request` parameter with a default

Written as `*, request: Request = INJECTED`, the parameter is optional for type checkers, so callers are never asked for it. It is hidden from `help()` and `inspect.signature`, but IDEs still list it; `ParamSpec` cannot remove a keyword-only parameter. Passing it explicitly raises a `TypeError`.

## 3. Bodies that match their return type

- **Generators:** `response.parse(tp: type[T]) -> T` returns the declared type. For forms that `type[T]` does not accept, such as `Optional[Pet]`, an overload returns `Any`. Strict mypy rejects returning `Any` directly, so assign it first: `pet: Optional[Pet] = response.parse(Optional[Pet])`. `TypeForm` (PEP 747) should remove this step once type checkers support it.
- **Services:** declaring `client: "PetStore"` in the class body gives `self.client` its precise type, so misspelt attributes are errors. The base class declares `client: Any`. With `client: Client` or a read-only property there, pyright rejects the author’s annotation. Without the annotation, `self.client` is not checked.
- **Markers:** `Form = Annotated[T, FormParam()]` is a generic alias, so `Form[str]` reads as `str` to a type checker.
- **Generic services:** `self` is typed as `Crud[T]`, so `api.pets.get(1)` is seen as `Optional[Pet]`. Both type checkers carry `T` through the decorator.

## 4. Empty bodies under mypy

mypy reports `[empty-body]` for a method whose body is empty but whose return type is not `None`. The documentation recommends a per-module setting for client modules:

```ini
[mypy-myapi.client]
disable_error_code = empty-body
```

A mypy plugin, as ahttp-client ships, waits until users ask for it.

pyright accepts a body that contains `...`. It reports `reportReturnType` for one with only a docstring, which the library itself accepts, so the documentation puts `...` after each docstring.

## Stream types

- `Stream[T]` is a concrete generic class: an `Iterator[T]` that is also a context manager with `close()`.
- `Lines` is a subclass of `Stream[str]`, which makes it distinct at run time and correct for type checkers.
- `ByteStream` and `TextStream` are aliases of `io.BufferedReader` and `io.TextIOWrapper`.
