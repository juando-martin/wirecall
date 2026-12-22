# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""The exceptions that the library raises."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Optional, cast

if TYPE_CHECKING:
    from ._messages import BaseResponse


def _restore(cls: type[WirecallError], *args: Any) -> WirecallError:
    """Make an exception again without its constructor, which may take other values."""
    return cls.__new__(cls, *args)


class WirecallError(Exception):
    """Base class of every exception of the library."""

    def __reduce__(self) -> tuple[Any, ...]:
        """Let it be copied, and pass from one process to another.

        `Exception` would call the constructor with only the message.
        """
        args = self.args
        if isinstance(self, OSError):  # it keeps the names of files elsewhere
            args = cast(Any, OSError.__reduce__(self))[1]
        # The attributes come later, as the state, so they can lead back to it.
        return _restore, (type(self), *args), self.__dict__.copy()

    def __setstate__(self, state: Optional[dict[str, Any]]) -> None:
        """Set the attributes of a copy, also those that cannot be assigned."""
        self.__dict__.update(state or {})


class TransportError(WirecallError):
    """No response arrived, or its body was cut off."""


class ConnectError(TransportError):
    """The connection could not be opened, so nothing was sent."""


class RequestTimeout(TransportError):
    """The server took too long to accept or send data."""


class ConnectTimeout(ConnectError, RequestTimeout):
    """The connection was not opened in time."""


class PoolTimeout(RequestTimeout):
    """Every connection of the pool is in use.

    The usual causes are streams that were never closed, and asynchronous clients
    that start many more calls at once than the pool has connections.
    """


class DeadlineExceeded(TransportError):
    """The time allowed for the whole call has passed."""


class RateLimitExceeded(WirecallError):
    """A request would wait longer for a `RateLimit` than its ``max_wait``.

    The request was not sent, and is not retried. An earlier request of the same
    call may have been, such as a POST before a redirect; the message says so.
    """


class WaitTimeout(WirecallError):
    """`wait_until` reached its deadline before the condition held.

    Every call was answered; the last result was not final. Its text has the
    number of calls and the seconds, but not the result, which can hold secrets.

    Args:
        message: What happened.
        last: The last result.
        calls: How many calls were made.
        seconds: The deadline, in seconds.

    Attributes:
        last: The last result.
        calls: How many calls were made.
        seconds: The deadline, in seconds.
    """

    def __init__(
        self, message: str, *, last: Any, calls: int, seconds: Optional[float]
    ) -> None:
        super().__init__(message)
        self.last = last
        self.calls = calls
        self.seconds = seconds


class PartialError(WirecallError):
    """A call succeeded, but its answer lists parts that failed.

    The library never raises it: the status does not tell. Raise it in a method around
    an endpoint for bulk calls or ``207 Multi-Status``, so that code for several APIs
    can catch one exception. Its text has the number of failures, but not their
    content, which can hold secrets.

    Args:
        result: The whole answer, with the parts that went well.
        failures: The parts that failed, one item for each.

    Raises:
        TypeError: The failures are a mapping or a text, whose items would be only
            its keys or letters.

    Attributes:
        result: The whole answer, with the parts that went well.
        failures: The list of the parts that failed.
    """

    def __init__(self, result: Any, failures: Iterable[Any]) -> None:
        if isinstance(failures, (Mapping, str, bytes)):
            raise TypeError(
                f"failures must be a list with an item for each part, not "
                f"{type(failures).__name__}"
            )
        self.result = result
        self.failures = list(failures)
        count = len(self.failures)
        super().__init__(f"{count} {'part' if count == 1 else 'parts'} failed")


class SignatureError(WirecallError):
    """The signature of a webhook is missing, malformed, too old or wrong.

    The message says which, and names the header, but never shows a secret
    or a signature. Answer the request with 400 or 401.
    """


class TokenError(WirecallError):
    """The token endpoint of OAuth2 gave no token that can be used.

    It is not an `HTTPError`, which is about the API itself. The message holds
    the URL without its query, the status, and the error code if it is one of
    those of RFC 6749.

    Args:
        message: What went wrong.
        error: The ``error`` code of the answer.
        description: The ``error_description`` of the answer.
        response: The answer, whose body has been read.

    Attributes:
        error: The ``error`` code, such as ``"invalid_grant"``, or ``None``.
            ``"invalid_grant"`` means that the user has to sign in again.
        description: The ``error_description`` of the server, or ``None``.
        response: The answer, or ``None``.
    """

    def __init__(
        self,
        message: str,
        *,
        error: Optional[str] = None,
        description: Optional[str] = None,
        response: Optional[BaseResponse] = None,
    ) -> None:
        super().__init__(message)
        self.error = error
        self.description = description
        self.response = response


class _ResponseError(WirecallError):
    """An error that may have a response."""

    response: Optional[BaseResponse]

    def __init__(self, message: str, response: Optional[BaseResponse] = None) -> None:
        super().__init__(message)
        self.response = response


class DecodeError(_ResponseError):
    """The body could not be read, or does not fit the declared type.

    Attributes:
        response: The response, if there is one.
    """


class RedirectError(_ResponseError):
    """A redirect was blocked, or there were too many.

    Attributes:
        response: The response that asked for the redirect.
    """


class PageError(_ResponseError):
    """The next page of a list cannot be asked for.

    The link leads to another server, the same page came twice, or the answer
    contradicts itself. The loop would lose items or never end.

    Attributes:
        response: The response of the page, if there is one.
    """


class ResponseTooLarge(_ResponseError):
    """The body or one of its lines is over the configured limit.

    Attributes:
        response: The response whose body is too large.
    """


class BodyNotReplayable(WirecallError):
    """The body has to be read again, to send or sign it, but cannot be."""


_MESSAGE_KEYS = ("message", "error_description", "detail", "error", "title")

PROBLEM_MEDIA_TYPE = "application/problem+json"

#: The mark of a response whose problem has not been read yet.
UNREAD: Any = object()

_PROBLEM_MEMBERS = {
    "type": str,
    "title": str,
    "status": int,
    "detail": str,
    "instance": str,
}


@dataclass(frozen=True)
class Problem:
    """The details of an error, in the format of RFC 9457.

    A server sends them with the media type ``application/problem+json``.
    `HTTPError.problem` reads them.

    Attributes:
        type: A URI that names the kind of problem, as the server wrote it.
            ``"about:blank"`` means that the status says it all.
        title: A short summary of the kind of problem.
        status: The status that the server meant, which may differ from the
            status of the response if a proxy changed it.
        detail: What went wrong in this case.
        instance: A URI that names this occurrence.
        extensions: The other members of the body, as decoded JSON. For typed
            ones, name a model in ``error_models`` and use `HTTPError.body`.
    """

    type: str = "about:blank"
    title: Optional[str] = None
    status: Optional[int] = None
    detail: Optional[str] = None
    instance: Optional[str] = None
    extensions: Mapping[str, Any] = field(default_factory=dict, hash=False)


def is_problem(response: BaseResponse) -> bool:
    """Tell whether a response says that its body is a problem."""
    media_type = response.headers.get("content-type", "")
    return media_type.split(";")[0].strip().lower() == PROBLEM_MEDIA_TYPE


def read_problem(response: BaseResponse) -> Optional[Problem]:
    """Return the problem of an error response, or ``None``.

    The body has been read. A body that is not a problem, that was cut at the
    limit of error bodies, or that is not a JSON object gives ``None``. The
    result is kept on the response, so the body is parsed once.
    """
    if response._problem is not UNREAD:
        return cast(Optional[Problem], response._problem)
    problem = None
    if is_problem(response) and not response._cut:
        try:
            data = json.loads(response.content)
        except (ValueError, RecursionError, WirecallError):
            data = None
        if isinstance(data, dict):
            known: dict[str, Any] = {}
            for key, kind in _PROBLEM_MEMBERS.items():
                value = data.get(key)
                # RFC 9457 3.1: a member of the wrong type is ignored. A bool is
                # an int in Python, but not in JSON.
                if isinstance(value, kind) and not isinstance(value, bool):
                    known[key] = value
            others = {k: v for k, v in data.items() if k not in _PROBLEM_MEMBERS}
            problem = Problem(**known, extensions=others)
    response._problem = problem
    return problem


