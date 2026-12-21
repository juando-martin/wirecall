# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Getting OAuth2 tokens with client credentials or a refresh token."""

from __future__ import annotations

import base64
import inspect
import json
import math
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal, Optional, Union
from urllib.parse import parse_qsl, quote_plus, urlencode, urlsplit, urlunsplit

from ._clock import get_clock
from ._errors import TokenError
from ._messages import Request, Response, Timeout

# The fields that the helpers set themselves.
_OWN_FIELDS = frozenset(
    {"grant_type", "scope", "client_id", "client_secret", "refresh_token"}
)
# The error codes of RFC 6749, section 5.2. Other codes may say too much.
_KNOWN_ERRORS = frozenset(
    {
        "invalid_request",
        "invalid_client",
        "invalid_grant",
        "unauthorized_client",
        "unsupported_grant_type",
        "invalid_scope",
    }
)
_DEADLINE = 60.0


@dataclass(frozen=True)
class Token:
    """An access token, and what the server said about it.

    A function for `RefreshingAuth` can return it in place of a string, and so
    can an endpoint, as in ``def log_in(self, ...) -> Token``.

    Args:
        access_token: The token to send.
        expires_in: Seconds that it is valid from now, if the server said so.
            `RefreshingAuth` then renews it before it expires. Text such as
            ``"3600"``, which some servers send, is accepted; a value that is
            not a number above zero counts as unknown.
        refresh_token: A token to get the next one with, if there is one.
    """

    access_token: str
    # Text too, so that an endpoint returning a Token accepts what servers send.
    expires_in: Union[float, str, None] = None
    refresh_token: Optional[str] = None

    def __repr__(self) -> str:
        refresh = ", refresh_token='***'" if self.refresh_token else ""
        return f"Token(access_token='***', expires_in={self.expires_in!r}{refresh})"


def seconds_of(value: Any) -> Optional[float]:
    """Read ``expires_in``: a number, or a number in a string, above zero."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value)
        except (ValueError, OverflowError):
            return None
    if not isinstance(value, (int, float)):
        return None
    try:
        seconds = float(value)
    except OverflowError:
        return None
    return seconds if math.isfinite(seconds) and seconds > 0 else None


def _shown(url: str) -> str:
    """Return the URL without its query, for messages and ``repr()``."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def _check_url(url: str, allow_http: bool) -> None:
    """Reject a token URL that would put the secret at risk."""
    if not isinstance(url, str):
        raise TypeError(f"token_url must be a string, not {type(url).__name__}")
    parts = urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ValueError("token_url must be a complete https URL")
    if parts.scheme == "http" and not allow_http:
        raise ValueError(
            "token_url must use https, because the secret would be sent in clear; "
            "pass allow_http=True for a test or internal server"
        )
    if parts.username is not None or parts.password is not None:
        raise ValueError("token_url cannot contain a user name or a password")
    if parts.fragment:
        raise ValueError("token_url cannot have a fragment")


