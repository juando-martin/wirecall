# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Example responses of endpoints, which a mock transport can give."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Union

from ._headers import HeaderSource

Piece = Union[bytes, Exception]

#: Examples by status, as the ``examples`` option of an endpoint takes them.
Examples = Mapping[int, Any]

#: Examples by endpoint key, such as ``"GET /pet/{pet_id}"``, then by status.
ExampleTable = Mapping[str, Examples]


@dataclass
class MockResponse:
    """A canned response.

    Attributes:
        status: The HTTP status.
        json: Data to send as JSON.
        content: The raw body. A list of pieces arrives one by one, and an
            exception among them is raised at that point.
        headers: The header fields.
    """

    status: int = 200
    json: Any = None
    content: Union[bytes, str, Sequence[Piece]] = b""
    headers: HeaderSource = field(default_factory=dict)


def example_response(status: int, value: Any) -> MockResponse:
    """Return the response that an example stands for."""
    if isinstance(value, MockResponse):
        return value
    # JSON data; None too, which is null, while MockResponse(json=None) has no body.
    content = json.dumps(value).encode()
    return MockResponse(status, content=content, headers={"Content-Type": JSON})


JSON = "application/json"


def check_examples_option(examples: Any) -> None:
    """Check the ``examples`` option of an endpoint.

    Raises:
        TypeError: It is not a mapping of statuses to JSON data or `MockResponse`.
    """
    if not isinstance(examples, Mapping):
        raise TypeError("examples must map statuses to bodies, such as {200: {...}}")
    for status, value in examples.items():
        if isinstance(status, bool) or not isinstance(status, int):
            raise TypeError(f"examples: the key {status!r} is not a status")
        if not 100 <= status <= 599:
            raise TypeError(f"examples: {status} is not a status from 100 to 599")
        if isinstance(value, MockResponse):
            if value.status != status:
                raise TypeError(
                    f"examples: the MockResponse under {status} has the status "
                    f"{value.status}"
                )
        elif not is_json_data(value):
            raise TypeError(
                f"examples: the example of {status} is neither JSON data nor a "
                f"MockResponse"
            )


def is_json_data(value: Any, depth: int = 0) -> bool:
    """Tell whether a value is made of what JSON has: objects, arrays and scalars."""
    if depth > 200:
        return False
    if value is None or isinstance(value, (str, bool, int, float)):
        return True
    if isinstance(value, list):
        return all(is_json_data(item, depth + 1) for item in value)
    if isinstance(value, dict):
        return all(
            isinstance(key, str) and is_json_data(item, depth + 1)
            for key, item in value.items()
        )
    return False
