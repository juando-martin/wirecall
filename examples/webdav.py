# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""A small client for WebDAV (RFC 4918), with typed XML.

It shows what XML models can do, and is not a complete WebDAV library. Run it with
the URL of a WebDAV server and a folder::

    python examples/webdav.py http://127.0.0.1:8081 documents/
"""

import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, List, Literal, Optional, Union
from xml.etree.ElementTree import Element

from wirecall import Client, Header, HeaderParam, PartialError, PathParam, verb
from wirecall.xml import Xml, XmlElement, XmlFlag, XmlRest, xml_model

DAV = "DAV:"
LOCK = verb("LOCK")
MKCOL = verb("MKCOL")
MOVE = verb("MOVE")
PROPFIND = verb("PROPFIND", idempotent=True)
PROPPATCH = verb("PROPPATCH", idempotent=True)
UNLOCK = verb("UNLOCK")

FilePath = Annotated[str, PathParam(multi=True)]
Depth = Literal["0", "1", "infinity"]


@dataclass
class ResourceType:
    """The kind of a resource."""

    collection: Annotated[bool, XmlFlag()] = False


@dataclass
class ActiveLock:
    """A lock that somebody has."""

    token: Annotated[Optional[str], XmlElement("href", inside="locktoken")] = None
    timeout: Optional[str] = None


@xml_model("prop", ns=DAV)
@dataclass
class Prop:
    """The properties of a resource."""

    name: Annotated[Optional[str], XmlElement("displayname")] = None
    kind: Annotated[Optional[ResourceType], XmlElement("resourcetype")] = None
    size: Annotated[Optional[int], XmlElement("getcontentlength")] = None
    modified: Annotated[Optional[datetime], XmlElement("getlastmodified")] = None
    etag: Annotated[Optional[str], XmlElement("getetag")] = None
    # Without the element, None; so it is not sent either.
    locks: Annotated[
        Optional[List[ActiveLock]], XmlElement("activelock", inside="lockdiscovery")
    ] = None
    others: Annotated[List[Element], XmlRest()] = field(default_factory=list)


def code_of(status: str) -> int:
    """Return the code in ``HTTP/1.1 200 OK``, or 0 if there is none."""
    found = re.search(r"\b[1-5]\d\d\b", status)
    return int(found[0]) if found else 0


@dataclass
class PropStat:
    """Some properties, and what happened to them."""

    prop: Prop
    status: str

    @property
    def code(self) -> int:
        """The code in the status line."""
        return code_of(self.status)


@dataclass
class Resource:
    """What a server says about one resource."""

    href: str
    status: Optional[str] = None
    groups: Annotated[List[PropStat], XmlElement("propstat")] = field(
        default_factory=list
    )

    @property
    def prop(self) -> Prop:
        """The properties that the resource has."""
        found = (group.prop for group in self.groups if group.code == 200)
        return next(found, Prop())


@xml_model("multistatus", ns=DAV)
@dataclass
class MultiStatus:
    """The answer about several resources."""

    responses: Annotated[List[Resource], XmlElement("response")]


@dataclass
class Wanted:
    """The names of the properties to return."""

    size: Annotated[bool, XmlFlag("getcontentlength")] = False
    modified: Annotated[bool, XmlFlag("getlastmodified")] = False
    kind: Annotated[bool, XmlFlag("resourcetype")] = False
    others: Annotated[List[Element], XmlRest()] = field(default_factory=list)


@xml_model("propfind", ns=DAV)
@dataclass
class PropFind:
    """Which properties to return: all, or some of them."""

    allprop: Annotated[bool, XmlFlag()] = False
    prop: Optional[Wanted] = None


@xml_model("set", ns=DAV)
@dataclass
class Set:
    """Gives values to properties."""

    prop: Prop


@xml_model("remove", ns=DAV)
@dataclass
class Remove:
    """Takes properties away."""

    prop: Prop


@xml_model("propertyupdate", ns=DAV)
@dataclass
class PropertyUpdate:
    """Changes to properties, which the server makes in this order."""

    steps: List[Union[Set, Remove]]


@dataclass
class LockScope:
    """Whether others can have a lock at the same time."""

    exclusive: Annotated[bool, XmlFlag()] = True


@dataclass
class LockType:
    """What a lock is for."""

    write: Annotated[bool, XmlFlag()] = True


@xml_model("lockinfo", ns=DAV)
@dataclass
class LockInfo:
    """The lock to ask for."""

    scope: Annotated[LockScope, XmlElement("lockscope")] = field(
        default_factory=LockScope
    )
    kind: Annotated[LockType, XmlElement("locktype")] = field(default_factory=LockType)
    owner: Optional[str] = None


class WebDav(Client):
    """A folder on a WebDAV server."""

    @PROPFIND("/{path}")
    def find(
        self,
        path: FilePath,
        query: Optional[Xml[PropFind]] = None,
        depth: Header[Depth] = "1",
    ) -> Xml[MultiStatus]:
        """Return the properties of a resource, and of those in it."""
        ...

    @PROPPATCH("/{path}")
    def _change(self, path: FilePath, update: Xml[PropertyUpdate]) -> Xml[MultiStatus]:
        """Change properties. The status is 207 also if that fails."""
        ...

    def change(self, path: str, update: PropertyUpdate) -> MultiStatus:
        """Change properties: all of them, or none if one fails.

        Raises:
            PartialError: The server refused. The failures are groups of properties
                with the status of each, or resources with a status of their own.
        """
        answer = self._change(path, update)
        failed: List[Union[Resource, PropStat]] = []
        for found in answer.responses:
            if found.status is not None and code_of(found.status) // 100 != 2:
                failed.append(found)
            failed += [group for group in found.groups if group.code // 100 != 2]
        if failed:
            raise PartialError(answer, failed)
        return answer

    @MKCOL("/{path}")
    def make_folder(self, path: FilePath) -> None:
        """Make a folder."""
        ...

    @MOVE("/{path}")
    def move(self, path: FilePath, destination: Header[str]) -> None:
        """Move a resource to another URL."""
        ...

    @LOCK("/{path}")
    def lock(self, path: FilePath, info: Xml[LockInfo]) -> Xml[Prop]:
        """Lock a resource, and return its locks."""
        ...

    @UNLOCK("/{path}")
    def unlock(
        self, path: FilePath, token: Annotated[str, HeaderParam("Lock-Token")]
    ) -> None:
        """Give a lock back. The token has angle brackets around it."""
        ...


def main() -> None:
    """List a folder."""
    with WebDav(sys.argv[1], timeout=10) as api:
        wanted = PropFind(prop=Wanted(size=True, modified=True, kind=True))
        for resource in api.find(sys.argv[2], wanted).responses:
            prop = resource.prop
            folder = prop.kind is not None and prop.kind.collection
            print(resource.href, "folder" if folder else prop.size, prop.modified)


if __name__ == "__main__":
    main()
