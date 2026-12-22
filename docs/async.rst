Asynchronous clients
====================

`wirecall.AsyncClient` and `wirecall.AsyncService` work like `wirecall.Client` and
`wirecall.Service`. Write the endpoints with ``async def``, and await the calls.
Decorators, markers, options, models and converters are the same:

.. code-block:: python

   import asyncio
   from dataclasses import dataclass
   from typing import Optional

   from wirecall import GET, POST, AsyncClient, AsyncService, service
   from wirecall.testing import AsyncMockTransport, MockResponse

   @dataclass
   class Pet:
       id: int
       name: str

   class AsyncPets(AsyncService, path="/pet"):
       @GET("/{pet_id}", none_on=404)
       async def get(self, pet_id: int) -> Optional[Pet]:
           """Return a pet, or None if it does not exist."""
           ...

       @POST()
       async def add(self, pet: Pet) -> Pet: ...

   class AsyncPetStore(AsyncClient):
       pets = service(AsyncPets)

   mock = AsyncMockTransport()
   mock.on("GET", "/v2/pet/1", json={"id": 1, "name": "Rex"})
   mock.on("GET", "/v2/pet/2", status=404)

   async def main():
       async with AsyncPetStore("https://petstore.example.com/v2", transport=mock) as api:
           rex, nobody = await asyncio.gather(api.pets.get(1), api.pets.get(2))
           assert rex.name == "Rex" and nobody is None

   asyncio.run(main())

Retries, redirects, authentication, deadlines and errors follow the same rules, because
both kinds of client run the same code.

What is different
-----------------

- **No generators.** For an endpoint that needs several requests, write a plain
  ``async def`` method without a decorator, and call other endpoints from it, or send one
  request several times; see below.
- **Streams** are opened with ``async with``; see below.
- **The response of an error** is a `wirecall.BaseResponse`, whose body has been read.
- **Token functions** can be async; see below.
- **One event loop.** Tasks can share a client, but it cannot be kept between two calls
  of ``asyncio.run()``.

Logic around a request
----------------------

To look at a response before its status is checked, to change a request, or to send it again,
declare a private endpoint. `wirecall.build_request` makes its request, and ``send()`` of the
client sends it. Here the server says in which region an account lives:

.. code-block:: python

   from wirecall import build_request

   class AsyncAccounts(AsyncClient):
       @GET("/accounts/{account_id}", deadline=60)
       async def _account(self, account_id: int) -> Pet: ...

       async def account(self, account_id: int) -> Pet:
           request = build_request(self._account, account_id)
           response = await self.send(request, stream=False)
           if response.status_code == 421:
               request.headers["X-Region"] = response.headers["X-Region"]
               response = await self.send(request, stream=False)
           return response.parse(Pet)

   mock.on("GET", "/accounts/1", [
       MockResponse(421, headers={"X-Region": "eu"}),
       MockResponse(json={"id": 1, "name": "Eva"}),
   ])
   api = AsyncAccounts("https://api.example.com", transport=mock)
   assert asyncio.run(api.account(1)).name == "Eva"
   assert mock.requests[-1].headers["X-Region"] == "eu"

- In a service, use ``self.client.send()``.
- The deadline starts in ``build_request()`` and covers all the sends.
- ``parse()`` checks the status and reads the body. ``parse(..., check=False)`` reads an error
  body too, but only its first MiB. For larger ones, let the private endpoint return
  `wirecall.AsyncResponse`, with ``raise_for_status=False``.
- Retries follow the method that is sent. If you change a ``GET`` to a ``POST``, it is not
  repeated.
- To wait until a job is done, `wirecall.async_wait_until` is shorter.

Streams
-------

Declare a stream with a plain ``def`` that returns an `wirecall.AsyncStream` or
`wirecall.AsyncLines`. The request is sent when you enter ``async with``:

.. code-block:: python

   from wirecall import AsyncLines, AsyncResponse, AsyncStream, NotFound

   class AsyncFeeds(AsyncClient):
       @GET("/events")
       def events(self) -> AsyncStream[Pet]: ...  # one JSON object per line

       @GET("/log")
       def log(self) -> AsyncLines: ...

       @GET("/export", stream=True)
       def export(self) -> AsyncResponse: ...  # read it yourself

   mock.on("GET", "/events", content=b'{"id": 1, "name": "Rex"}\n{"id": 2, "name": "Max"}\n')
   mock.on("GET", "/log", status=404)
   mock.on("GET", "/export", content=[b"a,b", b"1,2"])
   api = AsyncFeeds("https://feeds.example.com", transport=mock)

   async def follow():
       async with api.events() as events:
           assert events.response.status_code == 200
           names = [pet.name async for pet in events]
       try:
           async with api.log() as log:
               print([line async for line in log])
       except NotFound:
           names.append("no log")
       async with api.export() as response:
           size = sum([len(piece) async for piece in response.iter_bytes()])
       return names, size

   assert asyncio.run(follow()) == (["Rex", "Max", "no log"], 6)

- Leaving the block closes the connection. A stream that is not entered sends nothing, and
  iterating over it raises an error.
