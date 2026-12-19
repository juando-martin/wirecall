Extending the library
=====================

.. setup
   from typing import Annotated
   from wirecall import *
   mock.on("GET", "/shout", content=b"hello")

These interfaces are provisional until an add-on outside the library uses them.

A new kind of parameter derives from `wirecall.ParamMarker`. A new kind of result
has a reader, which comes from the type itself through a ``__reader__`` class
method, or from `wirecall.ReadWith`:

.. code-block:: python

   class CookieParam(ParamMarker):
       def apply(self, request, value):
           request.set_header("Cookie", f"{request.param.name}={value}", secret=True)

   class Shouting:
       stream = False
       accept = "text/plain"

       def read(self, response, context):
           return response.text.upper()

   class Api(Client):
       @GET("/shout")
       def shout(self, session: Annotated[str, CookieParam()]) -> Annotated[str, ReadWith(Shouting())]: ...

   assert Api("https://api.example.com").shout("abc") == "HELLO"

A reader with ``stream = True`` gets a response whose body is unread, and its
result has to close it. Such readers work only in synchronous clients. Other readers work
in both kinds. In an asynchronous client they get a `wirecall.AsyncResponse` whose body has
been read, so ``content``, ``text`` and ``json()`` need no ``await``.

Reference
---------

.. autoclass:: wirecall.ParamMarker
   :members:

.. autoclass:: wirecall.ParamInfo
   :members:

.. autoclass:: wirecall.RequestBuilder
   :members:

.. autoclass:: wirecall.Reader
   :members:

.. autoclass:: wirecall.ReadContext
   :members:

.. autoclass:: wirecall.ReadWith
   :members:
