# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Models in the query: flat by default, with markers on their fields."""

import enum
import logging
from dataclasses import dataclass, field
from typing import Annotated, List, Optional, TypedDict

import pytest

from wirecall import (
    GET,
    POST,
    Client,
    Converter,
    FormParam,
    HeaderParam,
    Query,
    QueryParam,
    build_request,
)
from wirecall.testing import MockTransport


@dataclass
class Filters:
    status: Optional[str] = None
    page_size: int = 20
    tags: Annotated[List[str], QueryParam(style="csv")] = field(default_factory=list)
    token: Annotated[Optional[str], QueryParam("apiToken", secret=True)] = None


class Api(Client):
    base_url = "https://api.example"

    @GET("/pets")
    def pets(self, filters: Query[Filters], q: Optional[str] = None) -> bytes: ...


def url(call, *args, **kwargs):
    return build_request(call, *args, **kwargs).url.split("?", 1)[1]


def test_a_model_in_query_is_flat_by_default():
    assert url(Api().pets, Filters(status="sold")) == "status=sold&page_size=20"


def test_markers_on_fields_give_the_name_the_style_and_the_secret():
    query = url(Api().pets, Filters(tags=["a", "b"], token="s3"), q="x")
    assert query == "page_size=20&tags=a%2Cb&apiToken=s3&q=x"


def test_a_secret_field_is_hidden(caplog):
    mock = MockTransport().on("GET", "/pets", content=b"ok")
    with caplog.at_level(logging.DEBUG, logger="wirecall"):
        Api(transport=mock).pets(Filters(token="s3cr3t"))
    assert "apiToken=" in caplog.text
    assert "s3cr3t" not in caplog.text
    assert "s3cr3t" not in repr(mock.requests[-1])


def test_names_follow_the_converter():
    class Camel(Api):
        converter = Converter(
            field_name=lambda n: n.split("_")[0] + "Size" if "_" in n else n
        )

    assert url(Camel().pets, Filters()) == "pageSize=20"


def test_field_markers_only_in_a_flat_model():
    with pytest.raises(TypeError, match="only 'flat' uses"):

        class Deep(Client):
            @GET("/x")
            def get(self, f: Annotated[Filters, QueryParam(style="deep")]) -> None: ...


@dataclass
class Plain:
    a: int = 1
    b: Optional[str] = None


def test_a_model_without_markers_may_have_any_style():
    class Json(Client):
        base_url = "https://api.example"

        @GET("/x")
        def get(self, f: Annotated[Plain, QueryParam(style="json")]) -> None: ...

    assert url(Json().get, Plain()) == "f=%7B%22a%22%3A1%7D"


def test_a_nested_style_on_a_field_is_rejected():
    @dataclass
    class Nested:
        x: Annotated[List[str], QueryParam(style="deep")] = field(default_factory=list)

    with pytest.raises(TypeError, match="a field of a query model takes"):

        class Bad(Client):
            @GET("/x")
            def get(self, f: Query[Nested]) -> None: ...


def test_a_marker_of_another_place_is_rejected():
    @dataclass
    class Mixed:
        x: Annotated[str, HeaderParam()] = ""

    with pytest.raises(TypeError, match="takes only QueryParam"):

        class Bad(Client):
            @GET("/x")
            def get(self, f: Query[Mixed]) -> None: ...


def test_markers_on_a_model_with_its_own_hook_are_rejected():
    hooked = Converter()
    hooked.register_unstructure_hook(Filters, lambda f: {"s": f.status})

    with pytest.raises(TypeError, match="unstructure hook of its own"):

        class Bad(Client):
            converter = hooked

            @GET("/x")
            def get(self, f: Query[Filters]) -> None: ...


