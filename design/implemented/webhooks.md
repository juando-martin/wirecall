# Webhooks

Dec 21, 2026 · implemented, not released yet

A webhook is a request that the server of an API sends to you when something happens: a payment
succeeded, a pull request was opened, an export is ready. Your web application receives it. wirecall
does not receive anything, because that is the job of the web framework, but it can do the two things
that every receiver gets wrong at least once: **check the signature** of the request and **read the
body** into a typed model.

```python
from wirecall import StandardWebhooks, read_webhook

# In any web framework: the raw bytes of the body and the headers.
event = read_webhook(
    request.body, request.headers,
    signature=StandardWebhooks(settings.webhook_secret),
    model=Event,
)
```

A generated client also gets the models of the webhooks that its definition declares, and an object
that knows them:

```python
from openai_client.webhooks import Webhooks

event = Webhooks.read(request.body, request.headers, signature=StandardWebhooks(secret))
match event:
    case WebhookResponseCompleted(): ...
```

**Out of scope:** a server, adapters for web frameworks, retries of failed deliveries, and the queue
behind them. The web framework answers the request; the guide shows where the two lines go in
FastAPI, Flask and Django without code of wirecall for them.

## What real APIs do

Three of the 13 definitions that the generator was checked against declare webhooks, and none
declares callbacks:

| Definition | Webhooks | How an event is told apart | Signature |
| --- | --- | --- | --- |
| GitHub (3.1) | 278 | The `X-GitHub-Event` header, and `action` in the body, which is not unique alone | HMAC-SHA256 of the body in `X-Hub-Signature-256` |
| OpenAI | 34 | `type` in the body, a constant for each webhook | Standard Webhooks |
| Train Travel | 1 | Only one | Not described |

No definition describes the signature in a way that a program could use. Each API documents it in
prose. So the generator cannot choose the check; the author does, once.

The signature schemes in use fall into a few families:

| Family | Signed text | Header | APIs |
| --- | --- | --- | --- |
| HMAC of the body | the body | one header, hex or base64, perhaps with a prefix such as `sha256=` | GitHub, Shopify, many smaller ones |
| Standard Webhooks | `id.timestamp.body` | `webhook-id`, `webhook-timestamp`, `webhook-signature` (`v1,<base64>`, several separated by spaces); also with the prefix `svix-` | OpenAI, Svix and the services built on it |
| Stripe | `timestamp.body` | `Stripe-Signature: t=...,v1=...,v1=...` | Stripe |
| Slack | `v0:timestamp:body` | `X-Slack-Request-Timestamp`, `X-Slack-Signature: v0=...` | Slack |
| URL and form fields | the URL and the sorted fields | `X-Twilio-Signature` | Twilio |
| Public keys | the timestamp and the body | Ed25519 or ECDSA signatures | Discord interactions, some banks |

## Reading a webhook

```python
def read_webhook(
    body: bytes,
    headers: HeaderSource,
    *,
    signature: Optional[WebhookSignature],
    model: Any = NO_ANNOTATION,
    converter: Optional[ConverterProtocol] = None,
) -> Any: ...
```

1. **The signature is checked on the bytes as they arrived**, before anything is parsed. A body that
   was parsed and serialized again has other bytes, and its signature fails. So `body` must be
   `bytes`: a `str` or a `dict` is a `TypeError` that says why.
2. Then the body is read as JSON and converted to `model`, with the same converter as the responses of
   a client: dataclasses, `TypedDict`, pydantic, unions. Without `model` it is plain JSON. `bytes` and
   `str` give the body as it is.
3. `signature` has no default. `None` has to be written out, for a test or a sender that signs
   nothing, as `deadline=None` for waiters.

`headers` is anything that `Headers` accepts: a mapping, a list of pairs, or the headers object of a
web framework, which is a mapping. Names are compared without case.

### Errors

- `SignatureError(WirecallError)`: the header is missing or malformed, no secret matches, or the
  timestamp is too old or too far in the future. Its text says which, and names the header, but never
  shows a secret or a signature. The application answers it with 400 or 401.
