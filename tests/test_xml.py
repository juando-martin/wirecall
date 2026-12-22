# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""XML bodies, results and errors."""

import asyncio
import enum
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import (
    Annotated,
    Any,
    Dict,
    FrozenSet,
    Generic,
    List,
    Literal,
    Optional,
    Tuple,
    TypedDict,
    TypeVar,
    Union,
)
from xml.etree.ElementTree import Comment, Element, QName, fromstring

import pytest

from wirecall import (
    GET,
    POST,
    PUT,
    UNSET,
    AsyncClient,
    Body,
    Client,
    Converter,
    DecodeError,
    HTTPError,
    ReadWith,
    Request,
    Stream,
    Unset,
    WithResponse,
    build_request,
    camel_case,
)
from wirecall.testing import (
    AsyncMockTransport,
    MockResponse,
    MockTransport,
    assert_same_api,
    check_examples,
)
from wirecall.xml import (
    Xml,
    XmlAttribute,
    XmlBody,
    XmlElement,
    XmlFlag,
    XmlRest,
    XmlText,
    dump_xml,
    load_xml,
    xml_model,
)

T = TypeVar("T")
HEAD = b'<?xml version="1.0" encoding="UTF-8"?>\n'
S3 = "http://s3.amazonaws.com/doc/2006-03-01/"


def written(value: Any, converter: Any = None) -> str:
    """Return a document without its declaration."""
    data = dump_xml(value, converter)
    assert data.startswith(HEAD)
    return data[len(HEAD) :].decode()


@dataclass
class Bucket:
    name: Annotated[str, XmlElement("Name")]
    created: Annotated[datetime, XmlElement("CreationDate")]


@xml_model("ListAllMyBucketsResult", ns=S3)
@dataclass
class Buckets:
    owner: Annotated[Optional[str], XmlElement("Owner")]
    buckets: Annotated[List[Bucket], XmlElement("Bucket", inside="Buckets")]


BUCKETS = f"""<?xml version="1.0"?>
<x:ListAllMyBucketsResult xmlns:x="{S3}">
  <x:Buckets>
    <x:Bucket><x:Name>one</x:Name><x:CreationDate>2026-01-02T03:04:05.000Z</x:CreationDate></x:Bucket>
    <x:Bucket><x:Name> two </x:Name><x:CreationDate>Fri, 02 Jan 2026 03:04:05 GMT</x:CreationDate></x:Bucket>
  </x:Buckets>
  <x:New>ignored</x:New>
</x:ListAllMyBucketsResult>"""  # noqa: E501
WHEN = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def test_a_wrapped_list_is_read_and_sent():
    found = load_xml(BUCKETS, Buckets)
    assert found == Buckets(None, [Bucket("one", WHEN), Bucket(" two ", WHEN)])
    assert written(Buckets("me", [Bucket("a", WHEN)])) == (
        f'<ListAllMyBucketsResult xmlns="{S3}">'
        "<Owner>me</Owner><Buckets><Bucket><Name>a</Name>"
        "<CreationDate>2026-01-02T03:04:05+00:00</CreationDate></Bucket></Buckets>"
        "</ListAllMyBucketsResult>"
    )
    assert load_xml(dump_xml(found), Buckets) == found


def test_empty_and_absent_lists():
    root = f'<ListAllMyBucketsResult xmlns="{S3}">%s</ListAllMyBucketsResult>'
    assert load_xml(root % "", Buckets) == Buckets(None, [])
    assert load_xml(root % "<Buckets/>", Buckets) == Buckets(None, [])
    assert written(Buckets(None, [])) == root % "<Buckets/>"


class Color(enum.Enum):
    RED = "red"
    TWO = 2


@xml_model("scalars")
@dataclass
class Scalars:
    s: str = "x"
    i: int = 0
    f: float = 0.0
    b: bool = False
    d: Decimal = Decimal(0)
    u: uuid.UUID = uuid.UUID(int=0)
    day: date = date(2000, 1, 1)
    raw: bytes = b""
    color: Color = Color.RED
    lit: Literal["a", 5] = "a"
    colors: Tuple[Color, ...] = ()
    numbers: FrozenSet[int] = frozenset()


def test_scalars_survive():
    value = Scalars(
        " a<&>\"'\r\n\tñ😀 ",
        -5,
        1.5,
        True,
        Decimal("1.10"),
        uuid.UUID(int=7),
        date(2026, 2, 3),
        b"\0\xff",
        Color.TWO,
        5,
        (Color.RED, Color.TWO),
        frozenset({1, 2}),
    )
    assert load_xml(dump_xml(value), Scalars) == value


@pytest.mark.parametrize(
    "inner, name, value",
    [
        ("<b> 1 </b>", "b", True),
        ("<b>0</b>", "b", False),
        ("<b>false</b>", "b", False),
        ("<i>\n 12 </i>", "i", 12),
        ("<raw>AP\n8=</raw>", "raw", b"\0\xff"),
        ("<s/>", "s", ""),
        ("<s><![CDATA[<a>]]></s>", "s", "<a>"),
        ("<s>1<!-- c -->2</s>", "s", "12"),
    ],
)
def test_forms_of_values(inner, name, value):
    assert getattr(load_xml(f"<scalars>{inner}</scalars>", Scalars), name) == value


@pytest.mark.parametrize(
    "inner, message",
    [
        ("<i>x</i>", r"\.i: expected int, got 'x'"),
        ("<i/>", r"\.i: expected int"),
        ("<b>yes</b>", r"\.b: expected bool"),
        ("<i>1</i><i>2</i>", r"\.i: there are 2 elements for one value"),
        ("<s><x/></s>", r"\.s: expected str, got an element with others inside"),
        ("<color>blue</color>", r"\.color: "),
        ("<lit>6</lit>", r"\.lit: expected one of 'a', 5, got '6'"),
        ("<colors>red</colors><colors>no</colors>", r"\.colors\[1\]: "),
    ],
)
def test_values_that_do_not_fit(inner, message):
    with pytest.raises(ValueError, match=message):
        load_xml(f"<scalars>{inner}</scalars>", Scalars)


@xml_model("o")
@dataclass
class Optionals:
    a: Optional[int]
    b: Optional[str]
    c: Union[int, Unset] = UNSET
    d: Optional[int] = 5


def test_absent_empty_and_nil():
    xsi = 'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
    assert load_xml("<o/>", Optionals) == Optionals(None, None, UNSET, 5)
    assert load_xml("<o><a/><b/><d/></o>", Optionals) == Optionals(
        None, "", UNSET, None
    )
    nil = f'<o {xsi}><b xsi:nil="true"/></o>'
    assert load_xml(nil, Optionals).b is None
    with pytest.raises(ValueError, match="it is nil"):
        load_xml(f'<o {xsi}><c xsi:nil="1"/></o>', Optionals)
    # None is left out, unless that would be read as another default.
    assert written(Optionals(None, "", 0, UNSET)) == "<o><b/><c>0</c></o>"  # type: ignore[arg-type]
    text = written(Optionals(None, "", 0, None))
    assert text == f'<o {xsi}><b/><c>0</c><d xsi:nil="true"/></o>'
    assert load_xml(text, Optionals).d is None
    strict = Converter(unknown="error")
    assert load_xml(f'<o {xsi} xsi:type="z"/>', Optionals, strict).a is None


@xml_model("Grant", ns="urn:a")
@dataclass
class Grant:
    kind: Annotated[str, XmlAttribute("type", ns="urn:b")]
    lang: Annotated[
        Optional[str], XmlAttribute(ns="http://www.w3.org/XML/1998/namespace")
    ]
    size: Annotated[int, XmlAttribute()]
    text: Annotated[str, XmlText()]


def test_attributes_and_text():
    data = (
        '<Grant xmlns="urn:a" xmlns:b="urn:b" b:type="x&quot;&#10;" '
        'size=" 5 ">hi <!-- --> </Grant>'
    )
    value = Grant('x"\n', None, 5, "hi  ")
    assert load_xml(data, Grant) == value
    value.lang = "es"
    text = written(value)
    assert text == (
        '<Grant xmlns:ns1="urn:b" xmlns="urn:a" ns1:type="x&quot;&#10;" xml:lang="es" '
        'size="5">hi  </Grant>'
    )
    assert load_xml(text, Grant) == value
    with pytest.raises(ValueError, match=r"\.size: missing"):
        load_xml('<Grant xmlns="urn:a" xmlns:b="urn:b" b:type="x"/>', Grant)


@xml_model("p", ns="urn:p")
@dataclass
class Mixed:
    none: Annotated[str, XmlElement(ns="")]
    other: Annotated[str, XmlElement(ns="urn:o")]
    own: str


