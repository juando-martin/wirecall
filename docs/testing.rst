Testing a client
================

`wirecall.testing.MockTransport` answers without a network and records what was
sent:

.. setup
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

Reference
---------

.. automodule:: wirecall.testing
   :members:
