# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Checking the signature of a webhook and reading its body."""

from __future__ import annotations

import base64
import binascii
import copy
import difflib
import hashlib
import hmac
import json
import math
import re
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any, ClassVar, Generic, Optional, Protocol, TypeVar, Union, overload

from ._clock import get_clock
from ._converter import Converter, ConverterProtocol, StructureError
from ._errors import DecodeError, SignatureError, WirecallError
from ._headers import Headers, HeaderSource
from ._readers import NO_ANNOTATION
from ._types import type_name

T = TypeVar("T")

Secret = Union[str, bytes, Sequence[Union[str, bytes]]]

# Timestamps are seconds since the epoch, written with digits only.
_SECONDS = re.compile(r"[0-9]{1,12}")
_DIGESTS = {"sha1": hashlib.sha1, "sha256": hashlib.sha256, "sha512": hashlib.sha512}


class WebhookSignature(Protocol):
    """Checks the signature of a webhook.

    A class of your own can implement it, for a scheme that the library does
    not know.
    """

    def verify(self, body: bytes, headers: Headers) -> None:
        """Return if the signature is valid, or raise `SignatureError`.

        Args:
            body: The body, as it arrived.
            headers: The header fields of the request.
        """
        ...


def _secrets(secret: Secret) -> tuple[bytes, ...]:
    """Return the secrets as bytes, refusing empty ones."""
    items: Sequence[Union[str, bytes]]
    items = [secret] if isinstance(secret, (str, bytes)) else list(secret)
    if not items:
        raise ValueError("the list of secrets is empty")
    found = []
    for item in items:
        if isinstance(item, str):
            if not item.strip():
                raise ValueError("a secret is empty")
            found.append(item.encode())
        elif isinstance(item, bytes):
            if not item:
                raise ValueError("a secret is empty")
            found.append(item)
        else:
            raise TypeError(
                f"a secret must be a string or bytes, not {type(item).__name__}"
            )
    return tuple(found)