def test_namespaces_are_reset():
    text = written(Mixed("1", "2", "3"))
    assert text == (
        '<p xmlns:ns1="urn:o" xmlns="urn:p"><none xmlns="">1</none>'
        "<ns1:other>2</ns1:other><own>3</own></p>"
    )
    assert load_xml(text, Mixed) == Mixed("1", "2", "3")
    with pytest.raises(ValueError, match=r"\.none: missing"):
        load_xml('<p xmlns="urn:p"><none>1</none></p>', Mixed)


@xml_model("r", ns="*")
@dataclass
class Loose:
    a: str
    inner: List[Bucket] = field(default_factory=list)


def test_any_namespace():
    for ns in ("", ' xmlns="urn:x"'):
        assert load_xml(f"<r{ns}><a>1</a></r>", Loose).a == "1"
    inner = (
        "<inner><Name>n</Name><CreationDate>2026-01-02T03:04:05Z</CreationDate></inner>"
    )
    found = load_xml(f'<r xmlns="urn:x"><a>1</a>{inner}</r>', Loose)
    assert found.inner == [Bucket("n", WHEN)]
    with pytest.raises(TypeError, match=r"namespace '\*', so it can only be read"):
        dump_xml(Loose("1"))


@xml_model("set", ns="DAV:")
@dataclass
class Set:
    value: Annotated[str, XmlText()]


@xml_model("remove", ns="DAV:")
@dataclass
class Remove:
    value: Annotated[str, XmlText()]


@xml_model("propertyupdate", ns="DAV:")
@dataclass
class Update:
    steps: List[Union[Set, Remove]]


def test_a_union_keeps_the_order():
    value = Update([Set("1"), Remove("1"), Set("2")])
    text = written(value)
    assert text == (
        '<propertyupdate xmlns="DAV:"><set>1</set><remove>1</remove><set>2</set>'
        "</propertyupdate>"
    )
    assert load_xml(text, Update) == value
    with pytest.raises(TypeError, match="expected Set or Remove, got str"):
        dump_xml(Update(["x"]))  # type: ignore[list-item]


@dataclass
class Blob:
    name: Annotated[str, XmlElement("Name")]


@xml_model("Results")
@dataclass
class Blobs:
    blobs: Annotated[List[Blob], XmlElement("Blob", inside="Blobs")]
    marker: Annotated[str, XmlElement("NextMarker")]
    prefixes: Annotated[List[Blob], XmlElement("BlobPrefix", inside="Blobs")]


def test_two_lists_share_an_element():
    data = (
        "<Results><Blobs><Blob><Name>a</Name></Blob><BlobPrefix><Name>b/</Name></BlobPrefix>"
        "<Blob><Name>c</Name></Blob></Blobs><NextMarker/></Results>"
    )
    value = Blobs([Blob("a"), Blob("c")], "", [Blob("b/")])
    assert load_xml(data, Blobs) == value
    assert written(value).count("<Blobs>") == 1
    assert load_xml(dump_xml(value), Blobs) == value


@xml_model("prop", ns="DAV:")
@dataclass
class Prop:
    length: Annotated[Optional[int], XmlElement("getcontentlength")] = None
    collection: Annotated[bool, XmlFlag()] = False
    rest: Annotated[List[Element], XmlRest()] = field(default_factory=list)


def test_flags_and_the_rest():
    data = (
        '<D:prop xmlns:D="DAV:" xmlns:o="urn:o"><D:getcontentlength/><D:collection/>'
        "<o:color a='1'>red<o:x/> </o:color>\n<D:new/></D:prop>"
    )
    found = load_xml(data, Prop)
    assert (found.length, found.collection) == (None, True)
    assert [e.tag for e in found.rest] == ["{urn:o}color", "{DAV:}new"]
    assert written(found) == (
        '<prop xmlns:ns1="urn:o" xmlns="DAV:">'
        '<collection/><ns1:color a="1">red<ns1:x/> '
        "</ns1:color><new/></prop>"
    )
    assert found.rest[0].tail == "\n"
    # Something for the rest is not unknown.
    assert load_xml(data, Prop, Converter(unknown="error")) is not None


def test_unknown_parts_can_be_errors():
    strict = Converter(unknown="error")
    for data in ("<o><z/></o>", '<o z="1"/>'):
        assert load_xml(data, Optionals).a is None
        with pytest.raises(ValueError, match="nothing takes 'z'"):
            load_xml(data, Optionals, strict)
    with pytest.raises(ValueError, match="nothing takes 'z'"):
        load_xml("<Results><Blobs><z/></Blobs><NextMarker/></Results>", Blobs, strict)


@dataclass
class Page(Generic[T]):
    items: List[T]
    next: Optional["Page[T]"] = None


