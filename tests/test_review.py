# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Bugs that a review of the whole library found, one or more tests for each."""

import itertools
import json
import os
import socket
import threading
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import (
    Annotated,
    Any,
    AsyncIterator,
    Dict,
    Generic,
    Iterator,
    List,
    Literal,
    TypedDict,
    TypeVar,
    Union,
)

import pydantic
import pytest
from test_openapi import (  # noqa: F401
    INT,
    STR,
    body,
    fields,
    make,
    obj,
    ok,
    ref,
    result_of,
    sent,
    signature,
    spec,
)

from wirecall import (
    GET,
    POST,
    UNSET,
    AsyncClient,
    AsyncResponse,
    Body,
    BodyParam,
    Client,
    Converter,
    DeadlineExceeded,
    Discriminator,
    JsonBody,
    PathParam,
    Service,
    StructureError,
    camel_case,
    service,
)
from wirecall._lines import LineSplitter, LineTooLong
from wirecall._messages import Response
from wirecall.openapi import generate
from wirecall.openapi._models import Shape
from wirecall.testing import MockTransport, assert_same_api, read_request

T = TypeVar("T")


# -- reading ------------------------------------------------------------------


@dataclass
class One:
    tag: Literal[1]


@dataclass
class Yes:
    tag: Literal[True]


class Box(TypedDict, Generic[T]):
    value: T


class Nested(pydantic.BaseModel):
    price: Decimal = pydantic.Field(
        validation_alias=pydantic.AliasPath("offers", -1, "price")
    )


def test_a_tag_of_true_is_not_a_tag_of_one():
    for tp in (Union[One, Yes], Annotated[Union[One, Yes], Discriminator("tag")]):
        assert Converter().structure({"tag": True}, tp) == Yes(True)
        assert Converter().structure({"tag": 1}, tp) == One(1)


def test_a_dict_is_tried_after_the_model_that_a_tag_names():
    @dataclass
    class A:
        kind: Literal[1]
        x: int

    @dataclass
    class B:
        kind: Literal[2]
        y: int

    converter = Converter()
    assert converter.structure({"kind": 1}, Union[A, B, Dict[str, int]]) == {"kind": 1}
    with pytest.raises(StructureError, match=r"\.x: missing"):
        converter.structure({"kind": 1}, Union[A, B])


def test_a_union_without_its_tag():
    @dataclass
    class A:
        a: int
        kind: Literal["a"] = "a"

    @dataclass
    class B:
        b: int
        kind: Literal["b"] = "b"

    converter = Converter()
    assert converter.structure({"a": 1}, Union[A, B]) == A(1)
    for data in ({"a": 1, "kind": "c"}, {"a": 1, "kind": None}, {}):
        with pytest.raises(StructureError, match="expected one of A, B"):
            converter.structure(data, Union[A, B])


def test_two_keys_with_the_same_value():
    converter = Converter()
    with pytest.raises(
        StructureError, match=r"\['01'\]: another key has the same value"
    ):
        converter.structure({"1": "a", "01": "b"}, Dict[int, str])
    with pytest.raises(TypeError, match="two keys of a dict are sent as '1'"):
        converter.unstructure({1: "a", "1": "b"})
    assert converter.unstructure({1: "a", "1": UNSET}) == {"1": "a"}


def test_generic_typeddict():
    converter = Converter()
    converter.check(Box[int])
    assert converter.structure({"value": 1}, Box[int]) == {"value": 1}
    with pytest.raises(StructureError, match=r"\.value: expected int"):
        converter.structure({"value": "x"}, Box[int])


def test_metadata_without_a_hash():
    assert Converter().load_json(b"1", Annotated[int, {}]) == 1


def test_digits_of_a_decimal_behind_an_alias_path():
    converter = Converter()
    data = converter.load_json(
        b'{"offers":[{"price":1},{"price":0.1234567890123456789}]}', Nested
    )
    assert converter.structure(data, Nested).price == Decimal("0.1234567890123456789")