def test_a_marked_field_written_under_another_key_fails_closed():
    """A converter that renames a field must not lose its secret mark."""

    class Renaming(Converter):
        def unstructure(self, obj, *, partial=False):
            data = super().unstructure(obj, partial=partial)
            if isinstance(data, dict) and "token" in data:
                data["t"] = data.pop("token")
            return data

    class Api4(Client):
        base_url = "https://api.example"
        converter = Renaming()

        @GET("/x")
        def get(self, f: Query[Filters]) -> None: ...

    with pytest.raises(TypeError, match="was not written under the key 'token'"):
        build_request(Api4().get, Filters(token="s3"))


def test_two_parameters_with_one_name_are_rejected():
    with pytest.raises(TypeError, match="send the query parameter 'status'"):

        class Bad(Client):
            @GET("/x")
            def get(self, f: Query[Filters], status: str = "") -> None: ...

    with pytest.raises(TypeError, match="send the query parameter 'apiToken'"):

        class Bad2(Client):
            @GET("/x")
            def get(
                self,
                f: Query[Filters],
                token: Annotated[str, QueryParam("apiToken")] = "",
            ) -> None: ...


def test_none_fields_are_left_out_and_defaults_apply():
    assert url(Api().pets, Filters(status=None, tags=[])) == "page_size=20"


def test_a_typeddict_is_a_query_model():
    class Search(TypedDict, total=False):
        term: str
        limit: Annotated[int, QueryParam("max")]

    class Api2(Client):
        base_url = "https://api.example"

        @GET("/search")
        def search(self, s: Query[Search]) -> None: ...

    assert url(Api2().search, {"term": "cat", "limit": 3}) == "term=cat&max=3"


def test_a_pydantic_model_with_aliases():
    pydantic = pytest.importorskip("pydantic")
    from wirecall.pydantic import PydanticConverter

    class Search(pydantic.BaseModel):
        term: str = pydantic.Field(alias="q")
        key: Annotated[Optional[str], QueryParam("apiKey", secret=True)] = None

    class Api3(Client):
        base_url = "https://api.example"
        converter = PydanticConverter()

        @GET("/search")
        def search(self, s: Query[Search]) -> None: ...

    request = build_request(Api3().search, Search(q="cat", key="k"))
    assert request.url.endswith("?q=cat&apiKey=k")
    assert "apiKey" in request._secret_query


def test_a_generated_flat_model_with_an_empty_nested_field_still_works():
    @dataclass
    class Inner:
        x: int

    @dataclass
    class Outer:
        a: int = 1
        inner: Optional[Inner] = None

    class Generated(Client):
        base_url = "https://api.example"

        @GET("/x")
        def get(self, o: Annotated[Outer, QueryParam(style="flat")]) -> None: ...

    assert url(Generated().get, Outer()) == "a=1"
    with pytest.raises(TypeError, match="nested"):
        build_request(Generated().get, Outer(inner=Inner(2)))


def test_markers_inside_not_required_and_optional_apply():
    from typing import NotRequired

    class Search(TypedDict):
        term: str
        token: NotRequired[Annotated[str, QueryParam("apiToken", secret=True)]]

    @dataclass
    class Opt:
        token: Optional[Annotated[str, QueryParam("apiToken", secret=True)]] = None

    class Api5(Client):
        base_url = "https://api.example"

        @GET("/a")
        def a(self, s: Query[Search]) -> None: ...

        @GET("/b")
        def b(self, s: Query[Opt]) -> None: ...

    for request in (
        build_request(Api5().a, {"term": "x", "token": "s3"}),
        build_request(Api5().b, Opt("s3")),
    ):
        assert "apiToken=s3" in request.url
        assert "s3" not in request.describe()


def test_an_empty_tuple_field_sends_nothing():
    from typing import Tuple

    @dataclass
    class Ids:
        ids: Annotated[Tuple[str, ...], QueryParam(style="csv")] = ()
        more: Annotated[frozenset, QueryParam(style="csv")] = frozenset()

    class Api6(Client):
        base_url = "https://api.example"

        @GET("/x")
        def get(self, i: Query[Ids]) -> None: ...

    assert build_request(Api6().get, Ids()).url.endswith("/x")
    assert url(Api6().get, Ids(ids=("a", "b"))) == "ids=a%2Cb"