def test_generic_and_recursive_models():
    value = Page([Blob("a")], Page([Blob("b")]))
    data = (
        "<Page><items><Name>a</Name></items>"
        "<next><items><Name>b</Name></items></next></Page>"
    )
    assert load_xml(data, Page[Blob]) == value
    assert load_xml(data.replace("Name>", "Name >"), Page[Blob]) == value

    class Api(Client):
        base_url = "https://x.test"

        @POST("/")
        def post_page(self, page: Xml[Page[Blob]]) -> None: ...

    assert build_request(Api().post_page, value).content == HEAD + data.encode()


def test_names_come_from_the_converter():
    @dataclass
    class Item:
        some_name: str

    converter = Converter(camel_case)
    assert written(Item("a"), converter) == "<Item><someName>a</someName></Item>"
    assert load_xml("<Item><someName>a</someName></Item>", Item, converter) == Item("a")


class Money:
    def __init__(self, text: str) -> None:
        self.text = text


@dataclass
class Priced:
    price: Money


def test_hooks_get_the_text():
    converter = Converter()
    converter.register_structure_hook(Money, lambda data, tp: Money(data))
    assert (
        load_xml("<Priced><price>5 EUR</price></Priced>", Priced, converter).price.text
        == "5 EUR"
    )
    with pytest.raises(TypeError, match="Money needs a hook to unstructure it too"):
        dump_xml(Priced(Money("1")), converter)
    converter.register_unstructure_hook(Money, lambda money: money.text)
    assert written(Priced(Money("1")), converter) == "<Priced><price>1</price></Priced>"


def test_only_annotated_attributes():
    class Plain:
        a: int
        b: List[str]
        c: str = "c"

    found = load_xml("<Plain><a>1</a></Plain>", Plain)
    assert (found.a, found.b, found.c) == (1, [], "c")
    assert written(found) == "<Plain><a>1</a><c>c</c></Plain>"


def test_subclasses_are_sent_with_their_fields():
    @xml_model("base", ns="urn:1")
    @dataclass
    class Base:
        a: str

    @xml_model("sub", ns="urn:2")
    @dataclass
    class Sub(Base):
        b: str

    @xml_model("holder")
    @dataclass
    class Holder:
        x: Base

    assert written(Sub("1", "2")) == (
        '<sub xmlns:ns1="urn:1" xmlns="urn:2"><ns1:a>1</ns1:a><b>2</b></sub>'
    )
    assert "<ns2:b>2</ns2:b>" in written(Holder(Sub("1", "2")))


class Dictionary(TypedDict):
    a: str


def _model(tp: Any) -> Any:
    return dataclass(type("M", (), {"__annotations__": {"x": tp}}))


@pytest.mark.parametrize(
    "tp, message",
    [
        (Dict[str, str], "cannot be XML"),
        (Any, "cannot be XML"),
        (Dictionary, "cannot be XML"),
        (object, "cannot be XML"),
        (list, "needs the type of its items"),
        (Tuple[int, str], "needs the type of its items"),
        (List[List[int]], "put the list in a field"),
        (List[Optional[int]], "cannot be None"),
        (Union[int, str], "is a union"),
        (Union[Set, Bucket], "is a union|needs a name"),
        (Annotated[int, XmlFlag()], "XmlFlag needs a bool"),
        (Annotated[List[int], XmlText()], "one simple type"),
        (Annotated[Bucket, XmlAttribute()], "one simple type"),
        (Annotated[List[str], XmlRest()], "XmlRest needs a list"),
        (Annotated[int, XmlText(), XmlAttribute()], "several markers"),
        (Annotated[Union[Set, Remove], XmlElement("x")], "names of its classes"),
        (TypeVar("U"), "not filled in"),
        (None, "cannot always be None"),
        (List[Annotated[int, XmlElement("y")]], "around the list, not its items"),
    ],
)
def test_types_that_cannot_be_xml(tp, message):
    with pytest.raises(TypeError, match=message):
        load_xml("<M/>", _model(tp))


@pytest.mark.parametrize("tp", [List[Bucket], str, int, Dict[str, str], Any, None])
def test_types_that_cannot_be_the_root(tp):
    with pytest.raises(TypeError):
        load_xml("<a/>", tp)


def test_two_fields_for_one_element():
    @dataclass
    class Twice:
        a: str
        b: Annotated[str, XmlElement("a", ns="*")]

    with pytest.raises(TypeError, match=r"Twice\.b: it takes the same XML as a"):
        load_xml("<Twice/>", Twice)

    @dataclass
    class Wrapped:
        a: str
        b: Annotated[List[str], XmlElement("x", inside="a")]

    with pytest.raises(TypeError, match="it takes the same XML as a"):
        load_xml("<Wrapped/>", Wrapped)


