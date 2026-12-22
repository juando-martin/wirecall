# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Webhooks: checking signatures and reading bodies."""

import base64
import hashlib
import hmac
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Union

import pytest

from wirecall import (
    DecodeError,
    Headers,
    HmacSignature,
    SignatureError,
    SlackSignature,
    StandardWebhooks,
    StripeSignature,
    Webhook,
    WebhookSet,
    read_webhook,
)

NOW = 1_800_000_000


@pytest.fixture
def now(clock):
    clock.advance(NOW - clock.time())
    return clock


def hexmac(secret, text):
    return hmac.new(secret, text, hashlib.sha256).hexdigest()


def b64mac(secret, text):
    return base64.b64encode(hmac.new(secret, text, hashlib.sha256).digest()).decode()


@dataclass
class Paid:
    type: Literal["payment.paid"]
    amount: Decimal


@dataclass
class Refunded:
    type: Literal["payment.refunded"]
    id: str


BODY = b'{"type": "payment.paid", "amount": 12.30}'


# -- published examples -------------------------------------------------------


def test_the_example_of_github():
    signature = HmacSignature(
        "It's a Secret to Everybody", header="X-Hub-Signature-256", prefix="sha256="
    )
    value = "sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17"
    assert (
        read_webhook(
            b"Hello, World!",
            {"x-hub-signature-256": value},
            signature=signature,
            model=str,
        )
        == "Hello, World!"
    )


def test_the_example_of_standard_webhooks():
    headers = {
        "webhook-id": "msg_p5jXN8AQM9LWM0D4loKWxJek",
        "webhook-timestamp": "1614265330",
        "webhook-signature": "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE=",
    }
    signature = StandardWebhooks(
        "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw", tolerance=None
    )
    assert read_webhook(b'{"test": 2432232314}', headers, signature=signature) == {
        "test": 2432232314
    }


# -- HMAC of the body ---------------------------------------------------------


def shopify(secret=b"s3cret", body=BODY):
    return {"X-Shopify-Hmac-Sha256": b64mac(secret, body)}


def test_base64_and_rotation():
    signature = HmacSignature(
        ["new", "s3cret"], header="X-Shopify-Hmac-Sha256", encoding="base64"
    )
    assert read_webhook(BODY, shopify(), signature=signature, model=Paid) == Paid(
        "payment.paid", Decimal("12.30")
    )


@pytest.mark.parametrize(
    ("headers", "message"),
    [
        ({}, "missing"),
        (shopify(b"wrong"), "does not match"),
        ({"X-Shopify-Hmac-Sha256": "not base64!"}, "another form"),
        (
            {"X-Shopify-Hmac-Sha256": base64.b64encode(b"short").decode()},
            "another form",
        ),
        (
            [("X-Shopify-Hmac-Sha256", shopify()["X-Shopify-Hmac-Sha256"])] * 2,
            "more than once",
        ),
    ],
)
def test_hmac_refusals(headers, message):
    signature = HmacSignature(
        "s3cret", header="X-Shopify-Hmac-Sha256", encoding="base64"
    )
    with pytest.raises(SignatureError, match=message):
        read_webhook(BODY, headers, signature=signature)


def test_hex_in_any_case_and_the_prefix_is_exact():
    signature = HmacSignature("k", header="X-Sig", prefix="sha256=")
    good = hexmac(b"k", BODY)
    read_webhook(BODY, {"X-Sig": "sha256=" + good.upper()}, signature=signature)
    with pytest.raises(SignatureError):
        read_webhook(BODY, {"X-Sig": "SHA256=" + good}, signature=signature)
    with pytest.raises(SignatureError):
        read_webhook(BODY, {"X-Sig": "sha256= " + good}, signature=signature)


def test_another_digest():
    signature = HmacSignature(
        "k", header="X-Hub-Signature", prefix="sha1=", digest="sha1"
    )
    value = "sha1=" + hmac.new(b"k", BODY, hashlib.sha1).hexdigest()
    read_webhook(BODY, {"X-Hub-Signature": value}, signature=signature)


# -- Standard Webhooks --------------------------------------------------------

KEY = b"0123456789abcdef0123456789abcdef"
WHSEC = "whsec_" + base64.b64encode(KEY).decode()


def standard(stamp=NOW, key=KEY, body=BODY, prefix="webhook-", extra=""):
    signed = f"msg_1.{stamp}.".encode() + body
    return {
        f"{prefix}id": "msg_1",
        f"{prefix}timestamp": str(stamp),
        f"{prefix}signature": f"{extra}v1,{b64mac(key, signed)}",
    }