def test_a_pydantic_serialization_alias_is_the_key():
    pydantic = pytest.importorskip("pydantic")
    from wirecall.pydantic import PydanticConverter

    class Search(pydantic.BaseModel):
        token: Annotated[Optional[str], QueryParam(secret=True)] = pydantic.Field(
            None, serialization_alias="apiToken"
        )

    class Api7(Client):
        base_url = "https://api.example"
        converter = PydanticConverter()

        @GET("/search")
        def search(self, s: Query[Search]) -> None: ...

    request = build_request(Api7().search, Search(token="k"))
    assert request.url.endswith("?apiToken=k")
    assert "apiToken" in request._secret_query
    with pytest.raises(TypeError, match="send the query parameter 'apiToken'"):

        class Api8(Api7):
            @GET("/other")
            def other(
                self,
                s: Query[Search],
                key: Annotated[str, QueryParam("apiToken")] = "",
            ) -> None: ...


def test_a_model_with_a_hook_of_one_value_stays_one_parameter():
    @dataclass
    class Money:
        amount: int
        currency: str

    money = Converter()
    money.register_unstructure_hook(Money, lambda m: f"{m.amount}{m.currency}")

    class Shop(Client):
        base_url = "https://api.example"
        converter = money

        @GET("/items")
        def items(self, price: Query[Money]) -> None: ...

    assert url(Shop().items, Money(12, "EUR")) == "price=12EUR"


def test_a_flat_model_with_a_renaming_hook_is_not_checked_by_its_fields():
    @dataclass
    class Hidden:
        status: Optional[str] = None

    renaming = Converter()
    renaming.register_unstructure_hook(Hidden, lambda h: {"q": h.status})

    class Api9(Client):
        base_url = "https://api.example"
        converter = renaming

        @GET("/x")
        def get(
            self,
            h: Annotated[Hidden, QueryParam(style="flat")],
            status: str = "s",
        ) -> None: ...

    assert url(Api9().get, Hidden("v")) == "q=v&status=s"


def test_a_root_model_is_not_a_query_model():
    pydantic = pytest.importorskip("pydantic")
    from wirecall._markers import is_query_model

    class Ids(pydantic.RootModel[List[int]]):
        pass

    assert not is_query_model(Ids)


def test_a_pydantic_marker_inside_optional_applies():
    pydantic = pytest.importorskip("pydantic")
    from wirecall.pydantic import PydanticConverter

    class Search(pydantic.BaseModel):
        token: Optional[Annotated[str, QueryParam("apiToken", secret=True)]] = None

    class Api10(Client):
        base_url = "https://api.example"
        converter = PydanticConverter()

        @GET("/search")
        def search(self, s: Query[Search]) -> None: ...

    request = build_request(Api10().search, Search(token="s3cr3t"))
    assert request.url.endswith("?apiToken=s3cr3t")
    assert "s3cr3t" not in request.describe()


def test_a_deep_parameter_and_a_plain_one_with_its_name_are_allowed():
    class Api11(Client):
        base_url = "https://api.example"

        @GET("/x")
        def get(
            self,
            f: Annotated[Plain, QueryParam(style="deep")],
            g: Annotated[str, QueryParam("f")] = "v",
        ) -> None: ...

    assert url(Api11().get, Plain()) == "f%5Ba%5D=1&f=v"


