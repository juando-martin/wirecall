Authentication, retries and errors
==================================

.. setup
   from typing import Optional
   from wirecall import *
   mock.on("POST", "/login", json="token").on("GET", "/me", json={"name": "Ana"})
   mock.on("POST", "/orders").on("GET", "/teapot", status=418, json={"message": "short and stout"})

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

Retries
-------

Retries are off until you ask for them. Only idempotent requests are repeated,
unless the connection could not be opened and so nothing was sent:

.. code-block:: python

   api = Api("https://api.example.com", retry=Retry(attempts=3), deadline=20)
   api.order(5)

``POST`` needs ``idempotency_key=True``, which sends a key that the server can use
to ignore duplicates. Use it only if the API documents support for it.

A timeout limits each wait. A ``deadline`` limits the whole call, with its retries
and redirects.

Settings
--------

The most specific value wins: `Client.with_options <wirecall.Client.with_options>`,
then the decorator, the service, the client object and the client class. An
endpoint declared with ``retry=None`` or ``auth=None`` keeps that in any case.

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

Redirects
---------

Up to 10 redirects are followed. A body is not sent to another origin unless the
endpoint lists it in ``resend_body_to``.

Connections
-----------

TLS, proxies and pool sizes belong to `wirecall.HttpxTransport`. Pass one to the
client to configure it, and close it yourself. Asynchronous clients use
`wirecall.AsyncHttpxTransport`, which also has a ``pool_timeout``; see :doc:`async`.

Logging
-------

The ``wirecall`` logger writes one DEBUG line per attempt and one INFO line per
retry, with secrets hidden and without bodies. The loggers of httpx2 are silent
during these calls, because they would show full URLs.