def test_standard_webhooks(now):
    signature = StandardWebhooks(WHSEC)
    assert read_webhook(
        BODY, standard(), signature=signature, model=Paid
    ).amount == Decimal("12.30")
    read_webhook(BODY, standard(prefix="svix-"), signature=signature)
    read_webhook(BODY, standard(extra="v2,abc  v1,AAAA "), signature=signature)


@pytest.mark.parametrize(
    ("headers", "message"),
    [
        (standard(stamp=NOW - 301), "older"),
        (standard(stamp=NOW + 301), "future"),
        (standard(key=b"x" * 32), "does not match"),
        ({**standard(), "webhook-timestamp": "1.8e9"}, "not a timestamp"),
        ({**standard(), "webhook-timestamp": f"{NOW} "}, "not a timestamp"),
        ({**standard(), "webhook-signature": "v2,abc"}, "no v1"),
        (
            {k: v for k, v in standard().items() if k != "webhook-id"},
            "webhook-id is missing",
        ),
    ],
)
def test_standard_webhooks_refusals(now, headers, message):
    with pytest.raises(SignatureError, match=message):
        read_webhook(BODY, headers, signature=StandardWebhooks(WHSEC))


def test_standard_webhooks_signs_the_timestamp_as_it_arrived(now):
    headers = standard()
    headers["webhook-timestamp"] = f"0{NOW}"  # the same number, other text
    with pytest.raises(SignatureError, match="does not match"):
        read_webhook(BODY, headers, signature=StandardWebhooks(WHSEC))


def test_a_whsec_secret_must_decode():
    with pytest.raises(ValueError, match="base64"):
        StandardWebhooks("whsec_###")


# -- Stripe and Slack ---------------------------------------------------------


def stripe(stamp=NOW, secret=b"whsec_stripe", more=""):
    return {
        "Stripe-Signature": (
            f"t={stamp},v1={hexmac(secret, f'{stamp}.'.encode() + BODY)}{more}"
        )
    }


def test_stripe(now):
    signature = StripeSignature("whsec_stripe")
    read_webhook(BODY, stripe(), signature=signature)
    read_webhook(BODY, stripe(more=",v0=abc,v1=" + "0" * 64), signature=signature)
    read_webhook(
        BODY,
        {"Stripe-Signature": "v1=" + "0" * 64 + "," + stripe()["Stripe-Signature"]},
        signature=signature,
    )


@pytest.mark.parametrize(
    ("headers", "message"),
    [
        (stripe(stamp=NOW - 400), "older"),
        (stripe(secret=b"other"), "does not match"),
        ({"Stripe-Signature": f"t={NOW},t={NOW},v1=" + "0" * 64}, "one timestamp"),
        ({"Stripe-Signature": f"t={NOW}"}, "no v1"),
        ({"Stripe-Signature": "garbage"}, "another form"),
    ],
)
def test_stripe_refusals(now, headers, message):
    with pytest.raises(SignatureError, match=message):
        read_webhook(BODY, headers, signature=StripeSignature("whsec_stripe"))


def slack(stamp=NOW, secret=b"slack"):
    return {
        "X-Slack-Request-Timestamp": str(stamp),
        "X-Slack-Signature": "v0=" + hexmac(secret, f"v0:{stamp}:".encode() + BODY),
    }


def test_slack(now):
    read_webhook(BODY, slack(), signature=SlackSignature("slack"))
    with pytest.raises(SignatureError, match="does not match"):
        read_webhook(BODY, slack(secret=b"no"), signature=SlackSignature("slack"))
    with pytest.raises(SignatureError, match="older"):
        read_webhook(BODY, slack(stamp=NOW - 1000), signature=SlackSignature("slack"))
    read_webhook(
        BODY, slack(stamp=NOW - 1000), signature=SlackSignature("slack", tolerance=None)
    )


@pytest.mark.parametrize("tolerance", [0, -1, float("nan"), float("inf"), True])
def test_a_tolerance_that_turns_the_check_off_silently_is_refused(tolerance):
    with pytest.raises((ValueError, TypeError)):
        StripeSignature("s", tolerance=tolerance)


@pytest.mark.parametrize("secret", ["", "  ", b"", [], ["ok", ""], [5]])
def test_empty_secrets_are_refused(secret):
    with pytest.raises((ValueError, TypeError)):
        SlackSignature(secret)


# -- reading ------------------------------------------------------------------


@pytest.mark.parametrize("body", ['{"a": 1}', {"a": 1}])
def test_the_body_must_be_the_raw_bytes(body):
    with pytest.raises(TypeError, match="raw bytes"):
        read_webhook(body, {}, signature=None)


def test_bytearray_and_memoryview_are_raw_bytes():
    assert read_webhook(bytearray(b"[1]"), {}, signature=None) == [1]
    assert read_webhook(memoryview(b"[1]"), {}, signature=None) == [1]