@pytest.mark.parametrize(
    "name", ["", "a b", "D:prop", "{x}y", "1a", "a>", "²", "a\n", None, 5]
)
def test_names_are_checked(name):
    with pytest.raises(TypeError):
        xml_model(name)


# -- documents ----------------------------------------------------------------


@xml_model("t")
@dataclass
class Text:
    value: Annotated[str, XmlText()]


@pytest.mark.parametrize(
    "data",
    [
        b'<!DOCTYPE t [<!ENTITY a "b">]><t>&a;</t>',
        b'<!DOCTYPE t SYSTEM "file:///etc/passwd"><t/>',
        b"<!DOCTYPE t><t/>",
    ],
)
def test_a_document_type_is_refused(data):
    with pytest.raises(ValueError, match="document type"):
        load_xml(data, Text)


@pytest.mark.parametrize(
    "data", [b"", b"<t>", b"{}", b"<t>&x;</t>", b"<t>\xff</t>", b"<t/><t/>"]
)
def test_what_is_not_xml(data):
    with pytest.raises(ValueError):
        load_xml(data, Text)


@pytest.mark.parametrize("bad", ["\0", "\x0b", "\ufffe", "\ud800"])
def test_characters_that_xml_cannot_hold(bad):
    with pytest.raises(ValueError, match="XML cannot hold"):
        dump_xml(Text(bad))


def test_numbers_that_are_not_finite():
    with pytest.raises(ValueError, match="cannot send nan"):
        dump_xml(Scalars(f=float("nan")))


class Api(Client):
    base_url = "https://x.test"

    @GET("/t")
    def text(self) -> Xml[Text]: ...

    @GET("/o", none_on=404)
    def optional(self) -> Optional[Xml[Text]]: ...

    @GET("/w")
    def both(self) -> WithResponse[Xml[Text]]: ...

    @GET("/raw")
    def raw(self) -> Xml[Element]: ...

    @PUT("/t")
    def put(self, text: Xml[Text]) -> None: ...

    @PUT("/u")
    def put_as(
        self, text: Annotated[Optional[Text], XmlBody(content_type="text/xml")] = None
    ) -> None: ...


class AsyncApi(AsyncClient):
    base_url = "https://x.test"

    @GET("/t")
    async def text(self) -> Xml[Text]: ...


def mocked(routes: Dict[str, Any], transport: Any = MockTransport) -> Any:
    """Return a transport with an answer for each route."""
    mock = transport()
    for route, reply in routes.items():
        mock.on(*route.split(), reply)
    return mock


def answer(
    content: bytes, content_type: str = "application/xml", status: int = 200
) -> Any:
    return MockResponse(status, content=content, headers={"Content-Type": content_type})


@pytest.mark.parametrize(
    "body, content_type",
    [
        ("<t>ñ</t>".encode(), "application/xml"),
        ("<t>ñ</t>".encode("latin-1"), "application/xml; charset=ISO-8859-1"),
        (
            "<?xml version='1.0' encoding='utf-8'?><t>ñ</t>".encode("latin-1"),
            "text/xml; charset=latin-1",
        ),
        (
            "<?xml version='1.0' encoding='latin-1'?><t>ñ</t>".encode("latin-1"),
            "text/xml",
        ),
        ("<t>ñ</t>".encode("utf-16"), "text/xml; charset=latin-1"),
        (
            "<?xml version='1.0' encoding='latin-1'?><t>ñ</t>".encode("utf-8-sig"),
            "text/xml",
        ),
        ("<t>ñ</t>".encode("utf-16-be"), "text/xml; charset=utf-16be"),
        ("<t>ñ</t>".encode(), "text/xml; charset=nonsense"),
    ],
)
def test_the_charset(body, content_type):
    api = Api(transport=mocked({"GET /t": answer(body, content_type)}))
    assert api.text() == Text("ñ")


def test_results():
    mock = mocked(
        {
            "GET /t": answer(b"<t>a</t>"),
            "GET /o": answer(b""),
            "GET /w": answer(b"<t>b</t>", status=207),
            "GET /raw": answer(b"<any/>"),
        }
    )
    api = Api(transport=mock)
    assert api.text() == Text("a")
    assert mock.requests[0].headers["Accept"].startswith("application/xml")
    assert api.optional() is None
    assert (api.both().data, api.both().status_code) == (Text("b"), 207)
    assert api.raw().tag == "any"
    assert api.send(Request("GET", "https://x.test/t"), stream=False).parse(
        Xml[Text]
    ) == Text("a")