def _body(response: Response) -> dict[str, Any]:
    """Return the JSON object of an answer, or an empty one."""
    try:
        value = json.loads(response.content)
    except (ValueError, UnicodeDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _error(response: Response, message: str, body: Mapping[str, Any]) -> TokenError:
    """Return the error for an answer without a usable token."""
    code = body.get("error")
    code = code if isinstance(code, str) else None
    description = body.get("error_description")
    description = description if isinstance(description, str) else None
    text = f"POST {_shown(str(response.request.url))}: {response.status_code}"
    if code in _KNOWN_ERRORS:
        text += f", {code}"
    return TokenError(
        f"{text}; {message}", error=code, description=description, response=response
    )


def _new_refresh_token(response: Response) -> Optional[str]:
    """Return the refresh token of a successful answer, if it has a new one."""
    if not 200 <= response.status_code < 300:
        return None
    value = _body(response).get("refresh_token")
    return value if isinstance(value, str) and value else None


def read_token(response: Response) -> Token:
    """Read the answer of a token endpoint.

    Raises:
        TokenError: The answer has no token that can be used.
    """
    body = _body(response)
    if 300 <= response.status_code < 400:
        raise _error(response, "redirects are not followed", body)
    if not 200 <= response.status_code < 300:
        raise _error(response, "no token", body)
    access = body.get("access_token")
    if "error" in body and access is None:
        raise _error(response, "no token", body)
    if not isinstance(access, str) or not access:
        raise _error(response, "the answer has no access_token", body)
    kind = body.get("token_type")
    if kind is not None and (not isinstance(kind, str) or kind.lower() != "bearer"):
        raise _error(response, "the token is not a bearer token", body)
    refresh = body.get("refresh_token")
    if refresh == "":
        refresh = None
    if refresh is not None and not isinstance(refresh, str):
        raise _error(response, "refresh_token is not a string", body)
    return Token(access, seconds_of(body.get("expires_in")), refresh)


class _TokenRequest:
    """What both helpers share: the URL, the client and how to send."""

    def __init__(
        self,
        token_url: str,
        client_id: str,
        client_secret: Optional[str],
        scope: Optional[str],
        client_auth: Literal["basic", "body"],
        params: Optional[Mapping[str, str]],
        timeout: Timeout,
        transport: Any,
        allow_http: bool,
    ) -> None:
        _check_url(token_url, allow_http)
        if client_auth not in ("basic", "body"):
            raise ValueError(
                f"client_auth must be 'basic' or 'body', not {client_auth!r}"
            )
        given = dict(params or {})
        if taken := sorted(_OWN_FIELDS.intersection(given)):
            raise ValueError(f"params cannot set {taken[0]!r}; the helper sets it")
        for name, value in given.items():
            if not isinstance(name, str) or not isinstance(value, str):
                raise TypeError("the names and values of params must be strings")
        if hasattr(transport, "__aenter__") and not hasattr(transport, "__enter__"):
            raise TypeError(
                "the transport of a token helper must be a sync one, such as "
                "HttpxTransport; async clients run the helper in a worker thread"
            )
        self.url = token_url
        self.client_id = client_id
        self._secret = client_secret
        self._scope = scope
        self._client_auth = client_auth
        self._params = given
        self._timeout = timeout
        self._transport = transport

    def post(self, fields: dict[str, str]) -> Response:
        """Send the form, and return the answer with its body read."""
        from ._client import Client

        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        }
        fields = dict(fields)
        if self._scope is not None:
            fields["scope"] = self._scope
        fields.update(self._params)
        if self._secret is not None and self._client_auth == "basic":
            pair = f"{quote_plus(self.client_id)}:{quote_plus(self._secret)}"
            encoded = base64.b64encode(pair.encode()).decode("ascii")
            headers["Authorization"] = f"Basic {encoded}"
        else:
            fields["client_id"] = self.client_id
            if self._secret is not None:
                fields["client_secret"] = self._secret
        request = Request(
            "POST", self.url, headers=headers, content=urlencode(fields).encode()
        )
        request._secret_query = frozenset(
            name for name, _ in parse_qsl(urlsplit(self.url).query)
        )
        with Client(
            _shown(self.url),
            transport=self._transport,
            timeout=self._timeout,
            deadline=_DEADLINE,
            retry=None,
        ) as client:
            from ._clock import Deadline

            request.timeout = self._timeout
            request._deadline = Deadline(_DEADLINE)
            request._settings = client._settings(
                {
                    "follow_redirects": False,
                    "raise_for_status": False,
                    "request_rate_limit": None,
                },
                None,
                False,
            )
            response = client.send(request, stream=False)
            response.close()
            return response

    def describe(self, kind: str) -> str:
        """Return the ``repr()`` of a helper."""
        return f"{kind}({_shown(self.url)!r}, client_id={self.client_id!r})"


class ClientCredentials:
    """Gets a token with the client credentials of an application.

    Give it to `RefreshingAuth`, which calls it when it needs a token::

        auth = RefreshingAuth(ClientCredentials(url, "id", "secret", scope="read"))

    It works in sync and async clients. An async client runs it in a worker
    thread.

    Args:
        token_url: The complete URL of the token endpoint. It must use https.
        client_id: The id of the application.
        client_secret: Its secret.
        scope: Scopes, separated by spaces. Left out if not given.
        client_auth: ``"basic"`` sends the id and the secret with HTTP Basic,
            ``"body"`` in the form, for servers that accept only that.
        params: More form fields, such as ``{"audience": "..."}``.
        timeout: Seconds for each wait, or a ``(connect, read)`` pair. The whole
            request also has a deadline of 60 s.
        transport: A sync transport, for a proxy, a private certificate
            authority or a test. You close it. Without it, each fetch opens and
            closes a connection.
        allow_http: Also accept an ``http`` URL, which sends the secret in clear.

    Raises:
        TokenError: The server gave no token. Failures without an answer are
            the usual `TransportError`.
    """

    def __init__(
        self,
        token_url: str,
        client_id: str,
        client_secret: str,
        *,
        scope: Optional[str] = None,
        client_auth: Literal["basic", "body"] = "basic",
        params: Optional[Mapping[str, str]] = None,
        timeout: Timeout = (5, 30),
        transport: Any = None,
        allow_http: bool = False,
    ) -> None:
        self._request = _TokenRequest(
            token_url,
            client_id,
            client_secret,
            scope,
            client_auth,
            params,
            timeout,
            transport,
            allow_http,
        )

    def __call__(self) -> Token:
        """Ask for a token."""
        return read_token(self._request.post({"grant_type": "client_credentials"}))

    def __repr__(self) -> str:
        return self._request.describe("ClientCredentials")


