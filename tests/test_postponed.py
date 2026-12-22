# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Postponed annotations, and models defined after the service that uses them."""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Generator, Optional

from wirecall import GET, INJECTED, Client, Request, Response, Service, service


class Things(Service, path="/things"):
    @GET("/{id}")
    def get(self, id: int) -> Later: ...

    @GET("/g")
    def generated(
        self, *, request: Request = INJECTED
    ) -> Generator[Request, Response, Optional[Later]]:
        return (yield request).parse(Later)


class Early(Client):
    things = service(Things)


@dataclass
class Later:
    id: int


def test_models_defined_later(mock):
    mock.on("GET", "/things/1", json={"id": 1}).on("GET", "/things/g", json={"id": 2})
    api = Early("http://api", transport=mock)
    assert api.things.get(1) == Later(1)
    assert api.things.generated() == Later(2)
    signature = inspect.signature(Things.generated)
    assert list(signature.parameters) == ["self"]
    assert signature.return_annotation == Optional[Later]