@pytest.mark.parametrize(
    "body, message",
    [
        (b"", "expected Text, but the body is empty"),
        (b"<html/>", "Text: expected the element 't', got 'html'"),
        (b"<html>", "not usable XML"),
        (b"<!DOCTYPE t><t/>", "document type"),
    ],
)
def test_bodies_that_do_not_fit(body, message):
    api = Api(transport=mocked({"GET /t": answer(body)}))
    with pytest.raises(DecodeError, match=message) as caught:
        api.text()
    assert caught.value.response is not None


@dataclass
class Node:
    child: Optional["Node"] = None


def test_a_very_deep_document():
    deep = b"<child>" * 100_000 + b"</child>" * 100_000
    api = Api(transport=mocked({"GET /t": answer(b"<Node>" + deep + b"</Node>")}))
    with pytest.raises(DecodeError, match="RecursionError"):
        api.send(Request("GET", "https://x.test/t"), stream=False).parse(Xml[Node])


def test_bodies():
    request = build_request(Api().put, Text("a"))
    assert request.content == HEAD + b"<t>a</t>"
    assert request.headers["Content-Type"] == "application/xml"
    assert build_request(Api().put_as, Text("a")).headers["Content-Type"] == "text/xml"
    empty = build_request(Api().put_as)
    assert not empty.content and "Content-Type" not in empty.headers


def test_async():
    async def run() -> Any:
        mock = mocked({"GET /t": answer(b"<t>a</t>")}, AsyncMockTransport)
        async with AsyncApi(transport=mock) as api:
            return await api.text()

    assert asyncio.run(run()) == Text("a")


def test_the_two_forms_are_compared():
    class One(Client):
        base_url = "https://x.test"

        @GET("/t")
        def text(self) -> Xml[Text]: ...

    class Two(AsyncClient):
        base_url = "https://x.test"

        @GET("/t")
        async def text(self) -> Text: ...

    assert_same_api(One, AsyncApi)
    with pytest.raises(AssertionError, match="result"):
        assert_same_api(One, Two)


@xml_model("Error")
@dataclass
class Failure:
    code: Annotated[str, XmlElement("Code")]


class Failing(Api):
    error_models = {"default": Xml[Failure]}


def test_error_models():
    mock = mocked({"GET /t": answer(b"<Error><Code>No</Code></Error>", status=409)})
    with pytest.raises(HTTPError) as caught:
        Failing(transport=mock).text()
    assert caught.value.body == Failure("No")
    mock = mocked({"GET /t": answer(b"<html>", status=500)})
    with pytest.raises(HTTPError) as caught:
        Failing(transport=mock).text()
    assert caught.value.body is None

    with pytest.raises(TypeError, match="cannot be XML"):

        class Wrong(Client):
            base_url = "https://x.test"
            error_models = {404: Xml[Dict[str, str]]}


def test_wrong_declarations():
    def declare(message: str, make: Any) -> None:
        with pytest.raises(TypeError, match=message):
            make()

    def two() -> None:
        class A(Client):
            base_url = "https://x.test"

            @PUT("/")
            def f(self, a: Xml[Text], b: Body[int]) -> None: ...

    def embedded() -> None:
        class B(Client):
            base_url = "https://x.test"

            @PUT("/")
            def f(self, a: Annotated[Text, XmlBody(embed=True)]) -> None: ...

    def fixed() -> None:
        class C(Client):
            base_url = "https://x.test"

            @PUT("/", json={"a": 1})
            def f(self, a: Xml[Text]) -> None: ...

    def stream() -> None:
        class D(Client):
            base_url = "https://x.test"

            @GET("/")
            def f(self) -> Stream[Xml[Text]]: ...

    def nested() -> None:
        class E(Client):
            base_url = "https://x.test"

            @GET("/")
            def f(self) -> List[Xml[Text]]: ...

    def wildcard() -> None:
        class F(Client):
            base_url = "https://x.test"

            @PUT("/")
            def f(self, a: Xml[Loose]) -> None: ...

    declare("cannot be combined with another body", two)
    declare("cannot be a key", embedded)
    declare("json cannot change the raw body", fixed)
    declare("for a whole body", stream)
    declare("for a whole body", nested)
    declare("can only be read", wildcard)


