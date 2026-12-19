Internal modules
================

These modules may change at any time. A call passes through them in this order:

1. ``_endpoint`` records each decorated method, and works out a plan for it: one
   marker for each parameter and one reader for the result.
2. ``_client`` or ``_async_client`` looks the plan up. ``_base``, which both share,
   lets the markers of ``_markers`` fill in a request.
3. ``_send`` adds credentials, follows redirects and retries. It is written as
   coroutines. An asynchronous client awaits them, and for a synchronous one ``_core``
   runs them without an event loop.
4. ``backends`` exchanges the bytes. Only this package imports httpx2.
5. ``_readers`` turns the response into the result, with ``_converter``.

.. wirecall-modules::