def test_signature_has_no_default():
    with pytest.raises(TypeError):
        read_webhook(BODY, {})  # type: ignore[call-overload]


@pytest.mark.parametrize(
    ("body", "model", "message"),
    [
        (b"", None, "empty"),
        (b"{nope", None, "not JSON"),
        (b'{"type": "payment.paid"}', Paid, "amount"),
        (b"\xff", str, "UTF-8"),
    ],
)
def test_bodies_that_do_not_fit(body, model, message):
    options = {} if model is None else {"model": model}
    with pytest.raises(DecodeError, match=message):
        read_webhook(body, {}, signature=None, **options)


def test_bytes_and_str_are_the_body_as_it_is():
    assert read_webhook(b'"hi"', {}, signature=None, model=bytes) == b'"hi"'
    assert read_webhook(b'"hi"', {}, signature=None, model=str) == '"hi"'


def test_the_signature_is_checked_before_the_body_is_read():
    signature = HmacSignature("k", header="X-Sig")
    with pytest.raises(SignatureError):
        read_webhook(b"{nope", {"X-Sig": "0" * 64}, signature=signature, model=Paid)


def test_no_secret_or_signature_in_messages_or_repr(now):
    headers = standard(key=b"y" * 32)
    shown = []
    for signature in (
        StandardWebhooks(WHSEC),
        StripeSignature("whsec_stripe"),
        SlackSignature("slack"),
        HmacSignature("hmac-secret", header="X-Sig"),
    ):
        shown.append(repr(signature))
        with pytest.raises(SignatureError) as caught:
            read_webhook(
                BODY,
                {
                    **headers,
                    **stripe(secret=b"bad"),
                    **slack(secret=b"bad"),
                    "X-Sig": "1" * 64,
                },
                signature=signature,
            )
        shown.append(str(caught.value))
        assert caught.value.__cause__ is None
    text = " ".join(shown)
    for secret in (
        "whsec_",
        "stripe",
        "slack",
        "hmac-secret",
        headers["webhook-signature"][3:],
        "1" * 64,
    ):
        assert secret not in text
    assert "***" in repr(Headers({**stripe(), **slack(), **standard()}))
    assert hexmac(b"whsec_stripe", b"")[:8] not in repr(Headers(stripe()))


# -- webhook sets -------------------------------------------------------------


class Payments(WebhookSet):
    paid = Webhook("payment.paid", Paid, match={"type": "payment.paid"})
    refunded = Webhook("payment-refunded", Refunded, match={"type": "payment.refunded"})
    ping = Webhook("ping", dict)


def test_a_set_picks_by_match():
    assert Payments.read(BODY, {}, signature=None) == Paid(
        "payment.paid", Decimal("12.30")
    )
    body = b'{"type": "payment.refunded", "id": "r1"}'
    assert Payments.read(body, {}, signature=None) == Refunded("payment.refunded", "r1")


def test_one_webhook_reads_its_model():
    paid: Paid = Payments.paid.read(BODY, {}, signature=None)
    assert paid.amount == Decimal("12.30")


@pytest.mark.parametrize("body", [b'{"type": "other"}', b"[1]", b'{"x": 1}'])
def test_nothing_fits(body):
    with pytest.raises(DecodeError, match="0 webhooks"):
        Payments.read(body, {}, signature=None)


def test_several_fit():
    class Twice(WebhookSet):
        a = Webhook("a", dict, match={"kind": "x"})
        b = Webhook("b", dict, match={"kind": "x", "action": "y"})

    with pytest.raises(DecodeError, match="2 webhooks fit"):
        Twice.read(b'{"kind": "x", "action": "y"}', {}, signature=None)


def test_values_are_compared_as_json():
    class Flags(WebhookSet):
        on = Webhook("on", dict, match={"flag": True})
        one = Webhook("one", dict, match={"flag": 1})

    assert Flags.read(b'{"flag": true}', {}, signature=None) == {"flag": True}
    assert Flags.read(b'{"flag": 1.0}', {}, signature=None) == {"flag": 1.0}


def test_find_treats_underscores_and_hyphens_alike():
    assert Payments.find("payment_refunded") is Payments.refunded
    assert Payments.find("ping-created", "ping") is Payments.ping
    with pytest.raises(KeyError, match="payment"):
        Payments.find("payment-paied")


def test_a_set_checks_the_signature_first():
    with pytest.raises(SignatureError):
        Payments.read(b"{nope", {}, signature=HmacSignature("k", header="X-Sig"))


def test_two_webhooks_with_one_name_are_refused():
    with pytest.raises(TypeError, match="two webhooks"):

        class Bad(WebhookSet):
            a = Webhook("x_y", dict)
            b = Webhook("x-y", dict)


