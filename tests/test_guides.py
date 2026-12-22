# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Run the Python examples of the guides and the README."""

import re
import textwrap
from pathlib import Path

import pytest

import wirecall._client
from wirecall.testing import MockTransport

ROOT = Path(__file__).parent.parent
BLOCK = re.compile(
    r"^(?P<kind>\.\. setup|\.\. code-block:: python\n)\n(?P<code>(?:   .*\n|\n)+)", re.M
)
GUIDES = sorted(
    path
    for path in (ROOT / "docs").glob("*.rst")
    if "code-block:: python" in path.read_text()
)


def blocks(path):
    """Return the code of a page, with blank lines so that tracebacks fit."""
    text = path.read_text()
    if path.suffix == ".md":
        found = [
            (m.start(1), m[1])
            for m in re.finditer(r"^```python\n(.*?)^```", text, re.M | re.S)
        ]
    else:
        found = [
            (m.start("code"), textwrap.dedent(m["code"])) for m in BLOCK.finditer(text)
        ]
    return [(text[:start].count("\n"), code) for start, code in found]


@pytest.mark.parametrize("path", GUIDES, ids=lambda path: path.stem)
def test_guide(path, mock, monkeypatch, capsys):
    if path.stem == "index":
        pytest.skip("shows only a fragment")
    monkeypatch.setattr(wirecall._client, "HttpxTransport", lambda: mock)
    found = blocks(path)
    assert len(found) >= 2
    space = {"mock": mock, "__name__": "guide"}
    for line, code in found:
        exec(compile("\n" * line + code, str(path), "exec", dont_inherit=True), space)


def test_readme(monkeypatch, capsys):
    mock = MockTransport()
    mock.on("GET", "/v2/pet/1", json={"id": 1, "name": "Rex"})
    monkeypatch.setattr(wirecall._client, "HttpxTransport", lambda: mock)
    mock.on("GET", "/v2/pet/findByStatus", status=404, json={"message": "none"})
    mock.on("GET", "/v2/events", content=b'{"id": 2, "name": "Max"}\n')
    space = {"__name__": "readme"}
    for line, code in blocks(ROOT / "README.md"):
        exec(compile("\n" * line + code, "README.md", "exec", dont_inherit=True), space)
    assert (
        capsys.readouterr().out == "Pet(id=1, name='Rex', status=None)\n404 none\nMax\n"
    )


def test_readme_links():
    """Links are absolute, because the README is also the page on PyPI."""
    links = re.findall(r"\]\(([^)#]+)\)", (ROOT / "README.md").read_text())
    here = "https://github.com/juando-martin/wirecall/blob/main/"
    files = [link.removeprefix(here) for link in links if link.startswith(here)]
    assert len(files) >= 5
    assert all(link.startswith("https://") for link in links)
    assert [name for name in files if not (ROOT / name).exists()] == []