def test_none_is_left_out_whatever_the_converter_writes():
    pydantic = pytest.importorskip("pydantic")
    from wirecall.pydantic import PydanticConverter

    class Filters(pydantic.BaseModel):
        status: Optional[str] = None

    @dataclass
    class Needed:
        status: Optional[str]

    class Api12(Client):
        base_url = "https://api.example"
        converter = PydanticConverter()

        @GET("/x")
        def get(self, f: Query[Filters]) -> None: ...

    class Api13(Client):
        base_url = "https://api.example"

        @GET("/x")
        def get(self, f: Query[Needed]) -> None: ...

    assert build_request(Api12().get, Filters()).url == "https://api.example/x"
    assert build_request(Api13().get, Needed(None)).url == "https://api.example/x"
    assert build_request(Api13().get, Needed("")).url.endswith("/x?status=")


def test_a_converter_that_leaves_out_defaults():
    pytest.importorskip("cattrs")
    from cattrs.preconf.json import make_converter

    from wirecall.cattrs import CattrsConverter

    @dataclass
    class Filters:
        lang: Annotated[str, QueryParam("l")] = "en"
        tags: Annotated[List[str], QueryParam("t")] = field(
            default_factory=lambda: ["a"]
        )

    class Api14(Client):
        base_url = "https://api.example"
        converter = CattrsConverter(make_converter(omit_if_default=True))

        @GET("/x")
        def get(self, f: Query[Filters]) -> None: ...

    assert build_request(Api14().get, Filters()).url == "https://api.example/x"
    assert build_request(Api14().get, Filters("es")).url.endswith("/x?l=es")


def test_a_renamed_field_says_nothing_about_a_default_that_is_left_out():
    pytest.importorskip("cattrs")
    from cattrs.gen import make_dict_unstructure_fn, override
    from cattrs.preconf.json import make_converter

    from wirecall.cattrs import CattrsConverter

    @dataclass
    class Find:
        lang: Annotated[str, QueryParam("l")] = "en"
        page: int = 1

    made = make_converter(omit_if_default=True)
    hook = make_dict_unstructure_fn(
        Find, made, _cattrs_omit_if_default=True, page=override(rename="p")
    )
    made.register_unstructure_hook(Find, hook)

    class Api18(Client):
        base_url = "https://api.example"
        converter = CattrsConverter(made)

        @GET("/x")
        def get(self, f: Query[Find]) -> None: ...

    assert build_request(Api18().get, Find(page=2)).url.endswith("/x?p=2")


def test_a_secret_default_that_the_converter_renames_is_an_error():
    pytest.importorskip("cattrs")
    from cattrs.gen import make_dict_unstructure_fn, override
    from cattrs.preconf.json import make_converter

    from wirecall.cattrs import CattrsConverter

    @dataclass
    class Sec:
        token: Annotated[str, QueryParam("t", secret=True)] = "dflt-secret"

    made = make_converter()
    hook = make_dict_unstructure_fn(Sec, made, token=override(rename="tok"))
    made.register_unstructure_hook(Sec, hook)

    class Api15(Client):
        base_url = "https://api.example"
        converter = CattrsConverter(made)

        @GET("/x")
        def get(self, f: Query[Sec]) -> None: ...

    for value in (Sec(), Sec("other")):
        with pytest.raises(TypeError, match="was not written under the key"):
            build_request(Api15().get, value)


def test_a_marked_field_that_is_written_as_null():
    class Kind(enum.Enum):
        NONE = None
        X = "x"

    @dataclass
    class Find:
        kind: Annotated[Kind, QueryParam("k")]

    class Api16(Client):
        base_url = "https://api.example"

        @GET("/x")
        def get(self, f: Query[Find]) -> None: ...

    assert build_request(Api16().get, Find(Kind.NONE)).url == "https://api.example/x"
    assert build_request(Api16().get, Find(Kind.X)).url.endswith("/x?k=x")


def test_a_form_still_sends_null_as_an_empty_text():
    @dataclass
    class Note:
        name: str
        note: Optional[str]

    class Api17(Client):
        base_url = "https://api.example"

        @POST("/x")
        def post(self, f: Annotated[Note, FormParam(style="flat")]) -> None: ...

    assert build_request(Api17().post, Note("a", None)).content == b"name=a&note="