def _tolerance(value: Optional[float]) -> Optional[float]:
    """Check the seconds that a timestamp may differ from now."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(
            f"tolerance must be a number or None, not {type(value).__name__}"
        )
    if not (math.isfinite(value) and value > 0):
        raise ValueError(f"tolerance must be finite and above zero, not {value!r}")
    return float(value)


def _one(headers: Headers, name: str) -> str:
    """Return the only value of a header, or raise."""
    values = headers.get_all(name)
    if not values:
        raise SignatureError(f"the header {name} is missing")
    if len(values) > 1:
        raise SignatureError(f"the header {name} arrived more than once")
    return values[0]


def _check_time(value: str, name: str, tolerance: Optional[float]) -> None:
    """Check a timestamp of seconds against the clock."""
    if not _SECONDS.fullmatch(value):
        raise SignatureError(f"the header {name} is not a timestamp")
    if tolerance is not None:
        age = get_clock().time() - int(value)
        if age > tolerance:
            raise SignatureError(f"the signature is older than {tolerance:g} s")
        if -age > tolerance:
            raise SignatureError(
                f"the signature is dated more than {tolerance:g} s in the future"
            )


def _from_hex(value: str, size: int) -> Optional[bytes]:
    """Decode hex of exactly one digest, or return None."""
    if len(value) != 2 * size or not re.fullmatch(r"[0-9a-fA-F]+", value):
        return None
    return bytes.fromhex(value)


def _from_base64(value: str, size: int) -> Optional[bytes]:
    """Decode base64 of exactly one digest, or return None."""
    try:
        decoded = base64.b64decode(value.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError):
        return None
    return decoded if len(decoded) == size else None


def _matches(
    secrets: tuple[bytes, ...],
    signed: bytes,
    given: list[bytes],
    digest: str = "sha256",
) -> bool:
    """Tell whether any secret gives any of the signatures."""
    make = _DIGESTS[digest]
    found = False
    for secret in secrets:
        expected = hmac.new(secret, signed, make).digest()
        for signature in given:
            # No early return, so that the time does not tell which matched.
            found |= hmac.compare_digest(expected, signature)
    return found


class HmacSignature:
    """An HMAC of the body alone, in one header.

    GitHub is ``HmacSignature(secret, header="X-Hub-Signature-256",
    prefix="sha256=")``, Shopify ``HmacSignature(secret,
    header="X-Shopify-Hmac-Sha256", encoding="base64")``. No time is signed, so
    a recorded request can be sent again.

    Args:
        secret: The secret, or several, of which any may match.
        header: The header with the signature.
        prefix: Text before the signature, such as ``"sha256="``.
        encoding: ``"hex"`` or ``"base64"``.
        digest: ``"sha256"``, ``"sha1"`` or ``"sha512"``.
    """

    def __init__(
        self,
        secret: Secret,
        *,
        header: str,
        prefix: str = "",
        encoding: str = "hex",
        digest: str = "sha256",
    ) -> None:
        if encoding not in ("hex", "base64"):
            raise ValueError(f"encoding must be 'hex' or 'base64', not {encoding!r}")
        if digest not in _DIGESTS:
            raise ValueError(
                f"digest must be one of {sorted(_DIGESTS)}, not {digest!r}"
            )
        if not isinstance(header, str) or not header:
            raise ValueError("header must name the header with the signature")
        self._secrets = _secrets(secret)
        self.header = header
        self._prefix = prefix
        self._encoding = encoding
        self._digest = digest

    def verify(self, body: bytes, headers: Headers) -> None:
        """Check the HMAC of the body."""
        value = _one(headers, self.header)
        if not value.startswith(self._prefix):
            raise SignatureError(f"the header {self.header} has another form")
        rest = value[len(self._prefix) :]
        size = _DIGESTS[self._digest]().digest_size
        decode = _from_hex if self._encoding == "hex" else _from_base64
        signature = decode(rest, size)
        if signature is None:
            raise SignatureError(f"the header {self.header} has another form")
        if not _matches(self._secrets, body, [signature], self._digest):
            raise SignatureError("the signature does not match")

    def __repr__(self) -> str:
        return f"HmacSignature(header={self.header!r})"


class StandardWebhooks:
    """The signatures of the Standard Webhooks specification.

    OpenAI, Svix and the services built on it use them. The headers are
    ``webhook-id``, ``webhook-timestamp`` and ``webhook-signature``, or the same
    with ``svix-``.

    Args:
        secret: The secret as the API shows it: base64, with ``whsec_`` in front
            or without; or the key itself as bytes; or several, of which any may
            match.
        tolerance: Seconds that the timestamp may differ from now, or ``None``
            for no check, as for recorded requests in tests.
    """

    def __init__(self, secret: Secret, *, tolerance: Optional[float] = 300) -> None:
        decoded = []
        given = [secret] if isinstance(secret, (str, bytes)) else list(secret)
        # Only a text is in the form of the API; bytes are the key itself.
        for item, original in zip(_secrets(given), given, strict=True):
            if isinstance(original, str):
                # As the reference libraries do: base64, with whsec_ or without.
                try:
                    item = base64.b64decode(item.removeprefix(b"whsec_"), validate=True)
                except (binascii.Error, ValueError):
                    raise ValueError("a secret is not valid base64") from None
                if not item:
                    raise ValueError("a secret is empty")
            decoded.append(item)
        self._secrets = tuple(decoded)
        self._tolerance = _tolerance(tolerance)

    def verify(self, body: bytes, headers: Headers) -> None:
        """Check the signature of ``id.timestamp.body``."""
        prefix = "webhook-" if "webhook-signature" in headers else "svix-"
        ident = _one(headers, f"{prefix}id")
        stamp = _one(headers, f"{prefix}timestamp")
        value = _one(headers, f"{prefix}signature")
        _check_time(stamp, f"{prefix}timestamp", self._tolerance)
        if not ident.isascii() or "." in ident or not ident:
            raise SignatureError(f"the header {prefix}id has another form")
        given = []
        for entry in value.split():
            version, comma, signature = entry.partition(",")
            if comma and version == "v1":
                decoded = _from_base64(signature, 32)
                if decoded is not None:
                    given.append(decoded)
        if not given:
            raise SignatureError(f"the header {prefix}signature has no v1 signature")
        signed = f"{ident}.{stamp}.".encode() + body
        if not _matches(self._secrets, signed, given):
            raise SignatureError("the signature does not match")

    def __repr__(self) -> str:
        return f"StandardWebhooks(tolerance={self._tolerance!r})"


class StripeSignature:
    """The ``Stripe-Signature`` header of Stripe.

    Args:
        secret: The signing secret of the endpoint, ``whsec_...``, used as it
            is; or several, of which any may match.
        tolerance: Seconds that the timestamp may differ from now, or ``None``.
    """

    def __init__(self, secret: Secret, *, tolerance: Optional[float] = 300) -> None:
        self._secrets = _secrets(secret)
        self._tolerance = _tolerance(tolerance)

    def verify(self, body: bytes, headers: Headers) -> None:
        """Check the signature of ``timestamp.body``."""
        value = _one(headers, "Stripe-Signature")
        stamps, given = [], []
        for item in value.split(","):
            key, equals, rest = item.strip().partition("=")
            if not equals:
                raise SignatureError("the header Stripe-Signature has another form")
            if key == "t":
                stamps.append(rest)
            elif key == "v1":
                decoded = _from_hex(rest, 32)
                if decoded is not None:
                    given.append(decoded)
        if len(stamps) != 1:
            raise SignatureError("the header Stripe-Signature needs one timestamp")
        _check_time(stamps[0], "Stripe-Signature", self._tolerance)
        if not given:
            raise SignatureError("the header Stripe-Signature has no v1 signature")
        signed = f"{stamps[0]}.".encode() + body
        if not _matches(self._secrets, signed, given):
            raise SignatureError("the signature does not match")

    def __repr__(self) -> str:
        return f"StripeSignature(tolerance={self._tolerance!r})"


class SlackSignature:
    """The signatures of Slack, ``X-Slack-Signature: v0=...``.

    Args:
        secret: The signing secret of the app; or several, of which any may
            match.
        tolerance: Seconds that the timestamp may differ from now, or ``None``.
    """

    def __init__(self, secret: Secret, *, tolerance: Optional[float] = 300) -> None:
        self._secrets = _secrets(secret)
        self._tolerance = _tolerance(tolerance)

    def verify(self, body: bytes, headers: Headers) -> None:
        """Check the signature of ``v0:timestamp:body``."""
        stamp = _one(headers, "X-Slack-Request-Timestamp")
        value = _one(headers, "X-Slack-Signature")
        _check_time(stamp, "X-Slack-Request-Timestamp", self._tolerance)
        version, equals, rest = value.partition("=")
        decoded = _from_hex(rest, 32) if equals and version == "v0" else None
        if decoded is None:
            raise SignatureError("the header X-Slack-Signature has another form")
        signed = f"v0:{stamp}:".encode() + body
        if not _matches(self._secrets, signed, [decoded]):
            raise SignatureError("the signature does not match")

    def __repr__(self) -> str:
        return f"SlackSignature(tolerance={self._tolerance!r})"


def _raw(body: Any) -> bytes:
    """Return the body as bytes, refusing what has lost its original bytes."""
    if isinstance(body, (bytes, bytearray, memoryview)):
        return bytes(body)
    raise TypeError(
        f"the body must be the raw bytes that arrived, not {type(body).__name__}: "
        "a signature covers the exact bytes, which parsing or decoding changes"
    )


def _verified(
    body: Any, headers: HeaderSource, signature: Any
) -> tuple[bytes, Headers]:
    """Check the signature, and return the body and the headers."""
    raw = _raw(body)
    found = Headers(headers)
    if isinstance(signature, HmacSignature):
        # A header of its own choice holds a signature too.
        found._secret = frozenset({signature.header.lower()})
    if signature is not None:
        signature.verify(raw, found)
    return raw, found


def _parse(
    raw: bytes, model: Any, converter: Optional[ConverterProtocol], label: str
) -> Any:
    """Read the body as the model."""
    if model is bytes:
        return raw
    if model is str:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as error:
            raise DecodeError(f"{label}: the body is not UTF-8: {error}") from None
    reader = converter if converter is not None else _default_converter()
    tp = Any if model is NO_ANNOTATION else model
    if not raw.strip():
        raise DecodeError(f"{label}: the body is empty")
    try:
        data = reader.load_json(raw, tp)
    except ValueError as error:
        raise DecodeError(f"{label}: the body is not JSON: {error}") from None
    if model is NO_ANNOTATION:
        return data
    try:
        return reader.structure(data, tp)
    except StructureError as error:
        raise DecodeError(
            f"{label}: {type_name(tp)}{error.path}: {error.reason}"
        ) from error
    except WirecallError:
        raise
    except Exception as error:
        raise DecodeError(f"{label}: {type(error).__name__}: {error}") from error


_converter: Optional[Converter] = None


def _default_converter() -> Converter:
    """Return a converter with the default settings, made once."""
    global _converter
    if _converter is None:
        _converter = Converter()
    return _converter


@overload
def read_webhook(
    body: Union[bytes, bytearray, memoryview],
    headers: HeaderSource,
    *,
    signature: Optional[WebhookSignature],
    model: type[T],
    converter: Optional[ConverterProtocol] = None,
) -> T: ...
@overload
def read_webhook(
    body: Union[bytes, bytearray, memoryview],
    headers: HeaderSource,
    *,
    signature: Optional[WebhookSignature],
    model: Any = ...,
    converter: Optional[ConverterProtocol] = None,
) -> Any: ...
def read_webhook(
    body: Union[bytes, bytearray, memoryview],
    headers: HeaderSource,
    *,
    signature: Optional[WebhookSignature],
    model: Any = NO_ANNOTATION,
    converter: Optional[ConverterProtocol] = None,
) -> Any:
    """Check the signature of a webhook, and read its body.

    The signature is checked on the bytes as they arrived, before anything is
    parsed. Use it in any web framework, with the raw body of the request.

    Args:
        body: The raw bytes of the body.
        headers: The header fields: a mapping, such as the headers of a web
            framework, or a list of pairs.
        signature: The check, such as `StandardWebhooks`, or ``None`` for none.
            It has no default, so that leaving it out is never an accident.
        model: The type to read: a model, ``bytes``, ``str``, or nothing for
            plain JSON.
        converter: The converter, such as that of your client; by default one
            with the default settings.

    Returns:
        The body, read as ``model``.

    Raises:
        SignatureError: The signature is missing or does not match.
        DecodeError: The body is not JSON, or does not fit the model.
    """
    raw, _ = _verified(body, headers, signature)
    return _parse(raw, model, converter, "webhook")


def _same_json(a: Any, b: Any) -> bool:
    """Compare two JSON values as JSON does: true is not 1."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    numbers = (int, float, Decimal)
    if isinstance(a, numbers) and isinstance(b, numbers):
        return _exact(a) == _exact(b)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(map(_same_json, a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same_json(a[k], b[k]) for k in a)
    return type(a) is type(b) and a == b


def _exact(number: Union[int, float, Decimal]) -> Union[int, Decimal]:
    """Return a number as its JSON text means it, so that ``0.1`` is ``0.1``."""
    if isinstance(number, float) and math.isfinite(number):
        return Decimal(repr(number))
    return number  # type: ignore[return-value]


def _is_set(owner: object) -> bool:
    """Tell whether something is a subclass of `WebhookSet`."""
    return isinstance(owner, type) and issubclass(owner, WebhookSet)


def _norm(name: str) -> str:
    """Return a name in which ``_`` and ``-`` count the same."""
    return name.replace("_", "-")


class Webhook(Generic[T]):
    """One webhook that an API sends: its name, model and constants.

    Args:
        name: The name in the definition.
        model: The type of its body.
        match: Properties of the body whose values tell this webhook apart.
    """

    @overload
    def __init__(
        self: Webhook[T],
        name: str,
        model: type[T],
        *,
        match: Optional[Mapping[str, Any]] = None,
    ) -> None: ...
    @overload
    def __init__(
        self: Webhook[Any],
        name: str,
        model: Any,
        *,
        match: Optional[Mapping[str, Any]] = None,
    ) -> None: ...
    def __init__(
        self, name: str, model: Any, *, match: Optional[Mapping[str, Any]] = None
    ) -> None:
        self.name = name
        self.model = model
        self.match: dict[str, Any] = dict(match or {})
        # The set whose converter it uses, and its copies for other sets.
        self._owner: Optional[type[WebhookSet]] = None
        self._copies: dict[type[WebhookSet], Webhook[T]] = {}

    def __set_name__(self, owner: type, name: str) -> None:
        # Only the first set: another one that takes it in gets a copy.
        if self._owner is None and _is_set(owner):
            self._owner = owner

    def __get__(self, instance: object, owner: Optional[type] = None) -> Webhook[T]:
        """Return the webhook as the set it is read from has it."""
        if owner is None or owner is self._owner or not _is_set(owner):
            return self
        return self._in(owner)

    def _in(self, owner: type[WebhookSet]) -> Webhook[T]:
        """Return the copy that uses the converter of another set."""
        if owner is self._owner:
            return self
        found = self._copies.get(owner)
        if found is None:
            found = copy.copy(self)
            found._owner, found._copies = owner, {}
            self._copies[owner] = found
        return found

    def read(
        self,
        body: Union[bytes, bytearray, memoryview],
        headers: HeaderSource,
        *,
        signature: Optional[WebhookSignature],
        converter: Optional[ConverterProtocol] = None,
    ) -> T:
        """Check the signature, and read the body as the model of this webhook.

        Args:
            body: The raw bytes of the body.
            headers: The header fields.
            signature: The check, or ``None`` for none.
            converter: The converter; by default that of the `WebhookSet` that
                holds it, or one with the default settings.

        Raises:
            SignatureError: The signature is missing or does not match.
            DecodeError: The body does not fit the model.
        """
        raw, _ = _verified(body, headers, signature)
        if converter is None and self._owner is not None:
            converter = self._owner.converter
        result: T = _parse(raw, self.model, converter, f"webhook {self.name}")
        return result

    def fits(self, data: Any) -> bool:
        """Tell whether parsed JSON has every value of ``match``."""
        if not self.match or not isinstance(data, dict):
            return False
        return all(
            key in data and _same_json(data[key], value)
            for key, value in self.match.items()
        )

    def __repr__(self) -> str:
        return f"Webhook({self.name!r})"


class WebhookSet:
    """The webhooks of an API, as attributes of a subclass.

    The generator writes one for a definition with webhooks. A subclass may
    replace a webhook by giving its attribute another one, or ``None``.

    Attributes:
        converter: Reads the bodies, unless a call passes another; ``None`` for
            one with the default settings.
    """

    converter: ClassVar[Optional[ConverterProtocol]] = None
    _webhooks: ClassVar[dict[str, Webhook[Any]]] = {}

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        # By attribute, so that a subclass replaces what it inherits.
        attributes: dict[str, Any] = {}
        for klass in reversed(cls.__mro__):
            attributes.update(vars(klass))
        found: dict[str, Webhook[Any]] = {}
        for value in attributes.values():
            if isinstance(value, Webhook):
                key = _norm(value.name)
                other = found.get(key)
                if other is not None and other is not value:
                    raise TypeError(f"two webhooks are called {value.name!r}")
                found[key] = value
        cls._webhooks = {key: hook._in(cls) for key, hook in found.items()}

    @classmethod
    def find(cls, *names: str) -> Webhook[Any]:
        """Return the webhook with the first of the names that exists.

        ``_`` and ``-`` count the same, as in ``find(f"{event}-{action}", event)``.

        Raises:
            KeyError: None of the names is a webhook; the message names close
                ones.
        """
        for name in names:
            found = cls._webhooks.get(_norm(name))
            if found is not None:
                return found
        close = difflib.get_close_matches(
            _norm(names[0]) if names else "", list(cls._webhooks), n=3
        )
        hint = f"; close: {', '.join(close)}" if close else ""
        raise KeyError(f"no webhook called {', '.join(map(repr, names))}{hint}")

    @classmethod
    def read(
        cls,
        body: Union[bytes, bytearray, memoryview],
        headers: HeaderSource,
        *,
        signature: Optional[WebhookSignature],
        converter: Optional[ConverterProtocol] = None,
    ) -> object:
        """Check the signature, pick the webhook by its constants, and read it.

        Args:
            body: The raw bytes of the body.
            headers: The header fields.
            signature: The check, or ``None`` for none.
            converter: The converter; by default ``converter`` of the class.

        Returns:
            The body, as the model of the webhook whose constants it has.

        Raises:
            SignatureError: The signature is missing or does not match.
            DecodeError: No webhook fits, or several do, or the body does not
                fit the model.
        """
        raw, _ = _verified(body, headers, signature)
        try:
            # Exact numbers, so that a long one is not rounded into another's match.
            data = json.loads(raw, parse_float=Decimal)
        except ValueError as error:
            raise DecodeError(f"webhook: the body is not JSON: {error}") from None
        fitting = [hook for hook in cls._webhooks.values() if hook.fits(data)]
        if len(fitting) != 1:
            names = ", ".join(hook.name for hook in fitting) or "none"
            raise DecodeError(
                f"webhook: {len(fitting)} webhooks fit the body ({names}); "
                "pick one with find()"
            )
        chosen = fitting[0]
        if converter is None:
            converter = cls.converter
        return _parse(raw, chosen.model, converter, f"webhook {chosen.name}")
