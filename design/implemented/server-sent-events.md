# Server-sent events

Dec 20, 2026 · implemented in version 0.4.0; `last_event_id` in 0.6.0

APIs send [server-sent events](https://html.spec.whatwg.org/multipage/server-sent-events.html) to
report progress, and AI services to send an answer while it is written. wirecall reads them as the
items of a stream:

```python
class Chat(Service, path="/chat"):
    @POST("/completions", json={"stream": True})
    def stream(self, request: ChatRequest) -> Stream[Event[Chunk]]: ...

with api.chat.stream(request) as events:
    for event in events:
        print(event.data.text)
```

In async clients it is `AsyncStream[Event[Chunk]]`, opened with `async with` like every stream.

## The event

```python
@dataclass(frozen=True)
class Event(Generic[T]):
    data: T
    event: str = "message"      # the type of the event
    id: Optional[str] = None    # the last id that the server has given
    retry: Optional[int] = None # milliseconds to wait before connecting again, if it says so
```

`Event` is only an item of a stream. Anywhere else it is an error when the class is created.

| Item type | `data` |
| --- | --- |
| `Event[str]` | The text as it is |
| `Event[Json[str]]` | A JSON string |
| `Event[Model]`, `Event[Union[A, B]]`, `Event[Any]` | JSON read by the converter |

`Stream[Model]` keeps its meaning, one JSON value per line. Choosing by the media type of the answer
would hide which header the request needs.

## Reading

The rules are those of the standard:

- Lines end with `\n`, `\r\n` or `\r`, also if `\r\n` arrives in two pieces. An event is given out as
  soon as its empty line has arrived: after a `\r`, the decoder does not wait to see whether a `\n`
  follows.
- The text is UTF-8, whatever the header says. One byte order mark at the start is skipped.
- Several `data` lines are joined with `\n`. One space after the colon is removed. Comments and
  unknown fields are ignored. An `id` with a NUL and a `retry` that is not a number are ignored.
- An id stays valid for the events after it. A block without `data` gives no event, but its id counts
  for the next one. If the stream breaks before that, the older id is still right to go on with,
  because no event came in between.
- **An event without its empty line at the end of the body is dropped.** It may have been cut off.

Beyond the standard:

- **`[DONE]` ends the stream**, if the data is JSON. OpenAI began this, and many services copy it. It
  is not valid JSON, so it can mean nothing else. The stream stops reading and closes the
  connection then, because a server may keep it open. For this a decoder can say that it is finished,
  which both kinds of stream check after each item. With `Event[str]` it is an ordinary event.
- **Another media type is a `DecodeError`.** An answer in JSON has no events, and the loop would
  end without a word. A missing `Content-Type` is accepted, and so is 204, which has none.
- `max_line_length` limits each line, also comments and unknown fields, and the data of a whole event,
  or many short lines could fill the memory.
- Data that does not fit the type is a `DecodeError` with the number of the event. As in
  [other streams](results.md), reading on is then an error.

## No automatic reconnection

Browsers connect again by themselves. wirecall does not: it could pay for an AI answer twice, or
miss events when the server does not support it. If a stream breaks, the loop raises
`TransportError`. The caller can go on where the API allows it:

```python
@GET("/events")
def events(self, *, last_id: Annotated[Optional[str], HeaderParam("Last-Event-ID")] = None) -> Stream[Event[Job]]: ...
```

`last_event_id` of the stream is the id to send. It also counts a block with an id and no data,
which yields no event, as browsers do:

```python
with api.events() as events:
    for event in events:
        ...
# after a TransportError: api.events(last_id=events.last_event_id)
```

Retries before the first answer work as in every call.

**Silence:** the read timeout, 30 seconds by default, also applies between events. Comments that
servers send to keep the connection alive count as data. For a service that thinks for long, set
`timeout=(5, 300)`.

## Fixed keys in a JSON body

Most AI services decide by a key of the request, `"stream": true`, what they answer. The result type
of a method is fixed, so the key must be too. The new option `json={"stream": True}` is for bodies
what `query=` is for the query: fixed keys, put into the JSON object that the arguments make. They win
over the arguments. Without a body parameter, they are the body. With a form, a raw body or a body
that is not an object, it is an error. So it is with `GET` and `HEAD`, which have `query`.

## In the generator

1. **Data or envelope.** Some definitions describe the data of an event, and others the whole event.
   It is an envelope if it comes from `itemSchema` of OpenAPI 3.2, or if all its variants are objects
   with `data` and with `event` or `id`. They may have other properties only if `event` has one fixed
   value, as in the definition of OpenAI. The type of `data` is then used; for several events, the
   `Union`. With `contentMediaType: application/json` it is the one of `contentSchema`.
   Without `itemSchema` this is a guess, because the data itself could look like that. So the command
   notes it, and `events = "data"` or `"envelope"` in the settings of the operation decides it.
2. **Text.** Without a schema, or with a plain string, it is `Event[str]`.
3. **`[DONE]`** as a constant in the definition is left out of the type.
4. **An endpoint with JSON and events gets two methods:** `create` and `create_stream`. 14 of the 15
   endpoints of OpenAI are like this, and version 0.3.0 could only read their JSON.
   - If the body or the query has a boolean `stream`, both methods fix it, `False` in the first and
     `True` in the second, and neither has it as a parameter. A field of a model stays, but the fixed
     key wins. In a form it stays too, with only one possible value.
   - If `stream` can only be true, there is only the method for the events, and a note if an answer in
     JSON is left out.
   - Without such a property, the `Accept` header makes the difference.
   - `result_media` in the settings of an operation chooses one, and then there is only one method. It
     is not the setting `media`, which chooses the body of the request.
5. An endpoint with events only returns `Stream[Event[...]]` in place of `Lines`. Clients that are
   generated again have to adapt.

**Known limit:** the type of `data` does not depend on the name of the event. `Event[Union[Thread, Run]]` is read by
the rules for unions, which fit OpenAI, because its objects name their type. If the models of an API look alike, use `Event[str]` or `Event[Any]`,
and choose by `event.event`. Types by event name can be added later without changing this.

## Tests

`MockTransport` answers events as `content=b"data: ..."` with their `Content-Type`.
`ScriptServer` sends them in pieces, cut at every place, and stalls after an event to show that it is
given out at once.
