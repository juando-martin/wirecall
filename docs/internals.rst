Internal modules
================

These modules may change at any time. A call passes through them in this order:

1. ``_endpoint`` records each decorated method, and works out a plan for it: one
   marker for each parameter and one reader for the result.
2. ``_client`` or ``_async_client`` looks the plan up. ``_base``, which both share,
   lets the markers of ``_markers`` fill in a request.
3. ``_send`` asks ``_cache`` for a kept answer. Without one, it waits for the rate limits of ``_rate``, adds credentials of ``_auth``,
   follows redirects and retries. It is written as coroutines. An asynchronous client
   awaits them, and for a synchronous one ``_core`` runs them without an event loop.
   ``_oauth2`` gets the tokens of OAuth2 for ``_auth``.
4. ``backends`` exchanges the bytes. Only this package imports httpx2.
5. ``_readers`` turns the response into the result, with ``_converter``.

A list in pages takes these steps 3 to 5 again for each page: ``_pages`` has the loop, and
finds the request for the next page in each answer.

``_wait`` has the loop of ``wait_until()``, which calls an endpoint again and again from outside.

``_webhooks`` works in the other direction, on requests that an API sends: it checks their
signatures and reads their bodies with ``_converter``, without sending anything.

.. wirecall-modules::
