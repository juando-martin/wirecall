# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Three cases written as generators and as plain methods;
see design/implemented/generators.md.
"""

from dataclasses import dataclass
from typing import Dict, Generator

import pytest

from wirecall import (
    GET,
    INJECTED,
    Client,
    DeadlineExceeded,
    Header,
    HTTPError,
    Request,
    Response,
    TransportError,
)
from wirecall.testing import MockResponse


@dataclass
class Order:
    id: int


class WithGenerators(Client):
    @GET("/orders/export", deadline=60)
    def export(
        self, *, request: Request = INJECTED
    ) -> Generator[Request, Response, Order]:
        response = yield request
        while response.status_code == 202:
            response.wait(default=1)
            response = yield request
        return response.parse(Order)

    @GET("/inventory")
    def inventory(
        self, *, request: Request = INJECTED
    ) -> Generator[Request, Response, Dict[str, int]]:
        try:
            return (yield request).parse(Dict[str, int])
        except (TransportError, HTTPError):
            request.url = request.url.replace("/inventory", "/inventory/cached")
            return (yield request).parse(Dict[str, int])

    @GET("/order/1")
    def traced(
        self, *, request: Request = INJECTED
    ) -> Generator[Request, Response, Order]:
        request.headers["X-Trace-Id"] = "t1"
        return (yield request).parse(Order)


class WithPlainMethods(Client):
    @GET("/orders/export", raise_for_status=False)
    def _export(self) -> Response: ...

    def export(self) -> Order:
        # Each call has its own deadline, so nothing limits the whole loop.
        response = self._export()
        while response.status_code == 202:
            response.wait(default=1)
            response = self._export()
        return response.parse(Order)

    @GET("/inventory")
    def _live(self) -> Dict[str, int]: ...

    @GET("/inventory/cached")
    def _cached(self) -> Dict[str, int]: ...

    def inventory(self) -> Dict[str, int]:
        try:
            return self._live()
        except (TransportError, HTTPError):
            return self._cached()

    @GET("/order/1")
    def _traced(self, x_trace_id: Header[str]) -> Order: ...

    def traced(self) -> Order:
        return self._traced("t1")


both = pytest.mark.parametrize("cls", [WithGenerators, WithPlainMethods])


@both
def test_polling(cls, mock, clock):
    mock.on(
        "GET",
        "/orders/export",
        [MockResponse(202), MockResponse(202), MockResponse(json={"id": 1})],
    )
    assert cls("http://api", transport=mock).export() == Order(1)


@both
def test_fallback(cls, mock):
    mock.on("GET", "/inventory", status=503).on(
        "GET", "/inventory/cached", json={"sold": 1}
    )
    assert cls("http://api", transport=mock).inventory() == {"sold": 1}


@both
def test_edited_request(cls, mock):
    mock.on("GET", "/order/1", json={"id": 1})
    assert cls("http://api", transport=mock).traced() == Order(1)
    assert mock.requests[0].headers["X-Trace-Id"] == "t1"


def test_only_the_generator_has_one_deadline(mock, clock):
    mock.on("GET", "/orders/export", status=202)
    with pytest.raises(DeadlineExceeded):
        WithGenerators("http://api", transport=mock).export()