class RefreshToken:
    """Gets a token with a refresh token, and keeps the one that replaces it.

    Give it to `RefreshingAuth`, which calls it when it needs a token. If the
    server replaces the refresh token, the new one is kept and passed to
    ``save``, before the access token is used. Only one process may use a
    refresh token, and the object has to live as long as the user's session.

    Args:
        token_url: The complete URL of the token endpoint. It must use https.
        client_id: The id of the application.
        client_secret: Its secret, or ``None`` for a public client.
        refresh_token: The refresh token to start with.
        save: Called with each new refresh token, to store it. If it raises,
            the call raises the same error, and the next fetch calls it again
            before it asks the server. It must not be async, and should return
            soon.
        scope: Scopes, separated by spaces. Left out if not given.
        client_auth: ``"basic"`` sends the id and the secret with HTTP Basic,
            ``"body"`` in the form.
        params: More form fields.
        timeout: Seconds for each wait, or a ``(connect, read)`` pair. The whole
            request also has a deadline of 60 s.
        transport: A sync transport. You close it.
        allow_http: Also accept an ``http`` URL, which sends the secrets in clear.

    Raises:
        TokenError: The server gave no token. ``error.error`` is
            ``"invalid_grant"`` when the user has to sign in again.
    """

    def __init__(
        self,
        token_url: str,
        client_id: str,
        client_secret: Optional[str] = None,
        *,
        refresh_token: str,
        save: Optional[Callable[[str], object]] = None,
        scope: Optional[str] = None,
        client_auth: Literal["basic", "body"] = "basic",
        params: Optional[Mapping[str, str]] = None,
        timeout: Timeout = (5, 30),
        transport: Any = None,
        allow_http: bool = False,
    ) -> None:
        self._request = _TokenRequest(
            token_url,
            client_id,
            client_secret,
            scope,
            client_auth,
            params,
            timeout,
            transport,
            allow_http,
        )
        if not isinstance(refresh_token, str) or not refresh_token:
            raise ValueError("refresh_token must be a string that is not empty")
        if save is not None and (
            inspect.iscoroutinefunction(save)
            or inspect.iscoroutinefunction(getattr(save, "__call__", None))  # noqa: B004
        ):
            raise TypeError(
                "save cannot be async; it runs in a worker thread, where it can use "
                "anyio.from_thread.run()"
            )
        self._current = refresh_token
        self._save_to = save
        self._unsaved: Optional[str] = None
        self._lock = threading.Lock()
        self._number = 0
        self._last: Optional[Token] = None
        # When the request for the last token was sent, on the clock of then.
        self._sent = 0.0
        self._clock = get_clock()

    def __call__(self) -> Token:
        """Ask for a token, unless another call just got one."""
        seen = self._number
        with self._lock:
            # A token that failed to save comes first, even for a call that waited.
            if self._unsaved is not None:
                self._save(self._unsaved)
            if self._number != seen and self._last is not None:
                older = self._older(self._last)
                if older is not None:
                    return older
            clock = get_clock()
            sent = clock.monotonic()
            response = self._request.post(
                {"grant_type": "refresh_token", "refresh_token": self._current}
            )
            new = _new_refresh_token(response)
            if new is not None and new != self._current:
                self._current = self._unsaved = new
                self._save(new)
            token = read_token(response)
            self._last, self._sent, self._clock = token, sent, clock
            self._number += 1
            return token

    def _older(self, token: Token) -> Optional[Token]:
        """Return the token of another call, with the life that it has left.

        The caller counts ``expires_in`` from when it began to wait, which may be
        long after the request for the token was sent.

        Returns:
            The token, or ``None`` if it has expired meanwhile.
        """
        life = seconds_of(token.expires_in)
        clock = get_clock()
        if life is None or clock is not self._clock:
            return token
        left = life - (clock.monotonic() - self._sent)
        return replace(token, expires_in=left) if left > 0 else None

    def _save(self, token: str) -> None:
        """Pass a new refresh token to ``save``."""
        if self._save_to is not None:
            result = self._save_to(token)
            if inspect.isawaitable(result):
                if inspect.iscoroutine(result):
                    result.close()
                raise TypeError("save returned an awaitable; it cannot be async")
        self._unsaved = None

    def __repr__(self) -> str:
        return self._request.describe("RefreshToken")