- ``none_on`` and `wirecall.WithResponse` do not work with streams. Catch
  `wirecall.NotFound`, and use ``events.response``.
- A stream cannot go on after an error, as in synchronous clients, or after a timeout inside
  it. Asking for the next item then raises a `RuntimeError`, so open a new stream. To notice a silent server, use the read timeout.
- A deadline covers the time from entering the block until the response starts.
- ``async with api.stream("GET", "/log", returns=AsyncLines) as log`` opens a stream
  without declaring an endpoint.

Uploads
-------

Paths and files work as in synchronous clients, and are read in a worker thread. A raw body
can also be an async iterable of bytes. One that can be read only once, such as a generator,
is never sent again:

.. code-block:: python

   from typing import AsyncIterable

   from wirecall import Body

   class AsyncFiles(AsyncClient):
       @POST("/upload")
       async def upload(self, data: Body[AsyncIterable[bytes]]) -> None: ...

   async def rows():
       yield b"1,2\n"
       yield b"3,4\n"

   mock.on("POST", "/upload")
   asyncio.run(AsyncFiles("https://files.example.com", transport=mock).upload(rows()))
   assert mock.requests[-1].content == b"1,2\n3,4\n"

Tokens
------

`wirecall.RefreshingAuth` and `wirecall.BearerAuth` accept async functions, also an endpoint
of the same client that has ``auth=None``:

.. code-block:: python

   from wirecall import RefreshingAuth

   class AsyncApi(AsyncClient):
       @POST("/login", auth=None)
       async def log_in(self) -> str: ...

       @GET("/me")
       async def me(self) -> str: ...

   mock.on("POST", "/login", content=b"tok").on("GET", "/me", content=b"Eva")
   api = AsyncApi("https://api.example.com", transport=mock)
   api.auth = RefreshingAuth(api.log_in)
   assert asyncio.run(api.me()) == "Eva"
   assert mock.requests[-1].headers["Authorization"] == "Bearer tok"

One task fetches the token while the others wait. If a call runs into its deadline or is
cancelled, the fetch goes on, and later calls use its token. A function that never returns
would hold up all of them, so give it a timeout. Endpoints have one by default.

`wirecall.RefreshingAuth` runs a function that is not async in a worker thread, of a small
pool of its own, so it may wait for the event loop with ``anyio.from_thread.run()``.
`wirecall.BearerAuth` calls it directly, so there it must not block.

Your own auth class can wait in ``async_flow()``, an async generator that asynchronous
clients use instead of ``flow()``; see `wirecall.AsyncAuth`.

Both forms of a client
----------------------

Type checkers cannot derive one form from the other, so a client with both forms declares
each endpoint twice. Put the models in a module that both use, and prefix the asynchronous
classes with ``Async``. These are all the differences:

=============================================  ==============================================
Synchronous                                    Asynchronous
=============================================  ==============================================
``Client``, ``Service``                        ``AsyncClient``, ``AsyncService``
``def get(...) -> Pet``                        ``async def get(...) -> Pet``
``def log(...) -> Lines``                      ``def log(...) -> AsyncLines``
``Stream[Pet]``                                ``AsyncStream[Pet]``
``def all(...) -> Paginated[Pet]``             ``def all(...) -> AsyncPaginated[Pet]``
``ByteStream``, ``TextStream``                 ``AsyncStream[bytes]``, ``AsyncStream[str]``
``Response``                                   ``AsyncResponse``
``Body[Iterable[bytes]]``                      ``Body[AsyncIterable[bytes]]``
A generator                                    A plain ``async def`` method
=============================================  ==============================================

`wirecall.testing.assert_same_api` finds what you forget to change in one of them; see
:doc:`testing`. ``examples/petstore.py`` and ``examples/async_petstore.py`` are a complete
client in both forms.

To wait for a job, use `wirecall.async_wait_until`, as in
``await async_wait_until(lambda: api.jobs.get(7), lambda job: job.done, interval=2,
deadline=300)``. The condition stays an ordinary function.

Many calls at once
------------------

``asyncio.TaskGroup`` runs calls together, and cancels the others if one fails:

.. code-block:: python

   async def several(ids):
       api = AsyncPetStore("https://petstore.example.com/v2", transport=mock)
       async with asyncio.TaskGroup() as group:
           tasks = [group.create_task(api.pets.get(i)) for i in ids]
       return [task.result() for task in tasks]

   assert len(asyncio.run(several([1, 2, 1]))) == 3

The pool of connections holds 100. Other calls wait for a free connection, for 60 seconds
by default, and then raise `wirecall.PoolTimeout`. The connect timeout does not apply to
that wait, but a deadline does. Set ``pool_timeout`` and ``limits`` of
`wirecall.AsyncHttpxTransport` to change it.

Cancelling a task, also with ``asyncio.timeout()``, closes its connection and never sends
the request again.

Do not block the event loop in the functions that you pass, such as the hooks of a
converter. Files are read in a worker thread. Converting a large JSON body takes processor
time, and other tasks wait meanwhile.
