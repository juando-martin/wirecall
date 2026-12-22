Testing a client
================

`wirecall.testing.MockTransport` answers without a network and records what was
sent:

.. setup
   from dataclasses import dataclass
   from typing import Optional
   from wirecall import *

.. code-block:: python

   from wirecall.testing import MockResponse, MockTransport, fake_clock

   class Api(Client):
       @GET("/ping")
       def ping(self) -> str: ...

   transport = MockTransport()
   transport.on("GET", "/ping", [MockResponse(503), MockResponse(json="pong")])
   api = Api("https://api.example.com", transport=transport, retry=Retry())

   with fake_clock() as clock:
       assert api.ping() == "pong"
   assert len(transport.requests) == 2
   assert len(clock.sleeps) == 1

Rate limits apply with a mock transport too. Use ``fake_clock()`` so that tests do not
wait, or turn the client's limit off with ``request_rate_limit=None``.

`wirecall.testing.AsyncMockTransport` does the same for an :doc:`asynchronous client
<async>`.

Example responses
-----------------

An endpoint can carry example responses, by status. A mock transport made with
``examples=True`` answers with them, so a test of code that calls many endpoints needs
no routes:

.. code-block:: python

   @dataclass
   class Pet:
       id: int
       name: str

   class Pets(Client):
       @GET("/pets/{pet_id}", examples={
           200: {"id": 1, "name": "Rex"},
           404: MockResponse(404, json={"title": "No such pet"}),
       })
       def get(self, pet_id: int) -> Pet: ...

   mock = MockTransport(examples=True)
   pets = Pets("https://api.example.com", transport=mock)
   assert pets.get(7).name == "Rex"           # the lowest 2xx example
   mock.use_example(pets.get, 404)            # later calls get this one
   try:
       pets.get(7)
   except NotFound as error:
       assert error.response.status_code == 404

- An example is the body as the server sends it, with the names on the wire, or a
  `wirecall.MockResponse` for other media types, headers or a stream in pieces.
  ``None`` is the JSON ``null``.
- A route of ``on()`` wins over an example. Without ``examples=True``, examples are not
  used, and a request without a route fails the test, as before.
- ``MockTransport(examples=EXAMPLES)`` adds examples by endpoint key, such as
  ``"GET /pets/{pet_id}"``, as the :doc:`generator <openapi>` writes them. They win over
  those of the decorators. `wirecall.Endpoint.key` gives the key of an endpoint.
- Only the first request of a call gets an example: a redirect, the next page of a
  :doc:`paginated <pagination>` result and what a generator sends later need routes.
- Examples are not checked when the class is created. ``check_examples(Pets)`` converts
  each one to the result type of its endpoint, or to its error model, and fails with a
  list of those that do not fit.

`wirecall.testing.ScriptServer` is a real server on 127.0.0.1 whose every byte is
up to the test. It can stall, send half a body, or hang up:

.. code-block:: python

   from wirecall.testing import ScriptServer

   def hangs_up(connection):
       connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\nhalf")

   with ScriptServer(hangs_up) as server, HttpxTransport() as real:
       try:
           Api(server.url, transport=real).ping()
       except TransportError:
           pass

Both forms of a client
----------------------

If you write a client in a synchronous and an :doc:`asynchronous <async>` form,
`wirecall.testing.assert_same_api` checks that they have the same endpoints, and lists
every difference:

.. code-block:: python

   from wirecall.testing import assert_same_api

   class Users(Client):
       @GET("/users/{name}", none_on=404)
       def get(self, name: str, details: bool = False) -> Optional[str]: ...

       @GET("/log")
       def log(self) -> Lines: ...

   class AsyncUsers(AsyncClient):
       @GET("/users/{name}", none_on=404)
       async def get(self, name: str, details: bool = True) -> Optional[str]: ...

       @GET("/log")
       def log(self) -> AsyncLines: ...

   try:
       assert_same_api(Users, AsyncUsers)
   except AssertionError as error:
       assert "get: parameter 'details': default: False in the sync form" in str(error)

It knows the differences that the asynchronous form needs, such as
`AsyncLines <wirecall.AsyncLines>` for `Lines <wirecall.Lines>`, or a plain method in place
of a generator. It also compares the settings of the classes, such as ``headers`` and
``retry``. It does not compare other methods, or how the converters treat models.

Reference
---------

.. automodule:: wirecall.testing
   :members:
   :inherited-members:
   :exclude-members: MockResponse

`wirecall.MockResponse` is importable from here too.