def test_the_line_ending_does_not_count_for_the_limit():
    for pieces in ([b"a\r\n"], [b"a\r", b"\n"], [b"x\na\r", b"\n"]):
        splitter = LineSplitter("utf-8", 1)
        assert [line for piece in pieces for line in splitter.feed(piece)][-1] == "a"
    for long in (b"ab\r\n", b"ab", b"a\r\r"):
        with pytest.raises(LineTooLong):
            list(LineSplitter("utf-8", 1).feed(long))


def test_only_the_start_of_a_body_has_a_byte_order_mark():
    lines = LineSplitter("utf-8-sig", None).feed("\ufeffa\n\ufeffb\n".encode())
    assert list(lines) == ["a", "\ufeffb"]


def test_negative_chunk_size():
    with pytest.raises(ValueError, match="negative"):
        list(Response(200, content=b"abc").iter_bytes(-1))


def test_the_body_gets_only_the_time_that_the_headers_left():
    server = socket.create_server(("127.0.0.1", 0))

    def answer():
        connection, _ = server.accept()
        with connection:
            connection.recv(65536)
            time.sleep(0.4)
            connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n")
            stop.wait(5)

    class Api(Client):
        @GET("/")
        def get(self) -> Any: ...

    stop = threading.Event()
    thread = threading.Thread(target=answer)
    thread.start()
    start = time.monotonic()
    try:
        with Api(f"http://127.0.0.1:{server.getsockname()[1]}", deadline=0.8) as api:
            with pytest.raises(DeadlineExceeded):
                api.get()
        # It was 1.2 s: the body could take the whole 0.8 s again.
        assert time.monotonic() - start < 1.1
    finally:
        stop.set()
        thread.join()
        server.close()


# -- sending and declaring ----------------------------------------------------


def test_a_key_called_content_stays_at_home():
    class Api(Client):
        headers = {
            "Content-Api-Key": "secret",
            "Accept-Key": "secret",
            "Content-Language": "es",
        }

        @GET("/a")
        def get(self) -> Any: ...

    mock = MockTransport()
    mock.on(
        "GET", "/a", status=302, headers={"Location": "https://other.example/b"}
    ).on("GET", "/b", json=1)
    Api("https://api.example.com", transport=mock).get()
    headers = mock.requests[-1].headers
    assert "Content-Api-Key" not in headers and "Accept-Key" not in headers
    assert headers["Content-Language"] == "es"


