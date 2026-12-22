Results and streams
===================

The return type decides how the response is read:

=============================================  =====================================
Type                                           Result
=============================================  =====================================
``None``                                       Nothing; the body is ignored
A model, ``List[Pet]``, ``Dict[str, int]``     JSON, converted
``Xml[Pet]``                                   XML, converted; see :doc:`xml`
``bytes``, ``str``                             The body
``Json[bytes]``, ``Json[str]``                 The string in a JSON body
`JsonObject <wirecall.JsonObject>`             JSON with attribute access
`Response <wirecall.Response>`                 The response itself
`Headers <wirecall.Headers>`                   The header fields
`WithResponse <wirecall.WithResponse>`         A result with its status and headers
`Lines <wirecall.Lines>`                       A stream of text lines
`Stream <wirecall.Stream>`                     A stream of bytes, text, JSON lines or
                                               server-sent events
`Paginated <wirecall.Paginated>`               A list that arrives in pages; see
                                               :doc:`pagination`
``ByteStream``, ``TextStream``                 A file object
=============================================  =====================================

An :doc:`asynchronous client <async>` uses `wirecall.AsyncResponse`, `wirecall.AsyncLines`
and `wirecall.AsyncStream` instead, and has no file objects.

.. setup
   from dataclasses import dataclass
   from typing import List, Optional
   from wirecall import *
   mock.on("GET", "/pets/1", json={"id": 1}).on("GET", "/pets/2", status=404)
   mock.on("GET", "/log", content=b"one\ntwo\n")
   mock.on("GET", "/events", content=b'{"id": 1}\n{"id": 2}\n')

Unions of models
----------------

`wirecall.Converter` chooses a member of a union by a field with different ``Literal``
values, or by a required field that only one model has. A union without either is an
error when the class is created. If the data does not have the ``Literal`` field, the
required field decides. With ``Converter(unions="best")``, all the models are
tried, and the one that declares most of the keys in the data wins.

Missing objects
---------------

``none_on`` turns a status into ``None``:

.. code-block:: python

   @dataclass
   class Pet:
       id: int

   class Pets(Client):
       @GET("/pets/{pet_id}", none_on=404)
       def get(self, pet_id: int) -> Optional[Pet]: ...

   api = Pets("https://api.example.com")
   assert api.get(1) == Pet(1)
   assert api.get(2) is None

It is never on by default, because a wrong base URL answers 404 too.

Answers that hide failures
--------------------------

Bulk endpoints, and those that answer ``207 Multi-Status``, can report a success although
some or all of the parts failed. The library cannot know where an API says so. Put a method
around such an endpoint that looks, and raises `PartialError`:

.. code-block:: python

   @dataclass
   class Outcome:
       id: str
       status: int

   @dataclass
   class BulkAnswer:
       items: List[Outcome]

   class Search(Client):
       base_url = "https://search.example.com"

       @POST("/_delete")
       def _delete(self, ids: Body[List[str]]) -> BulkAnswer: ...

       def delete(self, ids: List[str]) -> BulkAnswer:
           """Delete documents, and raise PartialError if some are still there."""
           answer = self._delete(ids)
           failed = [item for item in answer.items if item.status >= 400]
           if failed:
               raise PartialError(answer, failed)
           return answer

   mock.on("POST", "/_delete", json={"items": [{"id": "a", "status": 200}, {"id": "b", "status": 409}]})
   try:
       Search().delete(["a", "b"])
   except PartialError as error:
       assert [item.id for item in error.failures] == ["b"]
       assert len(error.result.items) == 2

Streams
-------

A stream holds its connection until it is exhausted or closed, so use it in a
``with`` block. Each line is available as soon as it has arrived:

.. code-block:: python

   class Logs(Client):
       @GET("/log", timeout=(5, None))  # may stay silent for long
       def tail(self) -> Lines: ...

       @GET("/events")
       def events(self) -> Stream[Pet]: ...  # one JSON object per line

   api = Logs("https://api.example.com")
   with api.tail() as lines:
       for line in lines:
           print(line)
   with api.events() as pets:
       assert pets.response.status_code == 200
       assert [pet.id for pet in pets] == [1, 2]

``response`` has the status and the headers of a stream.

If the connection breaks, the stream raises `wirecall.TransportError`. It never looks like a
normal end. A stream that has failed cannot go on, and reading it again raises a
`RuntimeError`. To try again, call the endpoint again, which opens a new stream.

Server-sent events
------------------

Many services report progress with server-sent events, and AI services send their answers with
them while they write. The items of such a stream are of the type `wirecall.Event`, with the type of
their data:

.. setup

   mock.on(
       "POST",
       "/chat",
       content=b'event: text\nid: 1\ndata: {"text": "Hi"}\n\ndata: {"text": "!"}\n\ndata: [DONE]\n\n',
       headers={"Content-Type": "text/event-stream"},
   )

.. code-block:: python

   @dataclass
   class Chunk:
       text: str

   @dataclass
   class Question:
       text: str

   class Assistant(Client):
       @POST("/chat", json={"stream": True}, timeout=(5, 300))
       def chat(self, question: Question) -> Stream[Event[Chunk]]: ...

   api = Assistant("https://api.example.com")
   with api.chat(Question("Hello?")) as events:
       text = "".join(event.data.text for event in events)
   assert text == "Hi!"

- The data is read as JSON. ``Event[str]`` gives the text as it is, and ``Event[Json[str]]`` a JSON
  string.
- ``event.event`` is the type of the event, and ``event.id`` the last id that the server gave.
- The data ``[DONE]`` ends a stream of JSON, because many services send it last.
- An answer with another media type is a `wirecall.DecodeError`.
- An event that was cut off at the end of the body is dropped, as the standard says.

Many services send events only if the body has ``"stream": true``. The option ``json`` puts such fixed
keys in the body, as ``query`` does in the URL.

wirecall does not connect again by itself, because that could repeat a request that costs money. If the
API supports it, send ``last_event_id`` of the stream in the header ``Last-Event-ID`` to go on from
there. It also counts an id that came without data, and so without an event.

The read timeout also counts between two events. Raise it, as above, for a service that can be
silent for long.
