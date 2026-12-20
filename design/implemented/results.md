# Results and streams

The return annotation decides how the response is read and whether it is streamed. The status check runs first, except in a generator, which checks when it calls `parse()`.

| Annotation | Result | Streamed |
| --- | --- | --- |
| `None` | Nothing; a short body is read so that the connection can be reused, and a long one closes it | No |
| *(no annotation)* | JSON if the response is JSON, `str` for `text/*`, otherwise `bytes`; an empty body gives `None`. On HEAD, `Headers`. | No |
| `Response` | The library’s `Response`; add `raise_for_status=False` to inspect errors | Only with `stream=True` |
| `Headers` | The response headers; the usual choice for HEAD | No |
| `WithResponse[T]` | `.data` read as `T`, plus `.status_code`, `.headers` and `.url` | As `T` |
| `bytes` | `content` | No |
| `str` | Text decoded with the Content-Type charset, UTF-8 as fallback; empty body gives `""`; a JSON string value is unquoted | No |
| `int`, `float`, `bool`, `Decimal` | Parsed from JSON or from a plain-text body | No |
| `dict`, `list` | Parsed JSON | No |
| `JsonObject` | Read-only mapping with attribute access; nested objects are `JsonObject`, arrays are tuples. Keys named like a mapping method, such as `items`, need `obj["items"]`. | No |
| A model, `List[Model]`, `Optional[Model]`, `Union[...]`, `Dict[str, Model]` | JSON structured by the converter | No |
| `Lines` | Stream of decoded lines | Yes |
| `Stream[bytes]`, `Stream[str]` | Stream of raw or decoded chunks of `chunk_size` | Yes |
| `Stream[Model]` | NDJSON: one model per non-empty line | Yes |
| `Stream[Event[T]]` | [Server-sent events](server-sent-events.md), with their data read as `T` | Yes |
| `Paginated[T]` | The items of a [list in pages](pagination.md), with the option `pagination`. It sends a request for each page | No |
| `ByteStream` (`io.BufferedReader`) | File-like object over the decompressed body | Yes |
| `TextStream` (`io.TextIOWrapper`) | Same, decoded with the response charset | Yes |

[Async clients](async.md#the-two-forms) have `AsyncResponse`, `AsyncLines`, `AsyncStream[T]` and `AsyncPaginated[T]` instead, and no file-like objects.

## Rules shared by all rows

- **JSON detection:** `application/json` or any `+json` media type. When the annotation requires JSON, the body is parsed whatever its media type, because many servers mislabel it.
- **NDJSON** media types are not checked, for the same reason. Those of server-sent events are, because a JSON answer would look like a stream without events.
- **Charset:** the `charset` parameter of Content-Type, else UTF-8. ISO-8859-1 is not assumed for `text/*`.
- **Empty body:** gives `None` if the annotation allows `None`; otherwise, apart from `str`, `bytes` and `Stream`, it raises `DecodeError`.
- **Size limit:** `max_response_size` on the client limits bodies read into memory; by default there is no limit. Streams have no total limit, but `max_line_length` (default 10 MiB) limits each line of `Lines`, `Stream[Model]` and `iter_lines()`, so a server that never ends a line cannot exhaust memory. Both count bytes after decompression and raise `ResponseTooLarge`. Error bodies are read up to 1 MiB.
- **Status check:** 4xx and 5xx raise `HTTPError`, and so does a 3xx that was not followed, such as `304 Not Modified`, unless a stub sets `follow_redirects=False`. In a generator, `parse()` always rejects a 3xx.
- **HEAD** has no body, so only `Headers`, `Response`, `None` and `WithResponse[None]` are allowed, or `Optional` forms of these with `none_on`.
- **`none_on`** turns the listed 4xx statuses, or 304, into `None` before the status check and before `errors` applies. The annotation must allow `None`, or it is an import-time error. With `WithResponse[Optional[T]]`, `.data` is `None`. On `-> None` it makes a DELETE of something already gone succeed. It is not allowed on generators, which can test the status themselves. A wrong base URL also answers 404, so the option is never on by default.
- **Streams own the connection.** They close it when exhausted, on `close()`, at the end of a `with` block, or when garbage-collected. `Stream.response` gives the status and the headers.
- **`raise_for_status=False`** with any annotation other than `Response` is an import-time error, because an error body would otherwise be read as the success model.
- **`Iterator[...]`** is rejected at import time with a message naming `Stream[...]`. An `Iterator` has no `close()` or `with` support for type checkers.
- **Unknown annotations** fall through to the converter, so new model systems need only a converter adapter. A type the converter cannot handle is an import-time error.

```python
@GET("/log")
def tail(self) -> Lines: ...

with api.logs.tail() as lines:
    for line in lines: ...
```

## Streaming rules

- **Prompt delivery.** `Lines` and `Stream[Model]` yield each line as soon as it has arrived in full. They never wait for a buffer to fill, which live logs depend on.
- **`chunk_size` is a maximum.** `Stream[bytes]` and `Stream[str]` yield whatever has arrived, up to that size, and never an empty chunk. `Stream[str]` never splits a character between chunks.
- **Line endings.** `Lines` and `Stream[Model]` split on `\n` and `\r\n` only (server-sent events also on `\r`, by their standard), and strip them, even when `\r\n` arrives in two pieces. `str.splitlines()` is not used, because it also splits on characters such as U+2028, which may appear inside JSON strings. A last line without a line ending is still yielded. `TextStream` also does not split on a lone `\r`, but it keeps line endings, as files do.
- **Broken connections.** A stream cut off before the end of the body raises `TransportError`; it never looks like a normal end. Lines completed before the break are yielded first, and a partial last line is discarded. Reading on after any error raises a `RuntimeError`, also in `ByteStream` and `TextStream`, so that code which catches the first one cannot mistake lost data for the end. It is not a `TransportError`, because a loop that catches those and reads on would never end. Only a real end or `close()` ends a stream normally.
- **Bad items.** A line that is not valid JSON or does not fit the model raises `DecodeError` at that item, with its line number, and closes the stream. The items after it are lost, so reading on raises a `RuntimeError`.
- **Transfer encoding is invisible.** `Transfer-Encoding: chunked` is decoded by the transport, and its chunk boundaries are not exposed, because proxies may change them.

The read timeout also applies between pieces of a stream. An endpoint that can stay silent for long needs `timeout=(5, None)`.
