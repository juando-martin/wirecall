Authentication, retries and errors
==================================

.. setup
   from dataclasses import dataclass
   from typing import Optional
   from wirecall import *
   mock.on("POST", "/login", json="token").on("GET", "/me", json={"name": "Ana"})
   mock.on("POST", "/orders").on("GET", "/teapot", status=418, json={"message": "short and stout"})
   mock.on("GET", "/exports/7", json={"status": "failed", "reason": "too big"})
   mock.on(
       "POST", "/payments", status=403,
       headers={"content-type": "application/problem+json"},
       json={"type": "https://example.com/probs/out-of-credit",
             "detail": "Your balance is 30, but that costs 50.", "balance": 30},
   )

Authentication
--------------

Give the client an `wirecall.Auth` object. Credentials are sent only to the origin
of ``base_url``, also after a redirect.

.. code-block:: python

   class Api(Client):
       @POST("/login", auth=None)
       def log_in(self) -> str: ...

       @GET("/me")
       def me(self) -> JsonObject: ...

       @POST("/orders", idempotency_key=True)
       def order(self, item: Body[int]) -> None: ...

       @GET("/teapot")
       def teapot(self) -> None: ...

   api = Api("https://api.example.com", auth=BearerAuth("secret"))
   api.auth = RefreshingAuth(api.log_in)  # fetches a token, and again after a 401
   assert api.me().name == "Ana"

In an asynchronous client, the function that gets a token can be async; see :doc:`async`.

OAuth2
~~~~~~

For OAuth2, `wirecall.ClientCredentials` and `wirecall.RefreshToken` send the request for a
token. Give them to `wirecall.RefreshingAuth`, which also renews the token shortly before it
expires:

.. code-block:: python

   saved = {"refresh": "r-1"}

   machine = RefreshingAuth(ClientCredentials(
       "https://auth.example.com/oauth2/token", "client-id", "client-secret", scope="read"
   ))
   user = RefreshingAuth(RefreshToken(
       "https://auth.example.com/oauth2/token", "client-id", "client-secret",
       refresh_token=saved["refresh"], save=lambda token: saved.update(refresh=token),
   ))

Some servers replace the refresh token with each answer. `wirecall.RefreshToken` keeps the new
one and calls ``save`` with it before the access token is used. If ``save`` raises, the call
raises too. Only one process may use a refresh token, so keep one `wirecall.RefreshingAuth` for
each user for as long as the user is signed in. The sign-in in a browser, which gives the first
refresh token, is the business of your web framework.

The token URL must use https unless you pass ``allow_http=True``, and redirects are not followed.
An answer without a token raises `wirecall.TokenError`. Its ``error`` is ``"invalid_grant"``
when the user has to sign in again. A function of your own can also return a `wirecall.Token`
with ``expires_in``, and so can an endpoint.

If an API asks for several credentials at once, put them into a `wirecall.MultiAuth`.

An endpoint on another server has its own ``base_url``, as in
``@POST("/files", base_url="https://upload.example.com")``, and gets the credentials
too. With ``auth=None`` it gets neither them nor the headers of the client. If you give
the client another ``base_url`` than the one of its class, such as a test server, all
requests go there.

Retries
-------

Retries are off until you ask for them. Only idempotent requests are repeated,
unless the connection could not be opened and so nothing was sent:

.. code-block:: python

   api = Api("https://api.example.com", retry=Retry(attempts=3), deadline=20)
   api.order(5)

``POST`` needs ``idempotency_key=True``, which sends a key that the server can use
to ignore duplicates. Use it only if the API documents support for it.

The method that is sent decides. A ``POST`` that a :doc:`generator <generators>` sends from a
``GET`` endpoint is not repeated.

A timeout limits each wait. A ``deadline`` limits the whole call, with its retries
and redirects.

Rate limits
-----------

If the API allows a number of requests in a period, the client can wait before it sends,
in place of being refused with 429:

.. code-block:: python

   class Search(Client):
       request_rate_limit = RateLimit(30, per=60)  # for every request

       @GET("/reports", request_rate_limit=RateLimit(1, per=5))  # and this one has less
       def reports(self) -> JsonObject: ...

       @GET("/status", request_rate_limit=None)  # not counted
       def status(self) -> JsonObject: ...

The limits of the client, the service and the endpoint add up. Several can be given as a
list, such as ``[RateLimit(10), RateLimit(1000, per=3600)]``. Every request counts: retries,
redirects on the same origin, pages and each ``yield`` of a generator. Threads and tasks share
the counts of a client and its copies from ``with_options()``. Each client counts for itself
unless the limit has ``shared=True``.

After a 429 with ``Retry-After``, every call under the same limits pauses, not only the one
that was refused. A request that would wait longer than ``max_wait``, 60 s by default, raises
`wirecall.RateLimitExceeded` without being sent. The wait also counts for the ``deadline``.

The limit holds where requests leave the client. They can arrive closer together, so stay a
little under the quota of the server.

Waiting for a job
-----------------

Some work of a server takes minutes, such as an export or a build. `wirecall.wait_until`
calls an endpoint until a condition holds:

.. code-block:: python

   class Exports(Client):
       @GET("/exports/{export_id}")
       def get(self, export_id: int) -> JsonObject: ...

   exports = Exports("https://api.example.com")
   job = wait_until(
       lambda: exports.get(7),
       lambda job: job.status != "running",  # true for every final status
       interval=2,
       deadline=300,
   )
   if job.status != "ready":
       print("the export failed:", job.reason)

Make the condition true for failures too, or the wait lasts until the deadline. The first
call is made at once. After each other one it sleeps for ``interval``, or less if the
deadline comes first, so the last call is made at the deadline. ``max_interval`` makes the
interval double after each sleep. ``deadline=None`` waits for ever, and has to be written out.

If the condition never holds, `wirecall.WaitTimeout` is raised; its ``last`` is the last
result. Errors of a call end the wait; the ``retry`` policy of the client covers short failures.
An object that does not exist yet needs ``none_on=404`` on its endpoint. A ``Retry-After`` in a
`wirecall.Response` or `wirecall.WithResponse` makes the next call wait at least that long.
`wirecall.async_wait_until` does the same with an asynchronous client.

Settings
--------

The most specific value wins: `Client.with_options <wirecall.Client.with_options>`,
then the decorator, the service, the client object and the client class. An
endpoint declared with ``retry=None``, ``auth=None`` or ``cache=None`` keeps that in any case.

.. code-block:: python

   api.with_options(timeout=3, retry=None).me()

Errors
------

.. code-block:: python

   try:
       api.teapot()
   except HTTPError as error:
       assert error.status_code == 418
       assert error.message == "short and stout"
       assert "stout" not in str(error)

The text of an exception leaves the body out, because messages end up in logs.
``error_body_chars=300`` adds the start of it. To raise your own exceptions, set
``errors`` in the client class, or override
`Client.error_for_response <wirecall.Client.error_for_response>`.

``error.data`` is the body as plain JSON. To get a model in ``error.body``, name the types
in ``error_models``, on an endpoint, a service or the client. The most specific place
decides, and there the status goes before ``"4XX"`` and ``"default"``:

.. code-block:: python

   @dataclass
   class Fault:
       message: str

   class Kitchen(Client):
       error_models = {"default": Fault}

       @GET("/teapot")
       def teapot(self) -> None: ...

   try:
       Kitchen("https://api.example.com").teapot()
   except HTTPError as error:
       assert error.body == Fault("short and stout")

``error.body`` is ``None`` if the body does not fit the model. A type that brings its own reader,
such as ``Xml[Fault]`` or one with ``ReadWith``, works too.

Exceptions can be copied and pickled, for example to pass them from one process to another. One that
has a response, such as ``HTTPError``, can only be copied: its request may hold credentials.

Many APIs describe errors in the format of RFC 9457, with the media type
``application/problem+json``. ``error.problem`` is then a `wirecall.Problem`, with
``type``, ``title``, ``status``, ``detail``, ``instance`` and the other members in
``extensions``; for any other body it is ``None``. ``errors`` takes problem types as keys
too, and they go before statuses:

.. code-block:: python

   class OutOfCredit(HTTPError):
       pass

   class Bank(Client):
       errors = {"https://example.com/probs/out-of-credit": OutOfCredit}

       @POST("/payments")
       def pay(self, amount: int) -> None: ...

   try:
       Bank("https://bank.example").pay(50)
   except OutOfCredit as error:
       assert error.problem.detail == "Your balance is 30, but that costs 50."
       assert error.problem.extensions["balance"] == 30

Redirects
---------

Up to 10 redirects are followed. A body is not sent to another origin unless the
endpoint lists it in ``resend_body_to``.

Middleware
----------

Subclasses of `wirecall.Middleware` add tracing, metrics or headers to every call,
in sync and async clients alike. ``call()`` is a generator around one call, with its
retries, redirects and auth: it may change the request before auth signs it, and gets
the response, whatever its status. ``exchange()`` hears each message sent, with
copies of the request and of the headers of the response:

.. code-block:: python

   import time

   class Timing(Middleware):
       def call(self, request, *, stream):
           start = time.monotonic()
           request.headers["X-Request-Start"] = str(int(start))
           try:
               yield request
           finally:
               print("took", round(time.monotonic() - start), "s")

       def exchange(self, exchange):
           print(exchange.request.describe(), exchange.status_code)

   class Timed(Client):
       middleware = (Timing(),)

       @GET("/me")
       def me(self) -> dict: ...

   Timed("https://api.example.com").me()

The first middleware is the outermost. ``with_options(middleware=...)`` replaces the
tuple of a copy; ``(*api.middleware, Extra())`` adds one. ``request.endpoint`` tells
endpoints apart. Neither method may block in an async client.

Connections
-----------

TLS, proxies and pool sizes belong to `wirecall.HttpxTransport`. Pass one to the
client to configure it, and close it yourself. Asynchronous clients use
`wirecall.AsyncHttpxTransport`, which also has a ``pool_timeout``; see :doc:`async`.

.. _logging:

Logging
-------

The ``wirecall`` logger writes one DEBUG line per attempt or answer from the cache, and one
INFO line per retry, with secrets hidden and without bodies. The loggers of httpx2 are silent
during these calls, because they would show full URLs.