- `DecodeError`, as for responses: the body is not JSON, or does not fit the model. It has no
  `.response`.
- Both are raised only after the signature was checked, so a sender without the secret learns nothing
  about the models.

## Signatures

`WebhookSignature` is a protocol with one method:

```python
class WebhookSignature(Protocol):
    def verify(self, body: bytes, headers: Headers) -> None: ...   # raises SignatureError
```

Built in:

| Class | For |
| --- | --- |
| `HmacSignature(secret, header=..., prefix="", encoding="hex", digest="sha256")` | An HMAC of the body alone. GitHub is `HmacSignature(secret, header="X-Hub-Signature-256", prefix="sha256=")`, Shopify `HmacSignature(secret, header="X-Shopify-Hmac-Sha256", encoding="base64")` |
| `StandardWebhooks(secret, tolerance=300)` | The [Standard Webhooks](https://www.standardwebhooks.com) specification: OpenAI, Svix and others |
| `StripeSignature(secret, tolerance=300)` | Stripe |
| `SlackSignature(secret, tolerance=300)` | Slack |

- **A secret can be several.** Each class takes a string, bytes, or a list of them. A signature that
  matches any one is accepted, so a secret can be replaced without losing a delivery.
- `StandardWebhooks` takes the secret as the API shows it, base64 with `whsec_` in front or without,
  and decodes it, as the reference libraries do. Bytes are the key itself.
- Every comparison uses `hmac.compare_digest`.
- **Timestamps** are checked against `get_clock().time()`, in both directions: a signature older than
  `tolerance` seconds, or newer by more than that, is refused. So `fake_clock()` works in tests.
- **Headers that are not signed are not proof of anything.** GitHub and Shopify sign the body alone. A
  delivery that someone recorded can be sent again with another `X-GitHub-Delivery` or another
  `X-GitHub-Event`. So a webhook picked by a header must still fit its body, which `read` checks, and an
  application must not decide who may do what from such a header.
- `HmacSignature` signs no time, so it cannot refuse a replayed request. The id of each delivery, such
  as `X-GitHub-Delivery` or `webhook-id`, is the place for that, and the guide says to keep the ids
  that were seen. wirecall does not keep them: that needs storage that the application has.
- Twilio and public keys are left for later. Public keys need a cryptography library that wirecall does
  not depend on; a class of your own can use one, because the protocol is all that `read_webhook`
  needs.

## Generated code

`wirecall generate` also writes `webhooks.py` when the definition has `webhooks`, or `callbacks` on
operations:

```python
# Generated by "wirecall generate". Do not edit.
"""What the OpenAI API sends to you."""

from __future__ import annotations

import wirecall

from .models import WebhookBatchCompleted, WebhookResponseCompleted


class Webhooks(wirecall.WebhookSet):
    """The webhooks that OpenAI API sends to you."""

    batch_completed: wirecall.Webhook[WebhookBatchCompleted] = wirecall.Webhook(
        "batch_completed",
        WebhookBatchCompleted,
        match={"object": "event", "type": "batch.completed"},
    )
```

- `Webhook[T]` holds the name in the definition, the model, and the constants that tell it apart.
  `Webhooks.batch_completed.read(body, headers, signature=...)` returns a `WebhookBatchCompleted`;
  type checkers know that.
- `Webhooks.read(body, headers, signature=...)` checks the signature once, then picks the webhook
  whose `match` holds for the body, and reads it. If none matches, or several do, it raises
  `DecodeError`, which names them. The result has the type `object`; the caller tells the models
  apart with `match` or `isinstance`.
- `Webhooks.find(*names)` returns the webhook with the first of the names that the definition has, for
  APIs that name the event in a header, as GitHub does:
  `Webhooks.find(f"{event}-{action}", event)` with `event` from `X-GitHub-Event` and `action` from the
  body. `_` and `-` count as the same, because GitHub writes `branch_protection_rule` in the header and
  `branch-protection-rule-created` in the definition. Events without an action, such as `push`, are
  found by the second name. None found is a `KeyError` that names the closest names.
- **`match`** holds the required properties of the top level of the body whose schema allows only one
  value: a `const`, or an `enum` with one member, also through `allOf`. A webhook keeps it only if no
  other webhook's body may have all those values; see [the generator](#the-generator). With OpenAI each
  of the 34 keeps one; with GitHub none does, so its webhooks are found by name.
- **Callbacks** go into a class `Callbacks` of the same file, one attribute for each operation of a
  callback that has a JSON body, named after the endpoint and the callback, such as
  `subscribe_on_paid`, with a number if two would be equal. They have no `match`: each belongs to a URL
  of its own.
- The payload models are written into `models.py` with the others. They are read like responses: enums
  stay open and a missing optional field is `None`. `readOnly` and `writeOnly` follow request bodies, so a
  schema that is also a response may get a second class, as one sent by the client does. A schema that
  the client also sends is one class with the rules of both directions, so there a missing nullable
  field is `UNSET`.
- A body that is a JSON string has the model `wirecall.Json[str]`: `str` alone would be the body as it
  came, quotes and all.
- The attribute is annotated with `wirecall.Webhook[Model]`, so that pyright knows the model too: it does
  not infer the type argument of a class attribute from the call. The file writes `wirecall.Webhook` and
  `wirecall.WebhookSet` rather than importing the names, so that a model may be called `Webhook`.
- The class sets `converter` to the settings of the client's converter, such as
  `field_name=camel_case`, because the models leave out names that those settings work out.
- A subclass can replace a webhook, to read it into a model of its own, or remove it with `None`.
- A webhook without a JSON body, such as the form variants of GitHub, has no model; the notes say so.
- The client does not change. The note "webhook, which a client does not call" goes away.

## Implementation

### Modules

| Module | Change |
| --- | --- |
| `_webhooks` (new) | `read_webhook()`, `WebhookSignature`, the four classes, `Webhook`, `WebhookSet` |
| `_errors` | `SignatureError(WirecallError)` |
| `openapi/_webhooks` (new) | Finds the webhooks and callbacks, their models and their `match` |
| `openapi/_models` | A third direction, `HOOK`, for payloads; names reserved for `webhooks.py` |
| `openapi/_endpoints` | Collects callbacks, then works out callbacks and webhooks after all endpoints |
| `openapi/_layout` | `import wirecall` when a file uses the module name |
| `openapi/__init__` | Writes `webhooks.py`, and leaves an own one alone |
| `_headers` | The signature headers are secret; a `Headers` may hide more names of its own |
| `__init__` | Exports `read_webhook`, `WebhookSignature`, `HmacSignature`, `StandardWebhooks`, `StripeSignature`, `SlackSignature`, `Webhook`, `WebhookSet`, `SignatureError` |

### read_webhook

```python
def read_webhook(body, headers, *, signature, model=NO_ANNOTATION, converter=None):
    if not isinstance(body, (bytes, bytearray, memoryview)):
        raise TypeError(...)                     # names the raw body of the framework
    found = Headers(headers)
    if signature is not None:
        signature.verify(bytes(body), found)
    return _parse(bytes(body), model, converter or Converter())
```

`_parse` does not go through the readers of responses, whose rules are for responses:

- `model=bytes` returns the body as it is. `model=str` decodes it as strict UTF-8; invalid bytes are a
  `DecodeError`.
- Otherwise the body must be JSON: an empty body or invalid JSON is a `DecodeError`. It is read with
  `converter.load_json(body, model)`, the method that the JSON reader of responses uses, so `Decimal`
  keeps its digits, and unions, `Optional` and pydantic behave the same. Without `model`, the result is
  plain JSON.

**Types.** Overloads tie the result to the model:

```python
@overload
def read_webhook(body, headers, *, signature, model: type[T], converter=...) -> T: ...
@overload
def read_webhook(body, headers, *, signature, model: Any = ..., converter=...) -> Any: ...
```

A union or an annotated type is not a `type[T]`, so it gives `Any`, as `client.request(returns=...)`
does.

### The signatures

All four use one private function that turns `secret` into a tuple of byte strings, and refuses an
empty one, a `str` with only spaces, and an empty list. Each `verify()`:

1. reads its headers, and raises `SignatureError` naming the missing one;
2. for timestamps, checks that the value is an integer of seconds, then the tolerance;
3. computes the HMAC for each secret, and compares it with each signature in the header with
   `compare_digest`; one pair that matches is enough.

Details:

- `StandardWebhooks`: the headers `webhook-id`, `webhook-timestamp`, `webhook-signature`, or the same
  with `svix-`. The signature header holds entries like `v1,<base64>` separated by spaces; entries of
  other versions are ignored. A text secret is decoded from base64, after a `whsec_` if it has one, and
  a secret that does not decode is a `ValueError` when the object is made. A `webhook-id` with a dot is
  refused, unlike in the reference libraries: the signed text joins id and timestamp with dots, so an
  id with one could be split differently. Real ids, such as `msg_...`, have none.
- `StripeSignature`: `t=` once, `v1=` one or more times; other keys are ignored. Signed text is
  `f"{t}.".encode() + body`, hex.
- `SlackSignature`: `X-Slack-Request-Timestamp` and `X-Slack-Signature: v0=<hex>`. Signed text is
  `f"v0:{t}:".encode() + body`.
- `HmacSignature`: `header` is required. `digest` is `"sha256"`, `"sha1"` or `"sha512"`. The prefix is
  compared as it is, then the rest decoded as hex (any case) or base64. A value without the prefix, or
  that does not decode to the length of the digest, is a `SignatureError` saying that the header has
  another form. In Standard Webhooks and Stripe, a `v1` entry that does not decode is skipped, as in
  their libraries, and another entry may still match.
- `tolerance` is a finite number above zero; `None` turns the check off, for tests with recorded
  requests. `NaN` or infinity would turn it off without saying so, and are a `ValueError`.

**Strict reading of the headers.** Each value is checked against the grammar of its scheme before any
HMAC is computed, and anything else is a `SignatureError` that does not repeat the value:

- A signature header that arrives twice is refused. `Headers` keeps both values, and joining them
  could hide one.
- Timestamps are ASCII digits only, at most 12 of them. The signed text uses the header value as it
  arrived, not a number formatted again.
- Signatures are decoded to bytes strictly: hex of exactly twice the digest length, in any case;
  base64 with `validate=True` and the exact length of the digest. The comparison is
  `hmac.compare_digest` on bytes, which never sees text that is not ASCII.
- Entries of Standard Webhooks are `v1,<base64>` separated by single or several spaces; entries of
  other versions are skipped, and a header with no `v1` entry is refused. In `Stripe-Signature`, items
  are separated by commas, each `key=value`; `t` must appear once, `v1` at least once.

**Signatures are hidden.** `Stripe-Signature`, `X-Hub-Signature`, `X-Hub-Signature-256`,
`X-Slack-Signature`, `X-Shopify-Hmac-Sha256`, `webhook-signature` and `svix-signature` join the
headers that `Headers` always hides in `repr()` and logs. `HmacSignature` adds its own header for the
`Headers` that `read_webhook` makes. A `SignatureError` is raised `from None`, so that its chain shows
no decoded value.

### Webhook and WebhookSet

```python
class Webhook(Generic[T]):
    def __init__(self, name: str, model: type[T] | Any, *, match: Optional[Mapping[str, Any]] = None) -> None: ...
    def read(self, body, headers, *, signature, converter=None) -> T: ...

class WebhookSet:
    converter: ClassVar[Optional[ConverterProtocol]] = None
    @classmethod
    def read(cls, body, headers, *, signature, converter=None) -> object: ...
    @classmethod
    def find(cls, *names: str) -> Webhook[Any]: ...    # KeyError that names close names
```

- `WebhookSet` collects the `Webhook` attributes of its subclass in `__init_subclass__`, by attribute
  name, so that a subclass replaces what it inherits, and checks there that names are unique.
- Without a `converter` argument, both `read` methods use `converter` of the set. A `Webhook` is a
  descriptor: read through a subclass of the set that defined it, or through another set that took it
  in, it is a copy that belongs to that set and uses its converter. `find` returns the same copies.
- `WebhookSet.read` verifies once and parses the JSON once with `json.loads`, only to pick the webhook.
  Then it reads the chosen model from the bytes with `converter.load_json`, so no value is rounded by the
  first parse.
- **Picking.** A webhook is a candidate if every pair of its `match` is in the body. Exactly one
  candidate is needed; none, or several, is a `DecodeError` that names them. A webhook without `match`
  is never a candidate: it can only be found by name. A body that is not a JSON object has no candidates.
- Values are compared as JSON compares them: JSON has one type of number, so `1` and `1.0` are equal,
  but `true` is not `1`, as it would be in Python.
- `Webhook.read` and the result of `find` check the signature and read the model; a body that does not
  fit the model, as after a header was changed, is a `DecodeError`.

### The generator

- `openapi/_webhooks` reads `webhooks` of the root, and `callbacks` of each operation, after
  `$ref`, for every method. For each operation with a JSON request body it asks `_models` for the type
  of the schema in the direction `HOOK`, with a hint for the name: the name of the webhook in Pascal
  case. This happens after all endpoints, callbacks first, so that the models of endpoints keep the
  names they had before the definition had webhooks.
- `match`: the schema of the body, with `allOf` merged as `_models` already does for properties; each
  property of the top level that is **required** and whose schema is a `const` or a one-member `enum` of a
  string, a finite number or a boolean. An optional property may be missing from a valid delivery, so it
  cannot tell webhooks apart; nor can a required `readOnly` one, which a request body leaves out, nor a
  constant of only one `anyOf` alternative.
- **Overlap.** A webhook loses its `match`, and so does the other, if the body of another webhook may
  have all its values: that body declares the property with a `const` or `enum` that contains the
  value (compared as JSON, so `1` is `1.0`), or with any value; or does not declare it and is not
  closed with `additionalProperties: false`; or may hold any key at all, being open, a `oneOf`, or
  without properties. Such a webhook is found by name.
- **Direction.** In OpenAPI the payload of a webhook is a request body: the server of the API is the
  client of that request. So its schema follows the rules of request bodies for `readOnly` and
  `writeOnly`, as the definition means them, although this side reads it. `_models` gets a third kind
  besides sent and received: request bodies that are read.
- **Both passes.** The generator works the whole client out twice, the first time to learn which
  schemas are sent and which received. The webhooks take part in both, so a schema that is both a response
  and a webhook payload is split the same way as others.
- `webhooks.py` joins `_FILES`, so that it is compared, written and removed like the others; an old
  `webhooks.py` is removed when the definition has no webhooks left. A `webhooks.py` that wirecall did
  not write, probably the code that receives them, stays, as an own `__init__.py` does; the notes say
  that the webhooks were left out.
- A definition with webhooks and no paths is accepted: it gives `models.py` and `webhooks.py`, and a
  client without services.
- Attribute names come from the webhook name, through the same rules as endpoint names, and are kept
  unique. They never take a name that the class body uses, such as `str`, `dt` or `converter`. Two
  webhooks whose names differ only in `_` and `-` cannot both be found by name: the first stays, and the
  notes name the other. Models never get the names `Webhooks` and `Callbacks`.
- The file is written only if there is at least one webhook or callback with a model. It follows the
  rules of the other files: the first line, no edits, the same output for the same input.

### Documents to change

README, a new guide `webhooks.rst`, the guide about generating clients, the API page and the changes;
the design chapters `openapi.md` (what it writes, webhooks), `errors-and-settings.md` (errors),
`testing.md` and `decisions.md`.

## Tests

- Each signature class with a request signed by a known example of its documentation, where one is
  published, and with one made in the test: good, wrong secret, a second secret that matches, a
  missing and a malformed header, a timestamp too old and too new, and another version entry.
- `read_webhook` with `str`, `dict` and `bytearray` bodies; headers in another case; models of each
  kind; JSON that does not fit; `signature=None`.
- No secret or signature in any message or `repr()`.
- The generator, with small definitions: webhooks with `const`, with a one-member `enum` through
  `allOf`, with overlapping bodies, callbacks, a form body, and none at all. The generated package is
  imported, and its webhooks read bodies.
- The OpenAI definition gives 34 webhooks, each with its own `match`; GitHub gives 278, found by
  name. Typing: `Webhooks.x.read(...)` has the type of the model in mypy and pyright.

## What the implementation changed

- **Contained `match`.** The first design took `match` away only from webhooks with equal ones; the
  generator takes it from a webhook whenever the body of another one may have all its values: the
  other declares each property, with a `const` or `enum` that contains the value, or with any value.
  Both lose it. With GitHub, none of the 278 keeps one, because some declare `action` as any text;
  they are found by name, as the guide shows. Each of the 34 of OpenAI keeps its own.
- **The third direction** is `HOOK` in `_models`: `readOnly` and `writeOnly` as for `SENT`, and
  rendering as for `RECEIVED`. Without it, an enum value that the API added later would be refused.
- **After the code review:** a model that the client sends and webhooks bring has one `...Input`
  class; a required `readOnly` constant is no `match`, because a request body may leave it out; two
  webhooks whose names differ only in `_` and `-` keep the first, with a note; `Webhooks` and
  `Callbacks` are not given to models; secrets given as bytes are never read as `whsec_`; and
  `WebhookSet.read` reads numbers exactly, so a long one cannot be rounded into the `match` of another.
- **After the second code review:** callbacks whose names would be equal, from endpoints of two
  services or two URLs of one callback, get a number; attributes never take a name that the class body
  uses, such as `str` or `dt`; a text secret without `whsec_` is base64 too; and an own `webhooks.py`
  stays.
- **After the third code review:**
  - `webhooks.py` writes `wirecall.Webhook` and `wirecall.WebhookSet`, so a schema called `Webhook`,
    common in APIs that manage subscriptions, keeps its name. Only `Webhooks` and `Callbacks` are taken.
  - A `WebhookSet` has a class attribute `converter`, which `read()` of the set and of its webhooks use;
    the generator gives it the settings of the client, such as `camel_case`, without which models of a
    camelCase API could not be read.
  - A subclass replaces an inherited webhook by giving its attribute another one, or `None`.
  - A webhook takes `match` from the others also when its body may hold any key: an open object, a
    `oneOf`, or one without properties. `1` and `1.0` are the same constant, as at runtime. A constant
    that Python cannot write, such as infinity, is never a `match`.
  - Webhooks are worked out after the endpoints, so that a client regenerated with them keeps the names
    of its endpoint models.
  - Numbered callbacks also count the names of the methods of a path item.
- **After the fourth review** (Terra, with the parts of the generator that webhooks touch):
  - A key that the body of another webhook does not declare may still be there, unless that body says
    `additionalProperties: false`; so it takes the `match` away too. A constant of only one `anyOf`
    alternative is no `match`. OpenAI keeps its 34.
  - `Webhook` is a descriptor: read through a subclass of its set, it is a copy that uses the converter
    of that subclass, and a webhook that another set takes in leaves the first set as it was.
  - A body that is a JSON string is `wirecall.Json[str]` in the generated code, because `str` alone is
    the body as it came.
  - Callbacks are worked out after all endpoints, as webhooks are; `options`, `head` and `trace`
    webhooks are kept; `match` values in lists and objects are compared as JSON.
  - The header of an `HmacSignature`, whatever its name, is hidden in the `repr()` of the headers that a
    check gets, as the design promised; the first version had left that out.
- **A model that the client sends and webhooks bring** is one class. It is rendered as one that is
  sent, as a model of both directions is, so a missing nullable field reads as `UNSET` there, and its
  enums are open. Two classes for one schema in one direction would need a third name, and the rule is
  the one that models of responses that are also sent already follow.
- **Checked with the real definitions:** OpenAI gives 34 webhooks, each with its own `match` of
  `object` and `type`; GitHub gives 278, all found by name; the train example gives one. mypy and pyright give
  `Webhooks.x.read(...)` the type of its model.

## Left for later

Twilio, signatures with public keys, keeping the ids of deliveries, forms as bodies, and sending
webhooks.
