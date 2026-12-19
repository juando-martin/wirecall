# Documentation

The source is the reference: the API pages are generated from docstrings and type hints with Sphinx. The setup is adapted from the kp-sync project. The main difference is that signatures show their types, and each type links to its definition.

## Docstrings

Every module, class, function and method has a docstring, in Google style and following PEP 257. How much it says depends on who reads it:

| Code | Docstring |
| --- | --- |
| Module | What it is for and what belongs in it; for internal modules, also how it fits into the pipeline |
| Public class | Its purpose, constructor arguments, public attributes, and whether it can be shared between threads or must be closed |
| Public function or method | A summary line; then, where they apply, `Args`, `Returns` or `Yields`, `Raises`, side effects such as I/O or closing a connection, and a short example if the use is not obvious |
| Internal function, method or class | At least a summary line; more when there is a constraint that the code does not show |
| Override, property or special method | One line, or inherited if the contract is the same |
| Public constant or type alias | A docstring directly below it, such as for `UNSET`, `INJECTED` and `Form` |

- The type hints hold the types. `Args` and `Returns` describe meaning, units, defaults and limits, and do not repeat the type.
- Docstrings say what the signature cannot: what `None` means, which errors a caller should expect, who closes a stream. Text that only repeats the name is not enough for a public function.
- `Raises` lists the exceptions that a caller can act on, not every possible one.
- Constructor arguments are described in the class docstring, not in `__init__`.
- Tests need no docstrings if their names are clear.

```python
def wait(self, default: float = 1) -> None:
    """Sleep for as long as the server asked in ``Retry-After``.

    Args:
        default: Seconds to sleep if the response has no such header.

    Raises:
        DeadlineExceeded: The wait is longer than the time left. Raised at
            once, without sleeping.
    """
```

Clients written with the library are documented in the same way. The docstring is followed by `...`. The library does not need it, but pyright does; see [Typing](typing.md#4-empty-bodies-under-mypy):

```python
@GET("/{pet_id}", none_on=404)
def get(self, pet_id: int) -> Optional[Pet]:
    """Return a pet, or ``None`` if it does not exist.

    Args:
        pet_id: The number that the store gave the pet.
    """
    ...
```

## Signatures with linked types

Functions and methods are shown with the types of their parameters and result. Types of the library link to their entry in the reference, and standard library types to docs.python.org. Names are short: `Response`, not `wirecall._messages.Response`. A type without a documented target, such as a type variable, is shown as plain text.

A prototype with Sphinx 8 built without warnings, with and without a network, using these settings (all but `module_reference`, which comes from kp-sync):

```python
extensions = ["sphinx.ext.autodoc", "sphinx.ext.napoleon", "sphinx.ext.viewcode",
              "sphinx.ext.intersphinx", "marker_types", "module_reference"]
nitpicky = True
autodoc_typehints = "signature"
autodoc_typehints_format = "short"
autodoc_preserve_defaults = True            # show INJECTED, not its value
python_use_unqualified_type_names = True
python_maximum_signature_line_length = 88   # one parameter per line if longer
intersphinx_mapping = {"python": ("https://docs.python.org/3", "_inventories/python.inv")}
nitpick_ignore_regex = [   # type variables, and packages without an inventory
    (r"py:.*", r"(cattrs|pydantic)\..*"),
    (r"py:(class|obj)", r"(.*\.)?(C|P|R|S|T|ServiceT|ClientT|P\.args|P\.kwargs)"),
]
```

It also showed what settings alone do not solve:

- **Standard library links offline.** Sphinx normally downloads the list of link targets. A copy, `docs/_inventories/python.inv`, is kept in the repository and refreshed by hand, so a build needs no network.
- **Markers.** To Sphinx, `Form[str]` is `Annotated[str, FormParam()]`, shown in full or even as a memory address. A small extension, `docs/_ext/marker_types.py`, shows `Form[str]` again and links both `Form` and `str`. Options of a marker are left out, and `PathParam` is shown as the plain type.
- **Overloads.** `automodule` on the package misses the overloads of re-exported classes, so public classes are listed with `autoclass`. `EndpointDecorator.__call__` also needs an implementation after its overloads, or their types do not link.
- **Generators.** Their result type is shown, because the decorator corrects the annotations (see [Core concepts](endpoints.md#core-concepts)).

## Pages and tools

- **Pages:** getting started, guides (parameters, results and streams, generators, authentication, retries and errors, async clients, testing a client), public API, extension points, internal reference, contributing. Each API is marked as stable, provisional or internal; `ParamMarker` and `Reader` start as provisional. The internal reference finds modules by itself through `module_reference.py`, so a new module cannot be forgotten.
- **Look:** the `classic` theme with the responsive stylesheet of kp-sync. Long names wrap, and the sidebar scrolls on its own.
- **Commands:** `python tools/docs.py build` makes a fresh build that fails on any warning, including a broken type link; `--output PATH` chooses the folder. `python tools/docs.py serve --port 8000` shows it on `127.0.0.1` only.
- **No side effects:** importing the package or building the documentation opens no connection and reads no credentials.
- **Dependencies:** Sphinx (`>=8,<9`) is in the optional `docs` extra. Generated HTML is not committed. The source distribution contains everything needed to build it.
- kp-sync’s generated command reference is left out, because the library has no command line.

## Checks

CI fails if:

- a docstring is missing from public code or an argument is left out of `Args`, checked by ruff’s `D` rules with the Google convention (`D107`, for `__init__`, is off). Docstrings of internal code are checked in review.
- the strict build gives a warning, or does not work without a network
- a test of the generated HTML fails. It checks that `Form[str]`, an overload, a generator endpoint, and links to a library type and a standard library type appear as described above.
- an example in the guides fails. They run against `MockTransport`.
