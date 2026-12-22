# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""The documentation tools and the generated reference."""

import html
import importlib.util
import io
import re
import socket
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

import wirecall

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import docs  # noqa: E402


def test_build_is_fresh_and_strict(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with patch("docs.subprocess.run") as run:
        docs.build(Path("html"))
    command = run.call_args.args[0]
    assert {"-E", "-a", "-n", "-W", "--keep-going"} <= set(command)
    assert command[-2:] == [str(ROOT / "docs"), str(tmp_path / "html")]
    assert run.call_args.kwargs == {"cwd": ROOT, "check": True}


def test_preview_is_local_only(capsys):
    server = Mock(server_port=8123)
    server.serve_forever.side_effect = KeyboardInterrupt
    manager = Mock(
        __enter__=Mock(return_value=server), __exit__=Mock(return_value=False)
    )
    with (
        patch("docs.build"),
        patch("docs.ThreadingHTTPServer", return_value=manager) as factory,
    ):
        assert docs.main(["serve", "--port", "8123"]) == 0
    assert factory.call_args.args[0] == ("127.0.0.1", 8123)


def test_failed_build_is_not_served(capsys):
    error = subprocess.CalledProcessError(1, ["sphinx"])
    with (
        patch("docs.build", side_effect=error),
        patch("docs.ThreadingHTTPServer") as serve,
    ):
        assert docs.main(["serve"]) == 1
    serve.assert_not_called()
    assert "ERROR:" in capsys.readouterr().err


@pytest.fixture(scope="module")
def pages(tmp_path_factory):
    """Build the pages with every connection refused."""
    if importlib.util.find_spec("sphinx") is None:
        pytest.skip("the docs extra is not installed")
    from sphinx.application import Sphinx

    root = tmp_path_factory.mktemp("docs")
    warnings = io.StringIO()
    refuse = AssertionError("the build opened a connection")
    with patch.object(socket.socket, "connect", side_effect=refuse):
        app = Sphinx(
            srcdir=str(ROOT / "docs"),
            confdir=str(ROOT / "docs"),
            outdir=str(root / "html"),
            doctreedir=str(root / "doctrees"),
            buildername="html",
            status=io.StringIO(),
            warning=warnings,
            freshenv=True,
            warningiserror=True,
        )
        app.build(force_all=True)
    assert warnings.getvalue() == ""
    assert app.statuscode == 0
    return lambda name: (root / "html" / name).read_text()


def entry(page, name):
    """Return the HTML of the signatures of one object, and their text."""
    found = re.search(
        rf'<dt class="sig[^"]*" id="{re.escape(name)}">.*?</dt>\s*<dd>', page, re.S
    )
    assert found, name
    return found[0], re.sub(
        r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", found[0]))
    )


def test_types_link_to_their_definitions(pages):
    api = pages("api.html")
    code, text = entry(api, "wirecall.Transport.send")
    assert "request: Request" in text and "→ Response" in text
    assert 'href="#wirecall.Request"' in code and 'href="#wirecall.Response"' in code
    code, _ = entry(api, "wirecall.Response.iter_bytes")
    assert "https://docs.python.org/3/library/" in code


def test_overloads_are_listed(pages):
    code, text = entry(pages("api.html"), "wirecall.EndpointDecorator.__call__")
    assert text.count("__call__") >= 2 and "Generator" in text
    assert "collections.abc.html#collections.abc.Generator" in code


def test_every_public_name_is_documented(pages):
    ids = "".join(
        pages(name) for name in ("api.html", "extending.html", "testing.html")
    )
    missing = [
        name
        for name in wirecall.__all__
        if f'id="wirecall.{name}"' not in ids and not name.startswith("__")
    ]
    assert missing == []


def test_internal_modules_are_found(pages):
    page = pages("internals.html")
    for name in ("wirecall._send", "wirecall._stubs", "wirecall.backends._httpx"):
        assert name in page


def test_markers_are_shown_as_written(tmp_path):
    """Sphinx sees ``Annotated[str, FormParam()]``; readers see ``Form[str]``."""
    pytest.importorskip("sphinx")
    (tmp_path / "shop.py").write_text(
        '''"""A shop."""
from typing import Annotated, Generator, List, Optional
from wirecall import GET, INJECTED, POST, Client, Form, PathParam, Query, Request, Response
class Shop(Client):
    """A shop."""
    @POST("/{name}")
    def rename(self, name: Annotated[str, PathParam(multi=True)], new: Form[str], tags: Query[Optional[List[str]]] = None) -> None:
        """Rename."""
    @GET("/x")
    def poll(self, *, request: Request = INJECTED) -> Generator[Request, Response, int]:
        """Poll."""
        return (yield request).parse(int)
'''  # noqa: E501
    )
    conf = (
        (ROOT / "docs" / "conf.py")
        .read_text()
        .replace("Path(__file__).resolve().parents[1]", f"Path({str(ROOT)!r})")
    )
    conf = conf.replace(
        '"_inventories/python.inv"', repr(str(ROOT / "docs/_inventories/python.inv"))
    )
    conf = conf.replace('["_static"]', "[]").replace(
        "nitpicky = True", "nitpicky = False"
    )
    (tmp_path / "conf.py").write_text(
        conf + f"\nsys.path.insert(0, {str(tmp_path)!r})\n"
    )
    (tmp_path / "index.rst").write_text(
        "Shop\n====\n\n.. autoclass:: shop.Shop\n   :members:\n\n"
        ".. autodata:: wirecall.Form\n   :no-value:\n"
    )
    command = [
        sys.executable,
        "-m",
        "sphinx",
        "-q",
        "-b",
        "html",
        str(tmp_path),
        str(tmp_path / "out"),
    ]
    subprocess.run(command, check=True, capture_output=True, text=True)
    page = (tmp_path / "out" / "index.html").read_text()
    code, text = entry(page, "shop.Shop.rename")
    assert (
        "name: str" in text
        and "new: Form[str]" in text
        and "tags: Query[" in text
        and "Param" not in text
    )
    assert 'href="#wirecall.Form"' in code and "stdtypes.html#str" in code
    assert entry(page, "shop.Shop.poll")[1].startswith(" poll() → int[")
