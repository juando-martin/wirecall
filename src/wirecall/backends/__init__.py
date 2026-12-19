# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The HTTP backend. Only this package imports httpx2."""

from ._httpx import (
    AsyncHttpxTransport,
    HttpxTransport,
    encode_form,
    multipart_stream,
    normalize_url,
)

__all__ = [
    "AsyncHttpxTransport",
    "HttpxTransport",
    "encode_form",
    "multipart_stream",
    "normalize_url",
]
