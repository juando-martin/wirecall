Plain methods and generators
============================

.. setup
   from dataclasses import dataclass
   from typing import Dict, Generator, Optional
   from wirecall import *
   from wirecall.testing import MockResponse
   mock.on("GET", "/inventory", json={"sold": 3})
   mock.on("GET", "/report", [MockResponse(202), MockResponse(json={"id": 1})])

In an :doc:`asynchronous client <async>`, only the part on plain methods applies, because
generators exist only in synchronous clients.

Start with a plain method. A method without a decorator is ordinary Python. It can
check arguments, cache, compute a value, or combine endpoints:

.. code-block:: python

   class Store(Client):
       @GET("/inventory")
       def _inventory(self, x_trace_id: Header[str]) -> Dict[str, int]: ...

       def inventory(self) -> Dict[str, int]:
           """Return how many pets have each status."""
           return self._inventory(x_trace_id="t-1")

   assert Store("https://api.example.com").inventory() == {"sold": 3}

Use a generator when one endpoint needs the raw response, or several requests
under one deadline. It receives the finished request, yields it, and gets the
response before its status is checked:

.. code-block:: python

   @dataclass
   class Report:
       id: int

   class Reports(Client):
       @GET("/report", deadline=300)
       def report(
           self, *, request: Request = INJECTED
       ) -> Generator[Request, Response, Report]:
           """Wait until the report is ready, and return it."""
           response = yield request
           while response.status_code == 202:
               response.wait(default=0.01)
               response = yield request
           return response.parse(Report)

   assert Reports("https://api.example.com").report() == Report(1)

* Callers do not see ``request``, and the result type is the last argument of
  ``Generator``.
* `Response.parse <wirecall.Response.parse>` checks the status and reads the body
  as any result type. Pass ``check=False`` to read an error body.
* `Response.wait <wirecall.Response.wait>` follows ``Retry-After`` and respects the
  deadline.
* A transport error is raised at the ``yield``, so ``try`` and ``except`` work.
* Credentials are added later, so the generator never sees them in ``request``.
