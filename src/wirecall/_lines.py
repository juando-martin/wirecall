# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""Splitting a body into lines while it arrives."""

from __future__ import annotations

import codecs
from collections.abc import Iterable, Iterator
from typing import Optional


def _to_utf8(pieces: Iterable[bytes], charset: str) -> Iterator[bytes]:
    """Convert pieces of a wide charset, whose line feeds are not one byte."""
    decoder = codecs.getincrementaldecoder(charset)(errors="replace")
    for piece in pieces:
        yield decoder.decode(piece).encode("utf-8")
    yield decoder.decode(b"", final=True).encode("utf-8")


def iter_lines(
    pieces: Iterable[bytes], charset: str, limit: Optional[int]
) -> Iterator[str]:
    r"""Yield lines without their ``\n`` or ``\r\n``.

    Nothing else ends a line, because characters such as U+2028 may appear
    inside JSON strings. A last line without an ending is yielded too.

    Args:
        pieces: The body in pieces of any size.
        charset: The name of its charset.
        limit: The longest line in bytes, or ``None``.

    Raises:
        OverflowError: A line is longer than the limit.
    """
    if charset.startswith(("utf-16", "utf-32")):
        pieces, charset = _to_utf8(pieces, charset), "utf-8"
    pending: list[bytes] = []
    size = 0

    def check(length: int) -> None:
        if limit is not None and length > limit:
            raise OverflowError(f"a line is over {limit} bytes")

    def finish(line: bytes) -> str:
        return line.decode(charset, errors="replace")

    for piece in pieces:
        first, *others = piece.split(b"\n")
        pending.append(first)
        size += len(first)
        check(size)
        if others:
            yield finish(b"".join(pending).removesuffix(b"\r"))
            for line in others[:-1]:
                check(len(line))
                yield finish(line.removesuffix(b"\r"))
            pending = [others[-1]]
            size = len(others[-1])
            check(size)
    if size:
        yield finish(b"".join(pending))
