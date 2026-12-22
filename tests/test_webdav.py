# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""The WebDAV example, against documents taken from RFC 4918."""

import importlib.util
import sys
from pathlib import Path
from typing import Any
from xml.etree.ElementTree import Element, canonicalize

import pytest

from wirecall import Client, PartialError
from wirecall.testing import MockTransport

PATH = Path(__file__).parent.parent / "examples" / "webdav.py"


@pytest.fixture(scope="module")
def dav() -> Any:
    """Import the example."""
    spec = importlib.util.spec_from_file_location("webdav_example", PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    yield module
    del sys.modules[spec.name]


def same(left: bytes, right: str) -> bool:
    """Compare two documents, whatever their prefixes and their white space."""
    options: Any = {"strip_text": True, "rewrite_prefixes": True}
    return canonicalize(left.decode(), **options) == canonicalize(right, **options)


def client(
    dav: Any, method: str, body: str, status: int = 207
) -> tuple[Client, MockTransport]:
    """Return a client whose server gives one answer."""
    mock = MockTransport()
    headers = {"Content-Type": 'application/xml; charset="utf-8"'}
    mock.on(method, "/container/", status=status, content=body, headers=headers)
    return dav.WebDav("http://www.example.com", transport=mock), mock


ALLPROP = """<?xml version="1.0" encoding="utf-8" ?>
<D:multistatus xmlns:D="DAV:">
  <D:response>
    <D:href>/container/</D:href>
    <D:propstat>
      <D:prop xmlns:R="http://ns.example.com/boxschema/">
        <R:bigbox><R:BoxType>Box type A</R:BoxType></R:bigbox>
        <D:creationdate>1997-12-01T17:42:21-08:00</D:creationdate>
        <D:displayname>Example collection</D:displayname>
        <D:resourcetype><D:collection/></D:resourcetype>
        <D:supportedlock>
          <D:lockentry>
            <D:lockscope><D:exclusive/></D:lockscope>
            <D:locktype><D:write/></D:locktype>
          </D:lockentry>
        </D:supportedlock>
      </D:prop>
      <D:status>HTTP/1.1 200 OK</D:status>
    </D:propstat>
  </D:response>
  <D:response>
    <D:href>/container/front.html</D:href>
    <D:propstat>
      <D:prop>
        <D:displayname>Example HTML resource</D:displayname>
        <D:getcontentlength>4525</D:getcontentlength>
        <D:getcontenttype>text/html</D:getcontenttype>
        <D:getetag>"zzyzx"</D:getetag>
        <D:getlastmodified>Mon, 12 Jan 1998 09:25:56 GMT</D:getlastmodified>
        <D:resourcetype/>
      </D:prop>
      <D:status>HTTP/1.1 200 OK</D:status>
    </D:propstat>
    <D:propstat>
      <D:prop><D:lockdiscovery/><D:quota-used-bytes/></D:prop>
      <D:status>HTTP/1.1 404 Not Found</D:status>
    </D:propstat>
  </D:response>
</D:multistatus>"""


def test_propfind(dav):
    api, mock = client(dav, "PROPFIND", ALLPROP)
    folder, page = api.find("container/", dav.PropFind(allprop=True)).responses
    assert mock.requests[0].headers["Depth"] == "1"
    assert same(
        mock.requests[0].content, '<D:propfind xmlns:D="DAV:"><D:allprop/></D:propfind>'
    )
    assert folder.prop.name == "Example collection"
    assert folder.prop.kind.collection
    assert [e.tag for e in folder.prop.others] == [
        "{http://ns.example.com/boxschema/}bigbox",
        "{DAV:}creationdate",
        "{DAV:}supportedlock",
    ]
    assert folder.prop.others[0][0].text == "Box type A"
    assert (page.prop.size, page.prop.etag) == (4525, '"zzyzx"')
    assert page.prop.modified.isoformat() == "1998-01-12T09:25:56+00:00"
    assert not page.prop.kind.collection
    missing = page.groups[1]
    assert missing.code == 404
    assert [e.tag for e in missing.prop.others] == ["{DAV:}quota-used-bytes"]


def test_propfind_with_names(dav):
    api, mock = client(dav, "PROPFIND", '<multistatus xmlns="DAV:"/>')
    others = [Element("{http://ns.example.com/boxschema/}bigbox")]
    wanted = dav.PropFind(prop=dav.Wanted(size=True, others=others))
    assert api.find("container/", wanted, depth="0").responses == []
    assert same(
        mock.requests[0].content,
        '<propfind xmlns="DAV:" xmlns:R="http://ns.example.com/boxschema/">'
        "<prop><getcontentlength/><R:bigbox/></prop></propfind>",
    )


def test_proppatch(dav):
    answer = """<?xml version="1.0" encoding="utf-8" ?>
    <D:multistatus xmlns:D="DAV:" xmlns:Z="http://ns.example.com/standards/z39.50/">
      <D:response>
        <D:href>http://www.example.com/container/</D:href>
        <D:propstat>
          <D:prop><Z:Authors/></D:prop>
          <D:status>HTTP/1.1 424 Failed Dependency</D:status>
        </D:propstat>
        <D:propstat>
          <D:prop><Z:Copyright-Owner/></D:prop>
          <D:status>HTTP/1.1 409 Conflict</D:status>
        </D:propstat>
        <D:responsedescription> Copyright Owner cannot be deleted.</D:responsedescription>
      </D:response>
    </D:multistatus>"""  # noqa: E501
    api, mock = client(dav, "PROPPATCH", answer)
    ns = "{http://ns.example.com/standards/z39.50/}"
    author = Element(f"{ns}Authors")
    author.text = "Jim Whitehead"
    changes = dav.PropertyUpdate(
        [
            dav.Set(dav.Prop(others=[author])),
            dav.Remove(dav.Prop(others=[Element(f"{ns}Copyright-Owner")])),
            dav.Set(dav.Prop(name="x")),
        ]
    )
    with pytest.raises(PartialError, match="^2 parts failed$") as caught:
        api.change("container/", changes)
    assert [group.code for group in caught.value.failures] == [424, 409]
    assert len(caught.value.result.responses) == 1
    assert same(
        mock.requests[0].content,
        '<D:propertyupdate xmlns:D="DAV:" xmlns:Z="http://ns.example.com/standards/z39.50/">'
        "<D:set><D:prop><Z:Authors>Jim Whitehead</Z:Authors></D:prop></D:set>"
        "<D:remove><D:prop><Z:Copyright-Owner/></D:prop></D:remove>"
        "<D:set><D:prop><D:displayname>x</D:displayname></D:prop></D:set>"
        "</D:propertyupdate>",
    )


@pytest.mark.parametrize(
    "inner",
    [
        "<status>HTTP/1.1 403 Forbidden</status>",
        "<propstat><prop/><status/></propstat>",
        "<propstat><prop/><status>403 Forbidden</status></propstat>",
    ],
)
def test_other_forms_of_failure(dav, inner):
    body = (
        '<multistatus xmlns="DAV:"><response><href>/a</href>'
        f"{inner}</response></multistatus>"
    )
    api, _ = client(dav, "PROPPATCH", body)
    with pytest.raises(PartialError, match="1 part failed"):
        api.change("container/", dav.PropertyUpdate([]))


def test_lock(dav):
    answer = """<?xml version="1.0" encoding="utf-8" ?>
    <D:prop xmlns:D="DAV:"><D:lockdiscovery><D:activelock>
      <D:locktype><D:write/></D:locktype><D:lockscope><D:exclusive/></D:lockscope>
      <D:depth>infinity</D:depth>
      <D:owner><D:href>http://example.org/~ejw/contact.html</D:href></D:owner>
      <D:timeout>Second-604800</D:timeout>
      <D:locktoken><D:href>urn:uuid:e71d4fae-5dec-22d6-fea5-00a0c91e6be4</D:href></D:locktoken>
    </D:activelock></D:lockdiscovery></D:prop>"""
    api, mock = client(dav, "LOCK", answer, 200)
    (lock,) = api.lock("container/", dav.LockInfo(owner="me")).locks
    assert lock.token == "urn:uuid:e71d4fae-5dec-22d6-fea5-00a0c91e6be4"
    assert lock.timeout == "Second-604800"
    assert same(
        mock.requests[0].content,
        '<lockinfo xmlns="DAV:"><lockscope><exclusive/></lockscope>'
        "<locktype><write/></locktype><owner>me</owner></lockinfo>",
    )
    mock.on("UNLOCK", "/container/", status=204)
    api.unlock("container/", f"<{lock.token}>")
    assert mock.requests[1].headers["Lock-Token"] == f"<{lock.token}>"


def test_the_program(dav, monkeypatch, capsys):
    mock = MockTransport().on("PROPFIND", "/container/", status=207, content=ALLPROP)
    monkeypatch.setattr("wirecall._client.HttpxTransport", lambda: mock)
    monkeypatch.setattr(
        sys, "argv", ["webdav.py", "http://www.example.com", "container/"]
    )
    dav.main()
    assert capsys.readouterr().out.splitlines() == [
        "/container/ folder None",
        "/container/front.html 4525 1998-01-12 09:25:56+00:00",
    ]
