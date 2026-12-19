Results and streams
===================

The return type decides how the response is read:

=============================================  =====================================
Type                                           Result
=============================================  =====================================
``None``                                       Nothing; the body is ignored
A model, ``List[Pet]``, ``Dict[str, int]``     JSON, converted
``bytes``, ``str``                             The body
``Json[bytes]``, ``Json[str]``                 The string in a JSON body
`JsonObject <wirecall.JsonObject>`             JSON with attribute access
`Response <wirecall.Response>`                 The response itself
`Headers <wirecall.Headers>`                   The header fields
`WithResponse <wirecall.WithResponse>`         A result with its status and headers
`Lines <wirecall.Lines>`                       A stream of text lines
`Stream <wirecall.Stream>`                     A stream of bytes, text or JSON lines
``ByteStream``, ``TextStream``                 A file object
=============================================  =====================================

An :doc:`asynchronous client <async>` uses `wirecall.AsyncResponse`, `wirecall.AsyncLines`
and `wirecall.AsyncStream` instead, and has no file objects.

.. setup
   from dataclasses import dataclass
   from typing import Optional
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