def test_a_union_model():
    hook = Webhook("any", Union[Paid, Refunded])
    assert hook.read(BODY, {}, signature=None) == Paid("payment.paid", Decimal("12.30"))


def test_json_of_the_parse_is_not_rounded():
    raw = (
        json.dumps({"type": "payment.paid", "amount": 0.1})
        .replace("0.1", "0.10000000000000000001")
        .encode()
    )
    assert Payments.read(raw, {}, signature=None).amount == Decimal(
        "0.10000000000000000001"
    )


# -- after the review ---------------------------------------------------------


def test_raw_bytes_that_look_like_whsec_are_the_key_itself(now):
    key = b"whsec_YWJj"
    read_webhook(BODY, standard(key=key), signature=StandardWebhooks(key))
    with pytest.raises(SignatureError):
        read_webhook(BODY, standard(key=b"abc"), signature=StandardWebhooks(key))


def test_secrets_from_a_generator(now):
    signature = StandardWebhooks(
        secret for secret in ["whsec_" + base64.b64encode(b"x" * 32).decode(), WHSEC]
    )
    read_webhook(BODY, standard(), signature=signature)


def test_long_numbers_are_not_rounded_into_another_match():
    class Big(WebhookSet):
        even = Webhook("even", dict, match={"n": 9007199254740992})
        odd = Webhook("odd", dict, match={"n": 9007199254740993})
        tenth = Webhook("tenth", dict, match={"n": 0.1})

    assert Big.read(b'{"n": 9007199254740993.0}', {}, signature=None) == {
        "n": 9007199254740993.0
    }
    with pytest.raises(DecodeError, match="0 webhooks"):
        Big.read(b'{"n": 9007199254740992.5}', {}, signature=None)
    assert Big.read(b'{"n": 0.1}', {}, signature=None) == {"n": 0.1}
    assert Big.read(b'{"n": 1e-1}', {}, signature=None) == {"n": 0.1}


def test_a_secret_without_whsec_is_base64_too(now):
    read_webhook(
        BODY, standard(), signature=StandardWebhooks(base64.b64encode(KEY).decode())
    )
    with pytest.raises(ValueError, match="base64"):
        StandardWebhooks("not base64!")


def test_a_subclass_replaces_a_webhook():
    class Mine(Payments):
        paid = Webhook("payment.paid", dict, match={"type": "payment.paid"})
        ping = None

    assert Mine.read(BODY, {}, signature=None) == {
        "type": "payment.paid",
        "amount": 12.3,
    }
    assert Mine.find("payment.paid") is Mine.paid
    with pytest.raises(KeyError):
        Mine.find("ping")
    assert Payments.read(BODY, {}, signature=None) == Paid(
        "payment.paid", Decimal("12.30")
    )


def test_the_converter_of_the_set_reads_its_webhooks():
    from wirecall import Converter, camel_case

    @dataclass
    class Order:
        order_id: str

    class Orders(WebhookSet):
        converter = Converter(field_name=camel_case)
        made = Webhook("made", Order)

    assert Orders.made.read(b'{"orderId": "o1"}', {}, signature=None) == Order("o1")


def test_nested_values_are_compared_as_json():
    class Nested(WebhookSet):
        a = Webhook("a", dict, match={"x": [1]})

    with pytest.raises(DecodeError, match="0 webhooks"):
        Nested.read(b'{"x": [true]}', {}, signature=None)
    assert Nested.read(b'{"x": [1.0]}', {}, signature=None) == {"x": [1.0]}


def test_a_subclass_converter_reaches_inherited_webhooks():
    from wirecall import Converter, camel_case

    @dataclass
    class Order:
        order_id: str

    class Orders(WebhookSet):
        made = Webhook("made", Order)

    class CamelOrders(Orders):
        converter = Converter(field_name=camel_case)

    assert CamelOrders.made.read(b'{"orderId": "o1"}', {}, signature=None) == Order(
        "o1"
    )
    assert CamelOrders.find("made") is CamelOrders.made
    with pytest.raises(DecodeError):
        Orders.made.read(b'{"orderId": "o1"}', {}, signature=None)

    class Other(WebhookSet):
        taken = Orders.made

    assert Other.taken is not Orders.made and Orders.made._owner is Orders


def test_the_header_of_an_hmac_signature_is_hidden():
    seen = []

    class Logging(HmacSignature):
        def verify(self, body, headers):
            seen.append(repr(headers))
            super().verify(body, headers)

    value = hexmac(b"k", BODY)
    read_webhook(
        BODY, {"X-My-Signature": value}, signature=Logging("k", header="X-My-Signature")
    )
    assert value not in seen[0] and "***" in seen[0]