def test_the_core_does_not_load_it():
    import subprocess
    import sys

    code = (
        "import sys, wirecall; "
        "print('wirecall._xml' in sys.modules, 'xml.etree' in sys.modules)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert done.stdout.split() == ["False", "False"]


def test_raw_elements_are_written_safely():
    @xml_model("h", ns="urn:h")
    @dataclass
    class Holder:
        any: Annotated[Element, XmlElement("a", ns="urn:z")]
        many: List[Element]
        more: Annotated[List[Element], XmlRest()]

    raw = fromstring("<z:a xmlns:z='urn:z' q='1'>x<b/>y</z:a>")
    many = [Element("{urn:h}many")]
    text = written(Holder(raw, many, [raw]))
    assert text.startswith(
        '<h xmlns:ns1="urn:z" xmlns="urn:h"><ns1:a q="1">x<b xmlns=""/>y'
    )
    found = load_xml('<h xmlns="urn:h"><a xmlns="urn:z"/><many/><many/></h>', Holder)
    assert len(found.many) == 2
    # Under another name, the field would not find it again.
    with pytest.raises(ValueError, match="any needs an element with the name"):
        dump_xml(Holder(many[0], many, []))
    for name in ("xmlns", "{http://www.w3.org/2000/xmlns/}a"):
        with pytest.raises(ValueError, match="xmlns is not an attribute|is reserved"):
            dump_xml(Element("a", {name: "urn:x"}))
    with pytest.raises(ValueError, match="is reserved"):
        dump_xml(Element("{http://www.w3.org/2000/xmlns/}a"))
    many = [Element(QName("urn:h", "many"))]
    assert "<many/>" in written(Holder(raw, many, [Comment("x")]))
    with pytest.raises(ValueError, match="many needs an element"):
        dump_xml(Holder(raw, [Comment("x")], []))
    lang = dump_xml(Element("{http://www.w3.org/XML/1998/namespace}a"))
    assert lang == HEAD + b"<xml:a/>"
    with pytest.raises(ValueError, match="not an XML name"):
        dump_xml(Element("a><b"))


def test_reserved_names():
    with pytest.raises(TypeError, match="xmlns is not an attribute"):
        XmlAttribute("xmlns")
    with pytest.raises(TypeError, match="is reserved"):
        XmlAttribute("a", ns="http://www.w3.org/2000/xmlns/")
    with pytest.raises(TypeError, match="has ns=''"):
        XmlAttribute("a", ns=None)  # type: ignore[arg-type]
    assert XmlElement("ñandú-1.0·")


class Word(enum.StrEnum):
    RED = "red"


class Odd(enum.Enum):
    YES = True
    DAY = datetime(2026, 1, 2)


@dataclass
class Enums:
    word: Optional[Word] = None
    odd: Odd = Odd.YES


def test_enums_of_other_types():
    assert load_xml("<Enums><word>\n red </word></Enums>", Enums).word is Word.RED
    assert load_xml("<Enums><word/></Enums>", Enums).word is None
    for odd in Odd:
        assert load_xml(dump_xml(Enums(odd=odd)), Enums).odd is odd


def test_strictness_reaches_every_element():
    strict = Converter(unknown="error")
    for model, data in (
        (Optionals, '<o><a z="1">5</a></o>'),
        (Blobs, '<Results><Blobs z="1"/><NextMarker/></Results>'),
        (Prop, '<prop xmlns="DAV:"><collection z="1"/></prop>'),
        (Prop, '<prop xmlns="DAV:"><collection><z xmlns=""/></collection></prop>'),
    ):
        load_xml(data, model)
        with pytest.raises(ValueError, match="nothing takes 'z'"):
            load_xml(data, model, strict)


def test_a_flag_is_not_a_boolean():
    with pytest.raises(ValueError, match=r"\.collection: expected an empty element"):
        load_xml('<prop xmlns="DAV:"><collection>false</collection></prop>', Prop)


def test_empty_text():
    @dataclass
    class Count:
        value: Annotated[Optional[int], XmlText()] = 5

    @dataclass
    class Needed:
        value: Annotated[int, XmlText()]

    assert load_xml("<Count/>", Count).value is None
    with pytest.raises(ValueError, match="missing"):
        load_xml("<Needed/>", Needed)


def test_wildcards_are_not_sent_from_a_subclass():
    @xml_model("star", ns="*")
    @dataclass
    class Star(Failure):
        more: str = ""

    @dataclass
    class Around:
        x: Failure

    with pytest.raises(TypeError, match="can only be read"):
        dump_xml(Star("1"))
    request = pytest.raises(ValueError, dump_xml, Around(Star("1")))
    request.match("can only be read")
    dump_xml(Loosely(1))


@xml_model("m", ns="urn:x*")
@dataclass
class Loosely:
    a: int


def test_wrappers_that_overlap():
    @dataclass
    class Base:
        a: Annotated[str, XmlElement("v", inside="w")]

    @xml_model("sub", ns="*")
    @dataclass
    class Sub:
        a: Annotated[str, XmlElement("v", inside="w")]

    @xml_model("both", ns="urn:x")
    @dataclass
    class Both(Sub):
        b: Annotated[str, XmlElement("u", inside="w")]

    with pytest.raises(TypeError, match="takes the same XML"):
        load_xml("<both/>", Both)


def test_utf_32():
    assert load_xml("<t>ñ</t>".encode("utf-32"), Text) == Text("ñ")


@xml_model("a")
@dataclass
class First:
    x: int = 0


@xml_model("b")
@dataclass
class Second:
    x: int = 0


class Others(Client):
    base_url = "https://x.test"
    headers = {"Content-Type": "application/json"}

    @GET("/u")
    def union(self) -> Optional[Annotated[Union[First, Second], XmlBody()]]: ...

    @GET("/n")
    def nested(
        self,
    ) -> Optional[
        Annotated[Optional[Annotated[Union[First, Second], XmlBody()]], "doc"]
    ]: ...

    @PUT("/u")
    def put(self, value: Xml[First]) -> None: ...


def test_optional_results():
    nil = b'<a xmlns:i="http://www.w3.org/2001/XMLSchema-instance" i:nil="true"/>'
    for body, value in ((b"<b/>", Second()), (b"", None), (nil, None)):
        api = Others(transport=mocked({"GET /u": answer(body), "GET /n": answer(body)}))
        assert api.union() == value
        assert api.nested() == value
    with pytest.raises(ValueError, match="it is nil"):
        load_xml(nil, First)


def test_the_media_type_wins_over_defaults():
    request = build_request(Others().put, First())
    assert request.headers["Content-Type"] == "application/xml"


def test_examples_in_xml_are_skipped():
    class Shown(Client):
        base_url = "https://x.test"
        error_models = {409: Xml[Failure]}

        @GET("/", examples={200: "<t/>", 409: "<Error/>"})
        def f(self) -> Xml[Text]: ...

    assert len(check_examples(Shown)) == 2


def test_an_error_body_that_a_custom_reader_rejects():
    class Number:
        stream = False
        accept = "*/*"

        def read(self, response: Any, context: Any) -> int:
            return int(fromstring(response.text).text or "")

    class Numbers(Client):
        base_url = "https://x.test"
        error_models = {404: Annotated[int, ReadWith(Number())]}

        @GET("/")
        def f(self) -> None: ...

    for body, value in ((b"<a>5</a>", 5), (b"<a>no</a>", None), (b"<html>", None)):
        with pytest.raises(HTTPError) as caught:
            Numbers(transport=mocked({"GET /": answer(body, status=404)})).f()
        assert caught.value.body == value


class Kind(enum.StrEnum):
    EMPTY = ""
    A = "a"


class Strange(enum.Enum):
    NONE = None
    PAIR = (1, 2)
    BIG = float("inf")
    RAW = b"\0\xff"
    RED = "red"


@dataclass
class Kinds:
    text: Annotated[Kind, XmlText()]
    kind: Annotated[Optional[Kind], XmlAttribute()] = None
    strange: Optional[Strange] = None
    lit: Literal[None, "a"] = "a"


def test_enums_with_strange_members():
    value = Kinds(Kind.EMPTY, Kind.EMPTY, Strange.RED)
    assert load_xml(dump_xml(value), Kinds) == value
    value = Kinds(Kind.EMPTY, strange=Strange.RAW)
    assert load_xml(dump_xml(value), Kinds) == value
    with pytest.raises(ValueError, match="expected one of"):
        load_xml("<Kinds><strange>blue</strange></Kinds>", Kinds)


def test_none_in_a_union_with_a_default():
    @dataclass
    class Holder:
        x: Optional[Union[First, Second]] = field(default_factory=First)

    for value in (Holder(None), Holder(Second(3)), Holder()):
        assert load_xml(dump_xml(value), Holder) == value


def test_too_deep_outside_a_call():
    deep = b"<Node>" + b"<child>" * 100_000 + b"</child>" * 100_000 + b"</Node>"
    with pytest.raises(ValueError, match="nested too deep"):
        load_xml(deep, Node)
