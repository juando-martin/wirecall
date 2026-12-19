wirecall
========

Typed, declarative HTTP clients for Python. You declare the methods of an API
as stubs. Their signatures say what to send, and their return types say how to
read the answer.

.. code-block:: python

   class Pets(Service, path="/pet"):
       @GET("/{pet_id}")
       def get(self, pet_id: int) -> Pet: ...

.. toctree::
   :maxdepth: 2
   :caption: Guides

   getting-started
   parameters
   results
   generators
   sending
   testing

.. toctree::
   :maxdepth: 2
   :caption: Reference

   api
   extending
   internals
   contributing