def test_threads_share_a_service():
    class Slow(Service):
        def __init__(self):
            time.sleep(0.05)

    class Api(Client):
        slow = service(Slow)

    api, found = Api("https://api.example.com", transport=MockTransport()), []
    threads = [
        threading.Thread(target=lambda: found.append(api.slow)) for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len({id(one) for one in found}) == 1


def test_two_parameters_for_one_place():
    with pytest.raises(TypeError, match="several parameters fill the placeholder 'id'"):

        class Paths(Client):
            @GET("/{id}")
            def get(
                self,
                x: Annotated[int, PathParam("id")],
                y: Annotated[int, PathParam("id")],
            ) -> None: ...

    with pytest.raises(TypeError, match="several parameters have the key 'k'"):

        class Bodies(Client):
            @POST("/")
            def put(
                self,
                x: Annotated[int, BodyParam("k")],
                y: Annotated[int, BodyParam("k")],
            ) -> None: ...


def test_an_embedded_body_has_no_media_type():
    with pytest.raises(TypeError, match="cannot have a media type of its own"):

        class Api(Client):
            @POST("/")
            def put(
                self, x: Annotated[int, JsonBody(embed=True, content_type="a/b+json")]
            ) -> None: ...


def test_an_empty_none_on_with_a_stream():
    class Api(AsyncClient):
        @GET("/", stream=True, none_on=[])
        def get(self) -> AsyncResponse: ...

    with pytest.raises(TypeError, match="none_on"):

        class Wrong(AsyncClient):
            @GET("/", stream=True, none_on=[404])
            def get(self) -> AsyncResponse: ...


def test_iterators_of_different_items_differ():
    class Sync(Client):
        @POST("/")
        def put(self, data: Body[Iterator[bytes]]) -> None: ...

    class Same(AsyncClient):
        @POST("/")
        async def put(self, data: Body[AsyncIterator[bytes]]) -> None: ...

    class Other(AsyncClient):
        @POST("/")
        async def put(self, data: Body[AsyncIterator[str]]) -> None: ...

    assert_same_api(Sync, Same)
    with pytest.raises(AssertionError, match="parameter 'data'"):
        assert_same_api(Sync, Other)


def test_read_request_knows_headers_by_their_whole_name():
    client, server = socket.socketpair()
    with client, server:
        server.settimeout(2)
        client.sendall(b"GET / HTTP/1.1\r\nX-Content-Length: 5\r\n\r\n")
        assert read_request(server).endswith(b"\r\n\r\n")
        client.sendall(
            b"POST / HTTP/1.1\r\nX-Content-Length: 9\r\nContent-Length: 2\r\n\r\nab"
        )
        assert read_request(server).endswith(b"\r\n\r\nab")


# -- the generator ------------------------------------------------------------


def notes(make, name):  # noqa: F811
    return make.result.notes.get(name, [])


def test_a_link_in_the_folder_is_not_followed(make, tmp_path):  # noqa: F811
    make(spec())
    folder, victim = tmp_path / make.name, tmp_path / "victim"
    victim.write_text("keep")
    (folder / "client.py").unlink()  # an unchanged file is not written again
    (folder / f".client.py.{os.getpid()}.tmp").symlink_to(victim)
    generate(tmp_path / f"api{make.number}.json", folder)
    assert victim.read_text() == "keep"


def test_flow_yaml(tmp_path):
    pytest.importorskip("yaml")
    path = tmp_path / "api.yaml"
    path.write_text(
        "{openapi: 3.0.0, info: {title: T}, "
        "paths: {/x: {get: {responses: {'200': {description: ok}}}}}}"
    )
    assert generate(path).endpoints == 1


def test_one_login_with_two_keys_is_not_two_logins(make):  # noqa: F811
    keys = {name: {"type": "apiKey", "in": "header", "name": name} for name in "AB"}
    operation = {"security": [{"A": [], "B": []}], "responses": ok()}
    definition = spec({"/x": {"get": operation}}, security=[{"A": []}, {"B": []}])
    definition["components"]["securitySchemes"] = keys
    make(definition)
    assert notes(make, "endpoint with other credentials") == ["GET /x: A and B"]


def test_notes_on_what_the_client_cannot_do(make):  # noqa: F811
    place = {
        "name": "id",
        "in": "path",
        "required": True,
        "style": "label",
        "schema": INT,
    }
    data = {**obj(["x"], x=STR), "additionalProperties": True}
    make(
        spec(
            {
                "/x/{id}": {
                    "post": {
                        "parameters": [place],
                        "requestBody": body(data),
                        "responses": ok(),
                    }
                }
            }
        )
    )
    assert notes(make, "path parameter in a special style, now plain") == [
        "POST /x/{id} id"
    ]
    assert notes(make, "optional body, which its fields make necessary") == [
        "POST /x/{id}"
    ]
    assert notes(make, "keys that the model does not name, left out") == [
        "POST /x/{id}"
    ]


def test_parts_that_repeat_are_worked_out_once(make):  # noqa: F811
    schemas = {"L0": obj(a=INT)}
    for level in range(1, 31):
        schemas[f"L{level}"] = {"allOf": [ref(f"L{level - 1}")] * 2}
    result_of(make, ref("L30"), schemas)
    assert list(fields(make, "L30")) == ["a"]


def test_properties_next_to_a_reference(make):  # noqa: F811
    result_of(
        make, ref("B"), {"A": obj(a=INT), "B": {**ref("A"), "properties": {"b": STR}}}
    )
    assert list(fields(make, "B")) == ["a", "b"]


def test_values_of_several_types(make):  # noqa: F811
    result_of(make, obj(["e"], e={"enum": ["active", 0.5]}))
    assert fields(make, "XGetResult")["e"] == "Union[float, str]"


def test_both_parts_limit_the_values(make):  # noqa: F811
    parts = [obj(e={"enum": ["a", "b"]}), obj(["e"], e={"enum": ["b", "c"]})]
    sent(make, ref("M"), {"M": {"allOf": parts}})
    text = make.result.files["models.py"]
    assert "'b'" in text.replace('"', "'") and "'c'" not in text.replace('"', "'")


def test_a_later_part_can_describe_the_values(make):  # noqa: F811
    parts = [
        obj(e={**STR, "enum": ["a", "b"], "description": "Before."}),
        obj(e={**STR, "description": "After."}),
    ]
    sent(make, ref("M"), {"M": {"allOf": parts}})
    text = make.result.files["models.py"]
    assert "After." in text and "Before." not in text and '"a"' in text


def test_every_pattern_counts(make):  # noqa: F811
    schema = {
        "type": "object",
        "patternProperties": {"^s": STR, "^n": INT},
        "additionalProperties": False,
    }
    api = result_of(make, schema)
    assert signature(make, "get").endswith("-> Dict[str, Union[int, str]]")
    make.mock.on("GET", "/x", json={"s": "a", "n": 1})
    assert api.x.get() == {"s": "a", "n": 1}


# -- found in the review of the fixes above -----------------------------------


K = TypeVar("K")
V = TypeVar("V")


class Child(Box[int]):
    more: str


class Swap(Box[K], Generic[V, K]):
    other: V


class Deep(Swap[V, int], Generic[V]):
    pass


class Inherits(Box[K], Generic[T, K]):
    other: T


class Wrapped(Box[List[T]], Generic[T]):
    more: int


class Narrow(Box[Any], Generic[T]):
    value: T


def test_typeddict_that_inherits_from_a_generic_one():
    converter = Converter()
    for tp, good, bad in (
        (Child, {"value": 1, "more": "x"}, {"value": "x", "more": "x"}),
        (Swap[int, str], {"value": "x", "other": 1}, {"value": 1, "other": 1}),
        (Inherits[int, str], {"value": "x", "other": 1}, {"value": 1, "other": 1}),
        (Wrapped[int], {"value": [1], "more": 1}, {"value": 1, "more": 1}),
        (Deep[str], {"value": 1, "other": "x"}, {"value": "x", "other": "x"}),
    ):
        converter.check(tp)
        assert converter.structure(good, tp) == good
        with pytest.raises(StructureError, match=r"\.value: expected"):
            converter.structure(bad, tp)


def test_typeddict_key_that_may_be_declared_again():
    # Python has the same annotations for both, but their types are not the same.
    # Type checkers accept this one, because the type of the base was Any.
    with pytest.raises(
        TypeError, match=r"Narrow\.value may come from Box or be declared again"
    ):
        Converter().check(Narrow[int])
    Converter().check(Narrow[Any])


def test_a_tag_that_arrives_as_a_float():
    @dataclass
    class A:
        kind: Union[Literal[1], int, float]

    @dataclass
    class B:
        kind: Union[Literal[2], int, float]

    for tp in (Union[A, B], Annotated[Union[A, B], Discriminator("kind")]):
        assert Converter().structure({"kind": 2.0}, tp) == B(2.0)
    assert Converter(unions="best").structure({"kind": 2.0}, Union[A, B]) == B(2.0)


def test_names_that_differ_only_with_the_converter():
    class Api(Client):
        converter = Converter(field_name=camel_case)

        @POST("/")
        def put(
            self, photo_url: Body[str], other: Annotated[str, BodyParam("photo_url")]
        ) -> None: ...

    mock = MockTransport()
    mock.on("POST", "/", status=204)
    Api("https://api.example.com", transport=mock).put("a", "b")
    assert json.loads(mock.requests[-1].content) == {"photoUrl": "a", "photo_url": "b"}

    with pytest.raises(TypeError, match="several parameters have the key 'photoUrl'"):

        class Wrong(Client):
            converter = Converter(field_name=camel_case)

            @POST("/")
            def put(
                self, photo_url: Body[str], other: Annotated[str, BodyParam("photoUrl")]
            ) -> None: ...


def test_alternatives_allow_the_values_of_each(make):  # noqa: F811
    parts = [obj(kind={"enum": ["a", "b"]}), obj(kind={"enum": ["b", "c"]})]
    for word in ("anyOf", "oneOf"):
        sent(make, ref("M"), {"M": {**obj(id=STR), word: parts}})
        text = make.result.files["models.py"] + make.result.files["client.py"]
        assert all(f'"{value}"' in text for value in "abc"), word


def test_alternatives_stay_within_the_own_values(make):  # noqa: F811
    def values(*parts, word="anyOf"):
        own = obj(["kind"], kind={**STR, "enum": ["a", "b"]})
        sent(make, {**own, word: list(parts)})
        code = make.result.files["client.py"] + make.result.files.get("models.py", "")
        return {value for value in "abc" if f'"{value}"' in code}

    b, bc, ca = (obj(kind={**STR, "enum": list(v)}) for v in ("b", "bc", "ca"))
    assert values(bc) == values(bc, word="oneOf") == {"b"}
    assert values(bc, ca) == {"a", "b"}
    assert values(b, obj(other=STR)) == {"a", "b"}
    for free in ({"description": "x"}, {}, True, STR):
        assert values(b, obj(kind=free, other=STR)) == {"a", "b"}
        assert values(obj(kind=free, other=STR), b) == {"a", "b"}


def test_every_small_combination_of_alternatives():
    """Compare the result with the values that the definition really allows."""
    every = frozenset("abcz")
    lists = [({**STR, "enum": list(v)}, frozenset(v)) for v in ("a", "ab", "bc")]
    lists.append(({"enum": ["b"]}, frozenset("b")))
    free = [(schema, every) for schema in (STR, {}, {"description": "x"}, True, None)]

    def shape(schema):
        return Shape({} if schema is None else {"k": schema})

    for own, *parts in itertools.product(lists + free, repeat=4):
        if own[0] is None and any(part[0] is None for part in parts):
            continue  # On purpose, the values that the others name are kept.
        right = own[1] & frozenset().union(*(part[1] for part in parts))
        first, *others = (shape(part[0]) for part in parts)
        for alternatives in ([first, *others], [first, Shape(variants=others)]):
            result = shape(own[0])
            result.add_alternatives(alternatives)
            schema = result.properties.get("k")
            found = schema.get("enum", every) if isinstance(schema, dict) else every
            assert not right or frozenset(found) == right, (own, parts, schema)


def test_an_alternative_that_takes_any_text(make):  # noqa: F811
    parts = [obj(kind={**STR, "enum": ["b"]}), obj(kind=STR)]
    for order in (parts, parts[::-1]):
        sent(make, ref("M"), {"M": {**obj(id=STR), "anyOf": order}})
        assert fields(make, "M")["kind"].startswith(
            ("str", "Optional[str]", "Union[str")
        )


def test_nested_alternatives_of_a_form(make):  # noqa: F811
    schemas = {"L0": obj(a=STR)}
    for level in range(1, 41):
        schemas[f"L{level}"] = {"oneOf": [ref(f"L{level - 1}")] * 2}
    form = {
        "operationId": "put",
        "requestBody": body(ref("L40"), "multipart/form-data"),
        "responses": ok(),
    }
    make(spec({"/x": {"post": form}}, schemas))
    assert "a:" in signature(make, "put")


def test_a_pattern_that_allows_anything(make):  # noqa: F811
    patterns = {"^x-": True, "^n": INT, "^no": False}
    result_of(
        make,
        {
            "type": "object",
            "patternProperties": patterns,
            "additionalProperties": False,
        },
    )
    assert signature(make, "get").endswith("-> Dict[str, Any]")