class HTTPError(WirecallError):
    """The server answered with an error status, or an unfollowed redirect.

    The text of the exception holds the method, the URL with its secrets
    hidden, and the status. It holds the start of the body only if the client
    sets ``error_body_chars``.

    Args:
        response: The response that caused the error.

    Attributes:
        response: The response, whose body has been read.
    """

    def __init__(self, response: BaseResponse) -> None:
        super().__init__(response)
        self.response = response

    @property
    def status_code(self) -> int:
        """The status of the response."""
        return self.response.status_code

    @property
    def data(self) -> Any:
        """The decoded JSON body, or ``None`` if it is not JSON."""
        try:
            return json.loads(self.response.content)
        except (ValueError, RecursionError, WirecallError):
            return None

    @property
    def body(self) -> Any:
        """The body as the model that ``error_models`` gives for the status.

        It is ``None`` if there is no model for it, or if the body does not fit.
        """
        return self.response._error_body()

    @property
    def problem(self) -> Optional[Problem]:
        """The details of the error, if the server sent them as RFC 9457 says.

        They are read only from a body of the media type
        ``application/problem+json``; otherwise this is ``None``.
        """
        return read_problem(self.response)

    @property
    def message(self) -> Optional[str]:
        """What the server says went wrong, if it says so.

        It comes from a common JSON key such as ``message`` or ``detail``, or
        from a text body.
        """
        data = self.data
        if isinstance(data, dict):
            for key in _MESSAGE_KEYS:
                value = data.get(key)
                if isinstance(value, dict):
                    value = value.get("message")
                if isinstance(value, str) and value:
                    return value
            return None
        if isinstance(data, str):
            return data or None
        media_type = self.response.headers.get("content-type", "")
        if media_type.lower().startswith("text/plain"):
            return self.response.text.strip() or None
        return None

    def __str__(self) -> str:
        response = self.response
        text = f"{response.describe()}: {response.status_code}"
        limit = response._limits.error_body_chars
        if limit > 0:
            body = response.text
            if body:
                text += f": {body[:limit]}{'…' if len(body) > limit else ''}"
        return text


class ClientError(HTTPError):
    """The server rejected the request (4xx)."""


class BadRequest(ClientError):
    """400: the request is malformed."""


class Unauthorized(ClientError):
    """401: the credentials are missing or wrong."""


class Forbidden(ClientError):
    """403: the credentials do not allow this."""


class NotFound(ClientError):
    """404: there is no such object, or the URL is wrong."""


class Conflict(ClientError):
    """409: the request does not fit the current state of the object."""


class UnprocessableEntity(ClientError):
    """422: the data is well-formed but not valid."""


class TooManyRequests(ClientError):
    """429: the client sends too many requests."""


class ServerError(HTTPError):
    """The server failed (5xx)."""


_BY_STATUS: dict[int, type[HTTPError]] = {
    400: BadRequest,
    401: Unauthorized,
    403: Forbidden,
    404: NotFound,
    409: Conflict,
    422: UnprocessableEntity,
    429: TooManyRequests,
}


def default_error(response: BaseResponse) -> HTTPError:
    """Return the built-in exception for the status of a response."""
    status = response.status_code
    kind = _BY_STATUS.get(status)
    if kind is None:
        kind = HTTPError
        if 400 <= status < 500:
            kind = ClientError
        elif status >= 500:
            kind = ServerError
    return kind(response)
