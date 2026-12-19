# Background: prior art, strengths and risks

The idea is sound and proven: several Python libraries already use this pattern. What sets this design apart is the generator body, which puts the whole exchange with the server in one typed method. Its main risks are static typing and how much the defaults infer.

## Prior art

| Library | Style | HTTP backends | Worth borrowing |
| --- | --- | --- | --- |
| [Uplink](https://pypi.org/project/uplink/) | `Consumer` class; `@get` plus `Path`/`Query` annotations; Retrofit-inspired | Requests, aiohttp, Twisted | Pluggable converters; response and error handler hooks |
| [descanso](https://pypi.org/project/descanso/) (formerly dataclass-rest) | `@rest.get` on methods; body ignored; type hints required | requests, aiohttp | Body parameter named `body` by convention; a separate factory for serialization |
| [decorest](https://pypi.org/project/decorest/) | `@GET` plus stacked `@query`, `@header`, `@body` decorators | requests, httpx | Backend chosen per client; a decorator value can be overridden per call |
| [meatie](https://pypi.org/project/meatie/) | `@endpoint` on typed stubs | requests, httpx, aiohttp | Retries, rate limiting and caching as endpoint options |
| [mxhttp](https://pypi.org/project/mxhttp/) | Annotated stubs; return type drives decoding, with streaming and SSE support | httpx | Import-time checks of marker and type combinations; `Response[T]` wrapper |
| [ahttp-client](https://pypi.org/project/ahttp-client/) | `@get` with `Annotated` parameters; body receives the response; before/after hooks | aiohttp, httpx, requests | mypy plugin; explicit opt-in to retry unsafe methods |
| [rapid-api-client](https://pypi.org/project/rapid-api-client/) | Decorators and annotations over pydantic | httpx | One API for sync and async methods |

Typed stubs, return-type decoding, retries and streaming therefore all exist elsewhere; mxhttp is the closest competitor. In the documentation pages we read for these libraries we found no equivalent of the generator body, so that is the feature to lead with. It still has to earn its place, so the first milestone compared it with plain wrapper methods on real cases; see [the outcome](generators.md).

## Strengths

- The signature is ordinary Python, so the generated client documents itself and shows up in IDE completion.
- Behaviour comes from type hints, which authors already write for models.
- The generator mode covers token refresh, signing, caching, fallbacks and custom error handling without a separate middleware system.
- Choosing behaviour by return type keeps streaming opt-in and explicit.

## Risks and how the design answers them

| Area | Risk | Answer |
| --- | --- | --- |
| Static typing | Stubs and generators each break a type-checker rule if designed carelessly. | `response.parse()` and `Stream[T]` (see [Typing](typing.md)). The tests check them under mypy and pyright. |
| Stub detection | Bytecode alone confuses `return 5` with a docstring-only body. | Compare bytecode, names and constants. A body that does something and is not a generator is an import error. |
| Backend coupling | Exposing backend types would make a second backend a breaking change. The split of httpx into httpx and httpx2 shows how quickly that can matter. | Own `Request`, `Response` and exceptions behind a `Transport`. |
| Scope | The core grows with every new return type or parameter kind. | Markers and readers are extension points (see [Extension points](endpoints.md#extension-points)), so additions can live in separate packages. |
| Body inference | A POST with only simple parameters sends a query string, which surprises form-based APIs. | One rule based on the type alone; `Form[...]` and `Body[...]` say otherwise. |
| Converter scope | A home-made converter grows without end. | A small built-in converter behind a protocol, plus pydantic and cattrs adapters. |
| Resource leaks | A stream that is never iterated keeps its connection open. | Every stream supports `close()` and `with`, and closes on garbage collection as a last resort. Async streams cannot rely on that, so they need `async with`. |
