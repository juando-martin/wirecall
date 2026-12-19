# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""Adding credentials to requests."""

from __future__ import annotations

import base64
import threading
from collections.abc import Callable, Generator
from typing import Literal, Optional, Protocol, Union

from ._errors import DeadlineExceeded, WirecallError
from ._messages import Request, Response


class Auth(Protocol):
    """Adds credentials to a request, and may react to the response.

    It works like the body of a generator endpoint: it yields the request, gets
    the response, and can yield again.
    """

    def flow(self, request: Request) -> Generator[Request, Response, None]:
        """Yield the request with credentials.

        It runs again for each retry and redirect, with a fresh copy. The last
        response that it receives is the result.

        Args:
            request: A copy that may be changed.
        """
        ...


class BearerAuth:
    """Sends ``Authorization: Bearer ...``.

    Args:
        token: The token, or a function that returns it for each request.
    """

    def __init__(self, token: Union[str, Callable[[], str]]) -> None:
        self._token = token

    def flow(self, request: Request) -> Generator[Request, Response, None]:
        """Yield the request with the token."""
        token = self._token if isinstance(self._token, str) else self._token()
        request.headers["Authorization"] = f"Bearer {token}"
        yield request


class ApiKeyAuth:
    """Sends an API key in a header or in the query string.

    Args:
        name: The name of the header or of the query parameter.
        value: The key.
        location: ``"header"`` or ``"query"``.
    """

    def __init__(
        self, name: str, value: str, location: Literal["header", "query"] = "header"
    ) -> None:
        if location not in ("header", "query"):
            raise ValueError("location must be 'header' or 'query'")
        self._name = name
        self._value = value
        self._location = location

    def flow(self, request: Request) -> Generator[Request, Response, None]:
        """Yield the request with the key."""
        if self._location == "header":
            request.headers[self._name] = self._value
            request._secret_headers |= {self._name.lower()}
        else:
            request.set_query(self._name, self._value)
            request._secret_query |= {self._name}
        yield request


class BasicAuth:
    """Sends a user name and a password with HTTP Basic.

    Args:
        user: The user name, which cannot contain a colon.
        password: The password.
    """

    def __init__(self, user: str, password: str) -> None:
        if ":" in user:
            raise ValueError("the user name cannot contain a colon")
        credentials = f"{user}:{password}".encode()
        self._header = f"Basic {base64.b64encode(credentials).decode('ascii')}"

    def flow(self, request: Request) -> Generator[Request, Response, None]:
        """Yield the request with the credentials."""
        request.headers["Authorization"] = self._header
        yield request


class RefreshingAuth:
    """Sends a bearer token that is fetched when needed and kept.

    After a 401 the token is fetched again and the request is sent once more.
    Only one thread fetches at a time; the others wait and use its token.

    Args:
        get_token: Returns a new token. If it calls an endpoint of the same
            client, that endpoint needs ``auth=None``.
    """

    def __init__(self, get_token: Callable[[], str]) -> None:
        self._get_token = get_token
        self._token: Optional[str] = None
        self._lock = threading.Lock()
        self._refreshing: Optional[int] = None

    def flow(self, request: Request) -> Generator[Request, Response, None]:
        """Yield the request, and again with a new token after a 401."""
        token = self._token
        if token is None:
            token = self._refresh(None, request)
        request.headers["Authorization"] = f"Bearer {token}"
        response = yield request
        if response.status_code == 401:
            token = self._refresh(token, request)
            request.headers["Authorization"] = f"Bearer {token}"
            yield request

    def _refresh(self, old: Optional[str], request: Request) -> str:
        """Return a token that is not the old one."""
        me = threading.get_ident()
        if self._refreshing == me:
            raise WirecallError(
                "fetching a token needs a token: declare the endpoint that "
                "get_token calls with auth=None"
            )
        deadline = request._deadline
        wait = -1 if deadline is None else deadline.remaining()
        if not self._lock.acquire(timeout=wait):
            raise DeadlineExceeded(
                f"{request.describe()}: the deadline passed while another thread "
                f"was fetching a token"
            )
        try:
            if self._token is None or self._token == old:
                self._refreshing = me
                self._token = self._get_token()
            return self._token
        finally:
            self._refreshing = None
            self._lock.release()
