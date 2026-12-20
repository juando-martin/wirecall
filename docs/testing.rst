Testing a client
================

`wirecall.testing.MockTransport` answers without a network and records what was
sent:

.. setup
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
