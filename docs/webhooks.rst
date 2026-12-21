Receiving webhooks
==================

A webhook is a request that the server of an API sends to your application when something
happens. Your web framework receives it. `wirecall.read_webhook` does the two things around
it that are easy to get wrong: it checks the signature, and reads the body into a model.

.. setup
   import base64, hashlib, hmac
   from dataclasses import dataclass
   from typing import Literal
   from wirecall import *
   from wirecall.testing import fake_clock
   secret_bytes = b"0123456789abcdef0123456789abcdef"
   settings = type("Settings", (), {"webhook_secret": "whsec_" + base64.b64encode(secret_bytes).decode()})
   body = b'{"type": "payment.paid", "amount": 12.30}'
   signed = b"msg_1.1800000000." + body
   value = base64.b64encode(hmac.new(secret_bytes, signed, hashlib.sha256).digest()).decode()
   headers = {"webhook-id": "msg_1", "webhook-timestamp": "1800000000", "webhook-signature": f"v1,{value}"}
   clock_block = fake_clock()
   clock = clock_block.__enter__()
   clock.advance(1800000000 - clock.time())

.. code-block:: python

   from decimal import Decimal

   @dataclass
   class Paid:
       type: Literal["payment.paid"]
       amount: Decimal

   # body: the raw bytes of the request; headers: its header fields
   paid = read_webhook(
       body, headers, signature=StandardWebhooks(settings.webhook_secret), model=Paid
   )
   assert paid.amount == Decimal("12.30")

Pass the **raw bytes** of the body, as they arrived: ``await request.body()`` in FastAPI or
Starlette, ``request.get_data()`` in Flask, ``request.body`` in Django. The signature covers
exactly those bytes, so a body that was parsed and written again fails. The headers can be the
headers object of the framework.

If the signature is missing, malformed, too old or wrong, `wirecall.SignatureError` is raised;
answer with 400 or 401. A body that is not JSON or does not fit the model raises
`wirecall.DecodeError`. ``signature`` has no default: ``signature=None`` reads without a check, for
tests.

Signatures
----------

============================================  ==================================================
Sender                                        Check
============================================  ==================================================
OpenAI, Svix, others of Standard Webhooks     ``StandardWebhooks(secret)``
Stripe                                        ``StripeSignature(secret)``
Slack                                         ``SlackSignature(secret)``
GitHub                                        ``HmacSignature(secret, header="X-Hub-Signature-256", prefix="sha256=")``
Shopify                                       ``HmacSignature(secret, header="X-Shopify-Hmac-Sha256", encoding="base64")``
============================================  ==================================================

Each takes a list of secrets too, so that a new secret works while the old one still does. The
signatures with a timestamp refuse one that differs from now by more than ``tolerance``, five minutes
by default. An HMAC of the body alone signs no time, so a recorded delivery can be sent again: keep
the ids of the deliveries you have handled, such as ``X-GitHub-Delivery``, and ignore repeats.
Headers that are not signed, such as ``X-GitHub-Event``, prove nothing on their own.

For another scheme, write a class with a method ``verify(body, headers)`` that raises
`wirecall.SignatureError`.

Generated clients
-----------------

If the definition declares webhooks, ``wirecall generate`` also writes ``webhooks.py``. Its class
``Webhooks`` has one `wirecall.Webhook` for each, with its model:

.. code-block:: python

   class Payments(WebhookSet):  # as webhooks.py would have it
       paid: Webhook[Paid] = Webhook("payment.paid", Paid, match={"type": "payment.paid"})

   event = Payments.read(body, headers, signature=StandardWebhooks(settings.webhook_secret))
   assert isinstance(event, Paid)
   assert Payments.paid.read(body, headers, signature=None).amount == Decimal("12.30")

The class reads with the converter settings of the client, in its attribute ``converter``. A
subclass can replace a webhook, to read it into a model of your own.

``Webhooks.read()`` picks the webhook whose constants the body has, such as ``"type"``. A webhook
gets such constants only if the body of no other webhook could have them too; if no webhook fits a
body, or several do, ``read()`` raises `wirecall.DecodeError`. When the API names the event in a
header instead, as GitHub does, pick it by name:
``Webhooks.find(f"{event}-{action}", event).read(...)``, where ``_`` and ``-`` count the same.

The callbacks of operations, requests that the API sends to a URL that you gave it, are in a class
``Callbacks`` of the same file, named after the operation and the callback. They are found by name.

.. setup
   clock_block.__exit__(None, None, None)
