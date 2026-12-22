# Generators or plain methods?

Dec 19, 2026 · outcome of milestone 1

The design asked for three real cases written both ways before building more,
and for generator mode to be redesigned if it was no clearer. The code is in
`tests/test_comparison.py`, and both versions pass the same tests. It was
confirmed while designing [async clients](async.md): generators stay in
sync clients.

| Case | Generator | Plain method | Better |
| --- | --- | --- | --- |
| Polling | One endpoint. One deadline covers every attempt. | Two methods and `raise_for_status=False`. Each attempt has its own deadline, so nothing limits the loop. | Generator |
| Fallback | Edits the URL by hand. | Two endpoints and `try`/`except`; both stay discoverable. | Plain method |
| Edited request | Sets a header on the request. | Passes the value to a `Header[...]` parameter. | Plain method, slightly |

## Decision

Keep generator mode as designed.

- Polling is clearly better with it. A plain method that calls endpoints has no
  shared deadline. One that sends the request of `build_request()` again does, as
  [async clients](async.md#logic-around-a-request) do, but it needs a second method.
- The same holds for what the test suite also covers: deciding on a redirect,
  and reading an error body as another type.
- `response.parse()` passes mypy and pyright in strict mode. Only
  `parse(Optional[X])` needs an intermediate variable, as the design says.

The documentation should present plain methods first, and generators for the
cases that need the raw response or several sends in one call.
