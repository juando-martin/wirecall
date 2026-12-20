Lists in pages
==============

Many endpoints return a long list in pages. Say with ``pagination`` how the pages are
linked, and return a `wirecall.Paginated` with the type of one item. The caller then just
loops over the items:

.. setup

   from dataclasses import dataclass
   from typing import Optional

   from wirecall import (
       GET, Client, CursorPages, LinkPages, NumberPages, OffsetPages, Paginated, AsyncClient,
       AsyncPaginated,
   )
   from wirecall.testing import AsyncMockTransport, MockResponse

   mock.on("GET", "/v1/customers", [
       MockResponse(json={"data": [{"id": "a"}, {"id": "b"}], "has_more": True, "total": 3}),
       MockResponse(json={"data": [{"id": "c"}], "has_more": False, "total": 3}),
   ])

.. code-block:: python

   @dataclass
   class Customer:
       id: str

   class Shop(Client):
       base_url = "https://api.example.com/v1"

       @GET(
           "/customers",
           pagination=CursorPages(
               "starting_after", next="data[-1].id", more="has_more", items="data"
           ),
       )
       def customers(self, *, limit: Optional[int] = None) -> Paginated[Customer]: ...

   api = Shop()
   ids = [customer.id for customer in api.customers(limit=2)]
   assert ids == ["a", "b", "c"]

Nothing is sent until the first item is asked for. Then each page is requested when the loop
reaches it, so you can stop at any time. Errors of the server are therefore raised in the loop,
not by the call. Each new loop sends the requests again; use ``list(...)`` to keep the items.

Each page is a request of its own, with :doc:`authentication, redirects and retries
<sending>`. The deadline counts for each page, and not for the time that your code needs
between them.

How the pages are linked
------------------------

=========================================================================  ==============================
Declaration                                                                The next page
=========================================================================  ==============================
``CursorPages("after", next="meta.next", items="data")``                   has the cursor at ``meta.next``
``CursorPages("after", next="data[-1].id", items="data")``                 begins after the last item
``CursorPages("cursor", next="next", into="body", items="data")``          gets the cursor in the JSON body
``LinkPages()``                                                            is in the header ``Link``, and
                                                                           the body is the list
``LinkPages(next="next", items="results")``                                has its URL at ``next``
``OffsetPages("offset", step="limit", total="total", items="data")``       begins after more items
``NumberPages("page", pages="total_pages", items="data")``                 has the next number
=========================================================================  ==============================

The first argument is the name of the parameter as the server calls it. The method does not need
this parameter, but with it a call can begin anywhere.

The other arguments are places in the JSON body, such as ``data``, ``meta.next`` or
``data[-1].id``. For keys that contain dots, use a tuple: ``("@odata.nextLink",)``.

- ``items`` is the place of the list. Without it, the body itself is the list.
- ``more`` is the place of a boolean that says whether there are more pages. Give it if the API
  has one, because it decides.
- ``may_omit_items=True`` is for servers that leave out an empty list. Otherwise a missing list is
  a `wirecall.DecodeError`.

Try a new declaration with a list of at least two pages. If the place of the cursor is wrong and
the API has no ``more``, the loop ends after the first page, because many APIs leave out the cursor
on the last one.

Whole pages
-----------

``pages()`` loops over the pages. ``page.response`` has the status, the headers and the rest of the
body:

.. setup

   mock.on("GET", "/v1/customers", [
       MockResponse(json={"data": [{"id": "a"}, {"id": "b"}], "has_more": True, "total": 3}),
       MockResponse(json={"data": [{"id": "c"}], "has_more": False, "total": 3}),
   ])

.. code-block:: python

   @dataclass
   class CustomerList:
       total: int

   pages = api.customers().pages()
   page = next(pages)
   assert len(page.items) == 2
   assert page.response.parse(CustomerList).total == 3

``page.next`` is what leads to the next page: a cursor, an offset, a number or a URL. Keep it to go
on later, also in another process:

.. code-block:: python

   for page in api.customers().pages(start=page.next):
       assert page.last
       assert page.items == [Customer("c")]

With a cursor or a URL, ``page.next`` can also be there on the last page, if the server sends it.
Some APIs use it to ask for what is new on the next day.

When something goes wrong
-------------------------

A `wirecall.PageError` says that the loop cannot go on:

- The same page came twice, so the loop would never end.
- The answer says that there are more pages, but not how to get them.
- The link leads to another server. Nothing is sent there. A link with ``http`` in place of
  ``https`` for the same server is opened with ``https``.

After any error, ``next()`` on the iterator of ``pages()`` asks for the same page again. To repeat
requests by itself, give the client a `wirecall.Retry`.

In asynchronous clients
-----------------------

The endpoint is a plain ``def`` that returns `wirecall.AsyncPaginated`. Loop with ``async for``,
without ``await`` or ``async with``. Each page is read into memory, so leaving the loop early
leaves no connection open:

.. setup

   import asyncio

   answer = MockResponse(json=[{"id": "a"}])
   mock = AsyncMockTransport().on("GET", "/v1/customers", answer)

.. code-block:: python

   class AsyncShop(AsyncClient):
       base_url = "https://api.example.com/v1"

       @GET("/customers", pagination=LinkPages())
       def customers(self) -> AsyncPaginated[Customer]: ...

   async def main(api):
       return [customer.id async for customer in api.customers()]

.. setup

   assert asyncio.run(main(AsyncShop(transport=mock))) == ["a"]
