Caching
=======

.. setup
   from dataclasses import dataclass
   from contextvars import ContextVar
   from typing import List
   from wirecall import *
   mock.on("GET", "/countries", json=["Peru"]).on("GET", "/stock/1", json=3)
   mock.on("GET", "/pets", json=["Rex"]).on("PUT", "/pets/1")
   current_user = ContextVar("current_user", default="ana")

A client can keep the answers of ``GET`` requests and use them again. It is off until you
set ``cache``:

.. code-block:: python

   class Shop(Client):
       cache = Cache()  # follow what the server says

       @GET("/countries", cache=Cache(ttl=3600))  # or keep it for an hour
       def countries(self) -> List[str]: ...

       @GET("/stock/{item_id}", cache=None)  # never
       def stock(self, item_id: int) -> int: ...

       @GET("/pets")
       def pets(self, page: int = 1) -> List[str]: ...

       @PUT("/pets/{pet_id}")
       def rename(self, pet_id: int, name: Body[str]) -> None: ...

   shop = Shop("https://api.example.com")
   shop.countries()
   shop.countries()  # sends nothing

The answers are in memory and belong to one client and its copies from ``with_options()``. It is
the same in an :doc:`asynchronous client <async>`.

.. warning::

   **A change forgets the answers of its own path only.** After ``PUT /pets/1``, the list at
   ``/pets`` can still show the old name, because wirecall does not know how paths belong
   together. There are three ways around it:

   - call ``clear_cache(shop, "/pets")`` after the change;
   - give the list a short ``ttl``;
   - declare the list with ``cache=None``.

.. code-block:: python

   shop.rename(1, "Max")
   clear_cache(shop, "/pets")  # the list, on all its pages

How long answers are used
-------------------------

``Cache()`` follows the headers of the server: ``Cache-Control``, ``Expires`` and ``Age``. When an
answer is old but has an ``ETag`` or ``Last-Modified``, the client asks whether it has changed. If
the server says no (304), the kept body is used. An answer without any of these headers is not kept.

``Cache(ttl=60)`` uses each answer for 60 seconds, whatever the server says, except ``no-store``.
Changes that others make are not seen in that time. To ask again now, use ``ttl=0``:

.. code-block:: python

   shop.with_options(cache=Cache(ttl=0)).countries()

`wirecall.wait_until` always asks the server, because it waits for something new.

Only answers with status 200 are kept, and not those that set cookies or came after a redirect. If
the server cannot be reached, the call fails; an old answer never takes its place. A request with
a header of its own for this, such as ``Cache-Control`` or ``If-None-Match``, goes past the cache.

Streams are never kept. ``Paginated`` results use a cache only if their own endpoint has it, because
pages of different ages can repeat or miss items. Generators never do.

Several users
-------------

Answers are kept apart by URL, by every header that you send, and by the ``auth`` object. So a copy
from ``with_options(auth=...)`` never gets the answers of another account.

Two endpoints with one URL share an answer only if they ask for the same media type. One that
returns a `wirecall.Response` accepts any, so it has its own.

That is not enough if one ``auth`` object sends the credentials of different users: `BearerAuth
<wirecall.BearerAuth>` with a function, an ``auth`` class of your own, or a
`wirecall.HttpxTransport` that keeps cookies. The client then raises a ``TypeError`` until you say whose answers they are:

.. code-block:: python

   shop = Shop(
       "https://api.example.com",
       auth=BearerAuth(lambda: f"token of {current_user.get()}"),
       cache=Cache(key=lambda request: current_user.get()),
   )
   shop.countries()

The text must differ whenever the answers may: for each user, and also for each tenant or set of
permissions, if a user has several. A ``Cache`` without ``key``, such as the ``Cache(ttl=3600)``
above, takes the one of the service or the client.

.. warning::

   A transport of your own that keeps cookies, or that passes requests to one that does, must have
   the attribute ``keeps_cookies = True``. Without it the client cannot know, and one user could get
   the answers of another.

Looking inside
--------------

``response.from_cache`` tells where a `wirecall.Response` came from, and the :ref:`log <logging>`
has a line for each answer from the cache. `wirecall.cache_info` gives an overview:

.. code-block:: python

   info = cache_info(shop)
   print(info.hits, info.revalidated, info.misses)
   for entry in info.entries:
       print(entry.url, entry.age, entry.size)

`wirecall.clear_cache` forgets one path, or everything if you give none, and returns how many
answers that were. The path is written with real values, as in ``"/users/5/orders"``.

The answers take at most 16 MiB; set ``cache_size`` on the client for another limit. The ones unused
for longest go first.

Rate limits, retries and tokens are not used for a kept answer, and in tests a mock transport sees
only what is really sent. To keep answers on disk, pass an ``httpx2.Client`` with a caching
transport to `wirecall.HttpxTransport`.
