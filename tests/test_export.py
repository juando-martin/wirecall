# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Writing an OpenAPI definition from a client class."""

import enum
import importlib.util
import json
import re
import sys
import uuid
import warnings
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import (
    Annotated,
    Any,
    Dict,
    Generator,
    Generic,
    List,
    Literal,
    NotRequired,
    Optional,
    Set,
    Tuple,
    TypedDict,
    TypeVar,
    Union,
)

import pydantic
import pytest

from wirecall import (
    DELETE,
    GET,
    HEAD,
    INJECTED,
    PATCH,
    POST,
    PUT,
    UNSET,
    AsyncClient,
    AsyncStream,
    Body,
    BodyParam,
    Client,
    Converter,
    Discriminator,
    Event,
    File,
    Form,
    FormParam,
    Header,
    Headers,
    LinkPages,
    MockResponse,
    Paginated,
    PathParam,
    Query,
    QueryParam,
    Request,
    Response,
    Service,
    Stream,
    Unset,
    WithResponse,
    build_request,
    camel_case,
    service,
    verb,
)
from wirecall.__main__ import main
from wirecall.openapi import export, generate
from wirecall.xml import Xml

T = TypeVar("T")
ROOT = Path(__file__).parent.parent


def check(definition: Any) -> None:
    """Check the rules of OpenAPI that an exporter can break."""
    json.dumps(definition, allow_nan=False)
    schemas = definition.get("components", {}).get("schemas", {})
    for name in schemas:
        assert re.fullmatch(r"[A-Za-z0-9._-]+", name)

    def look(data: Any) -> None:
        if isinstance(data, dict):
            ref = data.get("$ref")
            if isinstance(ref, str) and not ref.startswith("https:"):
                assert ref.removeprefix("#/components/schemas/") in schemas, ref
            for value in data.get("discriminator", {}).get("mapping", {}).values():
                assert value.removeprefix("#/components/schemas/") in schemas, value
            for value in data.values():
                look(value)
        elif isinstance(data, list):
            for value in data:
                look(value)

    look(definition)
    ids, shapes = [], []
    for path, item in definition["paths"].items():
        assert path.startswith("/")
        shapes.append(re.sub(r"\{.*?\}", "{}", path))
        for method, operation in item.items():
            assert method in (
                "get",
                "put",
                "post",
                "delete",
                "options",
                "head",
                "patch",
                "trace",
            )
            ids.append(operation["operationId"])
            parameters = operation.get("parameters", [])
            places = [(p["in"], p["name"]) for p in parameters]
            assert len(set(places)) == len(places)
            assert {n for w, n in places if w == "path"} == set(
                re.findall(r"\{(.*?)\}", path)
            )
            for parameter in parameters:
                assert ("schema" in parameter) != ("content" in parameter)
                assert parameter["in"] != "path" or parameter["required"] is True
            assert operation["responses"]
            for status, answer in operation["responses"].items():
                assert re.fullmatch(r"[1-5](\d\d|XX)|default", status)
                assert answer["description"]
            if "requestBody" in operation:
                assert operation["requestBody"]["content"]
    assert len(set(ids)) == len(ids)
    assert len(set(shapes)) == len(shapes)


def exported(cls: type, **options: Any) -> Tuple[Any, List[str]]:
    """Return the checked definition of a client, and the notes."""
    notes: List[str] = []
    definition = export(cls, notes=notes, **options)
    check(definition)
    assert export(cls, **options) == definition
    assert "x-wirecall" not in json.dumps(definition)
    return definition, notes


def client(**members: Any) -> type:
    """Return a client class with some members."""
    return type("Api", (Client,), {"base_url": "https://x.test", **members})


def only(cls: type, **options: Any) -> Tuple[Any, List[str]]:
    """Return the only operation of a client, and the notes."""
    definition, notes = exported(cls, **options)
    ((item,),) = [list(i.values()) for i in definition["paths"].values()]
    return item, notes


@dataclass
class Pet:
    """A pet."""

    name: str
    tag: Optional[str] = None
    born: Union[datetime, Unset] = UNSET


def test_the_frame():
    class Pets(Service, path="/pets"):
        """All the pets.

        They are nice.
        """

        @GET("/{pet_id}", none_on=404)
        def get(self, pet_id: int) -> Optional[Pet]:
            """Return a pet,
            or nothing.

            It may be old.

            Args:
                pet_id: The number.
            """
            ...

        @warnings.deprecated("no") if sys.version_info >= (3, 13) else lambda f: f
        @DELETE("/{pet_id}", base_url="https://other.test", auth=None)
        def delete(self, pet_id: int) -> None: ...

    class Shop(Client):
        """A shop."""

        base_url = "https://x.test/v1"
        pets = service(Pets)
        other = service(Pets)

    # The same service twice sends the same requests.
    bearer = {"bearer": {"type": "http", "scheme": "bearer"}}
    definition, notes = exported(Shop, title="The shop", version="3", security=bearer)
    assert definition["openapi"] == "3.1.0"
    assert definition["info"] == {
        "title": "The shop",
        "version": "3",
        "description": "A shop.",
    }
    assert definition["servers"] == [{"url": "https://x.test/v1"}]
    assert definition["security"] == [{"bearer": []}]
    assert definition["components"]["securitySchemes"] == bearer
    assert definition["tags"][0] == {
        "name": "pets",
        "description": "All the pets.\n\nThey are nice.",
    }
    item = definition["paths"]["/pets/{pet_id}"]
    assert item["get"] == {
        "operationId": "pets.get",
        "tags": ["pets"],
        "summary": "Return a pet, or nothing.",
        "description": "It may be old.",
        "parameters": [
            {
                "name": "pet_id",
                "in": "path",
                "required": True,
                "schema": {"type": "integer"},
            }
        ],
        "responses": {
            "2XX": {
                "description": "Success",
                "content": {
                    "application/json": {"schema": {"$ref": "#/components/schemas/Pet"}}
                },
            },
            "404": {"description": "Not Found"},
        },
    }
    assert item["delete"]["servers"] == [{"url": "https://other.test"}]
    assert item["delete"]["security"] == []
    if sys.version_info >= (3, 13):
        assert item["delete"]["deprecated"] is True
    assert notes == [
        "other.get: left out, because pets.get has GET /pets/{pet_id} already",
        "other.delete: left out, because pets.delete has DELETE /pets/{pet_id} already",
    ]
    assert definition["components"]["schemas"]["Pet"] == {
        "type": "object",
        "description": "A pet.",
        "properties": {
            "name": {"type": "string"},
            "tag": {"type": ["string", "null"]},
            "born": {"type": "string", "format": "date-time"},
        },
        "required": ["name"],
    }


def test_what_cannot_be_exported():
    class Open(Client, Generic[T]):
        @GET("/")
        def f(self) -> T: ...

    for wrong in (Pet, 5, client()()):
        with pytest.raises(TypeError, match="needs a client class"):
            export(wrong)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="Open is generic"):
        export(Open)


# -- parameters ---------------------------------------------------------------


@dataclass
class Point:
    x: int
    y: Optional[int] = None


@dataclass
class Filters:
    text: str
    tags: Annotated[List[str], QueryParam("tag", style="pipe")] = field(
        default_factory=list
    )
    kinds: List[str] = field(default_factory=list)


def by_name(operation: Any) -> Dict[str, Any]:
    """Return the parameters without their names."""
    found = {}
    for parameter in operation.get("parameters", []):
        found[parameter["name"]] = {k: v for k, v in parameter.items() if k != "name"}
    return found


def test_styles_as_they_are_sent():
    class Api(Client):
        base_url = "https://x.test"
        headers = {"X-Secret": "s3cret", "X-None": None}

        @GET(
            "/a",
            query={"v": 1, "tag": "fixed", "two": ["a", "b"], "no": None},
            headers={"X-Key": "k3y"},
        )
        def find(
            self,
            tag: List[str],
            csv: Annotated[Optional[List[int]], QueryParam(style="csv")] = None,
            space: Annotated[List[int], QueryParam(style="space")] = [],
            point: Annotated[Optional[Point], QueryParam(style="deep")] = None,
            deeper: Annotated[Optional[Page[int]], QueryParam(style="deep")] = None,
            raw: Annotated[Optional[Point], QueryParam(style="json")] = None,
            mixed: Annotated[Optional[List[Point]], QueryParam(style="mixed")] = None,
            x_trace: Header[Optional[List[str]]] = None,
            accept: Header[Optional[str]] = None,
        ) -> None: ...

    operation, notes = only(Api)
    found = by_name(operation)
    ints = {"type": "array", "items": {"type": "integer"}}
    assert found["tag"] == {
        "in": "query",
        "required": True,
        "schema": {"type": "array", "items": {"type": "string"}},
    }
    assert found["csv"] == {
        "in": "query",
        "schema": ints,
        "style": "form",
        "explode": False,
    }
    assert found["space"]["style"] == "spaceDelimited"
    assert (found["point"]["style"], found["point"]["explode"]) == ("deepObject", True)
    assert found["deeper"] == {"in": "query", "schema": {}}
    assert list(found["raw"]["content"]) == ["application/json"]
    assert found["mixed"]["schema"] == {}
    assert found["v"] == {
        "in": "query",
        "required": True,
        "schema": {"type": "string", "const": "1"},
    }
    assert found["two"]["schema"] == {"type": "array", "const": ["a", "b"]}
    assert "no" not in found and "Accept" not in found
    assert found["X-Trace"] == {
        "in": "header",
        "schema": {"type": "array", "items": {"type": "string"}},
    }
    assert "fixed headers of Api: X-Secret" in notes
    assert "find: fixed headers: X-Key" in notes
    assert "find: the fixed query value of tag is sent besides the parameter" in notes
    text = json.dumps([operation, notes])
    assert "s3cret" not in text and "k3y" not in text
    # What the definition says is what the client sends.
    request = build_request(
        Api().find,
        ["a", "b"],
        csv=[1, 2],
        space=[3, 4],
        point=Point(1, 2),
        raw=Point(1),
    )
    query = request.url.partition("?")[2]
    assert "tag=a&tag=b" in query and "csv=1%2C2" in query and "space=3%204" in query
    assert "point%5Bx%5D=1&point%5By%5D=2" in query
    assert (
        "raw=%7B%22x%22%3A1%7D" in query and "v=1" in query and "two=a&two=b" in query
    )


def test_flat_models():
    class Api(Client):
        @GET("/a")
        def find(self, filters: Query[Filters]) -> None: ...

        @GET("/b")
        def maybe(self, filters: Query[Optional[Filters]] = None) -> None: ...

    definition, _ = exported(Api)
    found = by_name(definition["paths"]["/a"]["get"])
    assert list(found) == ["text", "tag", "kinds"]
    assert found["text"]["required"] and "required" not in found["tag"]
    assert (found["tag"]["style"], found["tag"]["explode"]) == ("pipeDelimited", False)
    assert "style" not in found["kinds"]
    found = by_name(definition["paths"]["/b"]["get"])
    assert not any("required" in item for item in found.values())


def test_paths():
    class Files(Service, path="/users/{user_id}/files"):
        user_id: uuid.UUID

        @GET("/{path}")
        def get(self, path: Annotated[str, PathParam(multi=True)]) -> bytes: ...

        @PUT("/{name}", idempotency_key=True)
        def put(self, name: str, data: Body[bytes]) -> None: ...

    class Api(Client):
        files = service(Files)

        @verb("PURGE")("/x")
        def purge(self) -> None: ...

    definition, notes = exported(Api)
    ((path, item),) = definition["paths"].items()
    assert path == "/users/{user_id}/files/{path}"
    # Both have the names of the first, because it is one path in OpenAPI.
    for method in ("get", "put"):
        assert {"user_id", "path"} <= set(by_name(item[method]))
    assert by_name(item["get"])["user_id"]["schema"] == {
        "type": "string",
        "format": "uuid",
    }
    assert by_name(item["put"])["Idempotency-Key"] == {
        "in": "header",
        "schema": {"type": "string"},
    }
    assert notes == [
        "purge: OpenAPI has no operations with the method PURGE",
        "files.get: path may contain slashes, which OpenAPI cannot say",
    ]


# -- schemas ------------------------------------------------------------------


class Color(enum.Enum):
    RED = "red"
    BLUE = "blue"


@dataclass
class Cat:
    kind: Literal["cat"]
    lives: int


@dataclass
class Dog:
    kind: Literal["dog"]
    good: bool = True


@dataclass
class Page(Generic[T]):
    items: List[T]
    next: Optional["Page[T]"] = None


class Keys(TypedDict):
    a: int
    b: NotRequired[str]


def schema_of(
    tp: Any, converter: Any = None, **options: Any
) -> Tuple[Any, Any, List[str]]:
    """Return the schema of a result, the components and the notes."""

    chosen = converter or Converter()

    class Api(Client):
        converter = chosen

        @GET("/")
        def f(self) -> tp: ...

    definition, notes = exported(Api, **options)
    answer = definition["paths"]["/"]["get"]["responses"]["2XX"]
    schema = answer["content"]["application/json"].get("schema")
    return schema, definition.get("components", {}).get("schemas", {}), notes


REF = "#/components/schemas/"


@pytest.mark.parametrize(
    "tp, wanted",
    [
        (
            Dict[str, int],
            {"type": "object", "additionalProperties": {"type": "integer"}},
        ),
        (Dict[str, Any], {"type": "object"}),
        (Any, None),
        (
            Tuple[int, str],
            {
                "type": "array",
                "prefixItems": [{"type": "integer"}, {"type": "string"}],
                "minItems": 2,
                "maxItems": 2,
            },
        ),
        (Tuple[int, ...], {"type": "array", "items": {"type": "integer"}}),
        (Literal[1, 2], {"type": "integer", "enum": [1, 2]}),
        (Literal[1, "a"], {"enum": [1, "a"]}),
        (Optional[int], {"type": ["integer", "null"]}),
        (
            Optional[Literal["a"]],
            {"anyOf": [{"type": "string", "const": "a"}, {"type": "null"}]},
        ),
        (Union[int, str], {"anyOf": [{"type": "integer"}, {"type": "string"}]}),
        (
            List[Optional[bool]],
            {"type": "array", "items": {"type": ["boolean", "null"]}},
        ),
        (Decimal, {"type": ["string", "number"], "format": "decimal"}),
    ],
)
def test_simple_schemas(tp, wanted):
    if tp in (
        Decimal,
        Literal[1, 2],
        Literal[1, "a"],
        Optional[int],
        Optional[Literal["a"]],
        Union[int, str],
    ):
        # Not List[tp]: typing may return an equal one with another order.
        tp, wanted = list[tp], {"type": "array", "items": wanted}
    assert schema_of(tp)[0] == wanted


def test_enums_and_generic_models():
    schema, components, _ = schema_of(
        Union[Page[Color], Dict[str, Page[Pet]]], Converter(unions="best")
    )
    assert components["Color"] == {"type": "string", "enum": ["red", "blue"]}
    assert components["PageColor"]["properties"] == {
        "items": {"type": "array", "items": {"$ref": f"{REF}Color"}},
        "next": {"anyOf": [{"$ref": f"{REF}PageColor"}, {"type": "null"}]},
    }
    assert components["PagePet"]["properties"]["items"]["items"] == {
        "$ref": f"{REF}Pet"
    }


def test_unions_of_models():
    wanted = {
        "oneOf": [{"$ref": f"{REF}Cat"}, {"$ref": f"{REF}Dog"}],
        "discriminator": {
            "propertyName": "kind",
            "mapping": {"cat": f"{REF}Cat", "dog": f"{REF}Dog"},
        },
    }
    assert schema_of(Union[Cat, Dog])[0] == wanted
    assert schema_of(Annotated[Union[Cat, Dog], Discriminator("kind")])[0] == wanted
    assert schema_of(Optional[Union[Cat, Dog]])[0] == {
        "anyOf": [wanted, {"type": "null"}]
    }
    # Nothing tells these apart for sure, so more than one may fit.
    assert schema_of(Union[Pet, Point])[0] == {
        "anyOf": [{"$ref": f"{REF}Pet"}, {"$ref": f"{REF}Point"}]
    }


def test_two_classes_with_one_name():
    other = dataclass(type("Pet", (), {"__annotations__": {"z": int}}))
    _, components, _ = schema_of(Tuple[Pet, other])
    assert list(components) == ["Pet", "Pet2"]
    assert list(components["Pet2"]["properties"]) == ["z"]


class Money:
    def __init__(self, text: str) -> None:
        self.text = text


def test_hooks_and_given_schemas():
    converter = Converter()
    converter.register_structure_hook(Money, lambda data, tp: Money(data))
    schema, _, notes = schema_of(List[Money], converter)
    assert schema == {"type": "array", "items": {}}
    assert notes == [
        "Money has a hook in the converter, so its schema is open; "
        "give one with schemas="
    ]
    given = {Money: {"type": "string", "pattern": "EUR$"}}
    schema, components, notes = schema_of(List[Money], converter, schemas=given)
    assert schema["items"] == {"$ref": f"{REF}Money"}
    assert components == {"Money": given[Money]} and not notes


def test_other_converters():
    from wirecall.pydantic import PydanticConverter

    schema, components, notes = schema_of(Pet, PydanticConverter())
    assert (schema, components) == (None, {})
    assert notes == [
        "the converter PydanticConverter is not the default one, so schemas are open"
    ]


class Inner(pydantic.BaseModel):
    n: int = 1


class Model(pydantic.BaseModel):
    """A model."""

    name: str = pydantic.Field(alias="theName")
    inner: Optional[Inner] = None
    children: List["Model"] = []


def test_pydantic_models():
    class Api(Client):
        @GET("/")
        def get(self) -> Model: ...

        @POST("/")
        def add(self, model: Model) -> Dict[str, Inner]: ...

        @PATCH("/")
        def change(self, model: Model) -> None: ...

    definition, _ = exported(Api)
    components = definition["components"]["schemas"]
    model = components["Model"]
    assert model["properties"]["children"]["items"] == {"$ref": f"{REF}Model"}
    assert model["required"] == ["theName"]
    body = definition["paths"]["/"]["patch"]["requestBody"]["content"][
        "application/json"
    ]
    patch = body["schema"]["$ref"].removeprefix(REF)
    assert patch == "ModelPatch" and "required" not in components[patch]


def test_both_directions_differ_only_if_they_must():
    @dataclass
    class Price:
        amount: Decimal

    @dataclass
    class Order:
        price: Price
        pet: Pet

    class Api(Client):
        @POST("/")
        def add(self, order: Order) -> Order: ...

    definition, _ = exported(Api)
    components = definition["components"]["schemas"]
    # The difference inside one reaches the one around it, but not its neighbour.
    assert sorted(components) == ["Order", "OrderInput", "Pet", "Price", "PriceInput"]
    assert components["OrderInput"]["properties"] == {
        "price": {"$ref": f"{REF}PriceInput"},
        "pet": {"$ref": f"{REF}Pet"},
    }


# -- bodies -------------------------------------------------------------------


def body_of(cls: type) -> Tuple[Any, List[str]]:
    """Return the body of the only endpoint, and the notes."""
    operation, notes = only(cls)
    return operation.get("requestBody"), notes


def test_json_bodies():
    class Whole(Client):
        converter = Converter(camel_case)

        @POST("/")
        def f(self, pet: Pet) -> None: ...

    class Optional_(Client):
        @POST("/")
        def f(self, pet: Body[Optional[Pet]] = None) -> None: ...

    class Embedded(Client):
        converter = Converter(camel_case)

        @POST("/", json={"mode": Color.RED})
        def f(
            self, mode: Body[str], some_pet: Body[Pet], n: Body[Optional[int]] = None
        ) -> None: ...

    class Fixed(Client):
        @POST("/", json={"stream": True})
        def f(self) -> None: ...

    class Added(Client):
        @POST("/", json={"tag": "x"})
        def f(self, pet: Pet) -> None: ...

    ref = {"$ref": f"{REF}Pet"}
    assert body_of(Whole)[0] == {
        "required": True,
        "content": {"application/json": {"schema": ref}},
    }
    assert body_of(Optional_)[0] == {"content": {"application/json": {"schema": ref}}}
    schema = body_of(Embedded)[0]["content"]["application/json"]["schema"]
    assert schema["properties"] == {
        "mode": {"const": "red"},
        "somePet": ref,
        "n": {"type": ["integer", "null"]},
    }
    assert schema["required"] == ["mode", "somePet"]
    sent = json.loads(
        build_request(Embedded("https://x.test").f, "other", Pet("a")).content
    )
    assert sent["mode"] == "red" and set(sent) == {"mode", "somePet"}
    schema = body_of(Fixed)[0]["content"]["application/json"]["schema"]
    assert schema == {
        "type": "object",
        "properties": {"stream": {"const": True}},
        "required": ["stream"],
    }
    schema = body_of(Added)[0]["content"]["application/json"]["schema"]
    assert schema["properties"]["tag"] == {"const": "x"}
    assert schema["properties"]["name"] == {"type": "string"}
    assert schema["required"] == ["name", "tag"]


def test_raw_bodies():
    class Raw(Client):
        @POST("/")
        def f(
            self, data: Annotated[bytes, BodyParam(content_type="image/png")]
        ) -> None: ...

    class Labelled(Client):
        @POST("/", headers={"content-type": "application/vnd.x+json"})
        def f(self, pet: Pet) -> None: ...

    class InXml(Client):
        @POST("/")
        def f(self, pet: Xml[Pet]) -> Xml[Pet]: ...

    assert body_of(Raw)[0] == {"required": True, "content": {"image/png": {}}}
    assert list(body_of(Labelled)[0]["content"]) == ["application/vnd.x+json"]
    assert (
        build_request(Labelled("https://x.test").f, Pet("a")).headers["Content-Type"]
        == "application/vnd.x+json"
    )
    body, notes = body_of(InXml)
    assert body == {"required": True, "content": {"application/xml": {}}}
    assert len(notes) == 2


def test_forms():
    class Plain(Client):
        @POST("/")
        def f(
            self,
            name: Form[str],
            tags: Annotated[List[str], FormParam(style="csv")] = [],
        ) -> None: ...

    class Multipart(Client):
        @POST("/", multipart=True)
        def f(self, name: Form[str]) -> None: ...

    class Files(Client):
        @POST("/")
        def f(
            self,
            photos: File[List[bytes]],
            about: Annotated[
                Point, FormParam(style="json", content_type="application/json")
            ],
        ) -> None: ...

    class Maybe(Client):
        @POST("/")
        def f(self, name: Form[str], photo: File[Optional[bytes]] = None) -> None: ...

    urlencoded, multipart = "application/x-www-form-urlencoded", "multipart/form-data"
    body = body_of(Plain)[0]
    assert list(body["content"]) == [urlencoded]
    assert body["content"][urlencoded]["encoding"] == {
        "tags": {"style": "form", "explode": False}
    }
    assert body["content"][urlencoded]["schema"]["required"] == ["name"]
    assert list(body_of(Multipart)[0]["content"]) == [multipart]
    content = body_of(Files)[0]["content"][multipart]
    assert content["schema"]["properties"]["photos"]["type"] == "array"
    assert content["encoding"] == {"about": {"contentType": "application/json"}}
    content = body_of(Maybe)[0]["content"]
    assert list(content) == [urlencoded, multipart]
    assert list(content[urlencoded]["schema"]["properties"]) == ["name"]


# -- responses ----------------------------------------------------------------


@dataclass
class Failure:
    code: int


def test_results():
    class Api(Client):
        base_url = "https://x.test"
        error_models = {404: Failure, "4XX": Failure, "default": Pet}

        @GET("/none", error_models={"4XX": Pet})
        def none(self) -> None: ...

        @GET("/headers")
        def headers_(self) -> Headers: ...

        @GET("/with")
        def with_(self) -> WithResponse[Pet]: ...

        @GET("/raw")
        def raw(self) -> Response: ...

        @GET("/lines")
        def lines(self) -> Stream[Pet]: ...

        @GET("/events")
        def events(self) -> Stream[Event[Pet]]: ...

        @GET("/pages", pagination=LinkPages())
        def pages(self) -> Paginated[Pet]: ...

        @HEAD("/head")
        def head(self) -> Headers: ...

        @GET("/generator")
        def generator(
            self, *, request: Request = INJECTED
        ) -> Generator[Request, Response, Pet]:
            response = yield request
            return response.parse(Pet)

    definition, notes = exported(Api)

    def content(path: str, method: str = "get") -> Any:
        return definition["paths"][path][method]["responses"]["2XX"].get("content")

    assert content("/none") is None and content("/headers") is None
    assert content("/head", "head") is None and content("/generator") is None
    assert content("/with") == {"application/json": {"schema": {"$ref": f"{REF}Pet"}}}
    assert content("/raw") == {"*/*": {}}
    assert content("/lines") == {"application/x-ndjson": {}}
    assert content("/events") == {"text/event-stream": {}}
    assert content("/pages") == {"application/json": {}}
    assert len(notes) == 5
    # The model of the endpoint for 4XX comes before that of the client for 404.
    answers = definition["paths"]["/none"]["get"]["responses"]
    assert list(answers) == ["2XX", "4XX", "default"]
    assert answers["4XX"]["content"]["application/json"]["schema"] == {
        "$ref": f"{REF}Pet"
    }
    answers = definition["paths"]["/raw"]["get"]["responses"]
    assert list(answers) == ["2XX", "404", "4XX", "default"]


def test_examples():
    class Api(Client):
        @POST(
            "/", examples={201: {"name": "Rex"}, 409: MockResponse(409, content=b"no")}
        )
        def f(self) -> Pet: ...

    operation, notes = only(Api)
    assert list(operation["responses"]) == ["201"]
    content = operation["responses"]["201"]["content"]["application/json"]
    assert content["examples"] == {"example": {"value": {"name": "Rex"}}}
    assert notes == ["f: the example of 409 is not JSON"]


def test_two_endpoints_for_one_request():
    class Api(Client):
        @GET("/{a}")
        def whole(self, a: int) -> Pet: ...

        @GET("/{b}")
        def lines(self, b: int) -> Stream[Pet]: ...

        @GET("/{c}")
        def other(self, c: int) -> Point: ...

    operation, notes = only(Api)
    assert operation["operationId"] == "whole"
    assert list(operation["responses"]["2XX"]["content"]) == [
        "application/json",
        "application/x-ndjson",
    ]
    assert notes == [
        "lines: the content of the answer is not described",
        "lines: described together with whole",
        "other: left out, because whole has GET /{a} already",
    ]


def test_endpoints_that_differ_in_a_fixed_value(tmp_path):
    class Api(Client):
        @POST("/chat", json={"stream": False})
        def chat(self, name: Body[str], to: Body[str]) -> Pet: ...

        @POST("/chat", json={"stream": True})
        def chat_stream(self, name: Body[str], to: Body[str]) -> Stream[Event[Pet]]: ...

        @GET("/chat", query={"stream": "false"})
        def read(self) -> Pet: ...

        @GET("/chat", query={"stream": "true"})
        def read_stream(self) -> Stream[Event[Pet]]: ...

    definition, notes = exported(Api)
    item = definition["paths"]["/chat"]
    schema = item["post"]["requestBody"]["content"]["application/json"]["schema"]
    assert schema["properties"]["stream"] == {"type": "boolean"}
    assert "stream" in schema["required"]
    assert by_name(item["get"])["stream"]["schema"] == {"type": "boolean"}
    for operation in item.values():
        assert list(operation["responses"]["2XX"]["content"]) == [
            "application/json",
            "text/event-stream",
        ]
    assert [note for note in notes if "described together" in note] == [
        "chat_stream: described together with chat",
        "read_stream: described together with read",
    ]
    # The generator makes the four methods again.
    (tmp_path / "api.json").write_text(json.dumps(definition), "utf-8")
    assert generate(tmp_path / "api.json", tmp_path / "made").endpoints == 4


def test_fixed_values_that_are_not_booleans():
    class Api(Client):
        @GET("/", query={"as": "json"})
        def one(self) -> Pet: ...

        @GET("/", query={"as": "lines"})
        def two(self) -> Stream[Pet]: ...

        @GET("/", query={"as": "true"})
        def three(self) -> bytes: ...

        @GET("/", query={"as": "again"})
        def same_answer(self) -> Point: ...

        @GET("/", query={"as": "json", "more": "1"})
        def another_key(self) -> str: ...

    operation, notes = only(Api)
    schema = by_name(operation)["as"]["schema"]
    assert schema == {"type": "string", "enum": ["json", "lines", "true"]}
    assert len(operation["responses"]["2XX"]["content"]) == 3
    assert [note for note in notes if "left out" in note] == [
        "same_answer: left out, because one has GET / already",
        "another_key: left out, because one has GET / already",
    ]


def test_joined_answers_with_an_exact_status():
    class Api(Client):
        @GET("/", query={"as": "a"}, examples={200: {"name": "Rex"}})
        def one(self) -> Pet: ...

        @GET("/", query={"as": "b"})
        def two(self) -> Stream[Event[Pet]]: ...

        @GET("/", query={"as": "c"})
        def another_model(self) -> Point: ...

        @GET("/", query={"as": "d"})
        def same_model(self) -> Pet: ...

    operation, notes = only(Api)
    assert by_name(operation)["as"]["schema"]["enum"] == ["a", "b", "d"]
    assert list(operation["responses"]) == ["200"]
    content = operation["responses"]["200"]["content"]
    assert list(content) == ["application/json", "text/event-stream"]
    assert content["application/json"]["examples"]
    assert "another_model: left out, because one has GET / already" in notes

    class Turned(Client):
        @GET("/", query={"as": "b"})
        def two(self) -> Stream[Event[Pet]]: ...

        @GET("/", query={"as": "a"}, examples={200: {"name": "Rex"}})
        def one(self) -> Pet: ...

    answers = only(Turned)[0]["responses"]
    assert list(answers) == ["200"] and len(answers["200"]["content"]) == 2


def test_an_answer_without_a_body_is_not_joined_with_one():
    class Api(Client):
        @POST("/", json={"wait": False})
        def start(self) -> None: ...

        @POST("/", json={"wait": True})
        def run(self) -> Pet: ...

    operation, notes = only(Api)
    assert "content" not in operation["responses"]["2XX"]
    assert notes == ["run: left out, because start has POST / already"]


def test_one_fixed_boolean_written_in_two_ways():
    class Api(Client):
        @POST("/")
        def one(self, to: Body[str], stream: Body[Literal[True]]) -> Stream[Pet]: ...

        @POST("/", json={"stream": True})
        def two(
            self, to: Annotated[str, BodyParam(embed=True)]
        ) -> Stream[Event[Pet]]: ...

    operation, _ = only(Api)
    assert len(operation["responses"]["2XX"]["content"]) == 2
    schema = operation["requestBody"]["content"]["application/json"]["schema"]
    assert schema["properties"]["stream"] == {"type": "boolean", "const": True}


def test_two_differences_are_not_joined():
    class Api(Client):
        @POST("/", json={"a": 1, "b": 1})
        def one(self) -> Pet: ...

        @POST("/", json={"a": 2, "b": 2})
        def two(self) -> Stream[Pet]: ...

    operation, notes = only(Api)
    assert list(operation["responses"]["2XX"]["content"]) == ["application/json"]
    assert "two: left out, because one has POST / already" in notes


def test_async_clients():
    class Api(AsyncClient):
        @GET("/a")
        async def one(self) -> Pet: ...

        @GET("/b")
        def many(self) -> AsyncStream[Pet]: ...

    definition, _ = exported(Api)
    assert set(definition["paths"]) == {"/a", "/b"}


# -- the whole ----------------------------------------------------------------


def load(name: str) -> Any:
    """Import an example, which may import another one."""
    spec = importlib.util.spec_from_file_location(
        f"export_{name}", ROOT / "examples" / f"{name}.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_round_trip(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "examples"))
    first, notes = exported(load("petstore").PetStore)
    assert (
        exported(load("async_petstore").AsyncPetStore)[0]["paths"].keys()
        == first["paths"].keys()
    )
    (tmp_path / "api.json").write_text(json.dumps(first))
    made = generate(tmp_path / "api.json", tmp_path / "shop")
    assert made.endpoints == 19
    monkey = importlib.util.spec_from_file_location(
        "exported_shop",
        tmp_path / "shop" / "__init__.py",
        submodule_search_locations=[str(tmp_path / "shop")],
    )
    assert monkey is not None and monkey.loader is not None
    sys.modules["exported_shop"] = importlib.util.module_from_spec(monkey)
    module = importlib.import_module("exported_shop.client")
    (cls,) = [
        v
        for v in vars(module).values()
        if isinstance(v, type) and issubclass(v, Client) and v is not Client
    ]
    second, _ = exported(cls)
    assert second["paths"].keys() == first["paths"].keys()
    for path, item in first["paths"].items():
        assert item.keys() == second["paths"][path].keys()
        for method in item:
            assert (
                by_name(item[method]).keys()
                == by_name(second["paths"][path][method]).keys()
            )
    ours, theirs = first["components"]["schemas"], second["components"]["schemas"]
    assert ours.keys() == theirs.keys()
    for name in ours:
        assert ours[name]["properties"].keys() == theirs[name]["properties"].keys()
        assert ours[name].get("required") == theirs[name].get("required")


def test_the_command(tmp_path, monkeypatch, capsys):
    (tmp_path / "shop_to_export.py").write_text(
        "from wirecall import *\nclass Shop(Client):\n"
        "    @GET('/')\n    def f(self) -> bytes: ...\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", list(sys.path))
    arguments = ["export", "shop_to_export:Shop", "-o", "api.json"]
    assert main([*arguments, "--check"]) == 1
    assert not Path("api.json").exists()
    assert main([*arguments, "--title", "Ñ"]) == 0
    assert json.loads(Path("api.json").read_text("utf-8"))["info"]["title"] == "Ñ"
    assert main([*arguments, "--title", "Ñ", "--check"]) == 0
    # A failure leaves the old file.
    before = Path("api.json").read_bytes()
    assert main([*arguments, "--title", "\udce9"]) == 2
    assert Path("api.json").read_bytes() == before
    assert [item.name for item in tmp_path.glob("*.tmp")] == []
    assert main([*arguments, "--check"]) == 1
    capsys.readouterr()
    for wrong, message in (
        ("shop_to_export", "module:Class"),
        ("shop_to_export:Nope", "has no Nope"),
        ("nowhere_at_all:Shop", "cannot import nowhere_at_all"),
        ("shop_to_export:GET", "needs a client class"),
    ):
        assert main(["export", wrong, "-o", "api.json"]) == 2
        assert message in capsys.readouterr().err


def test_a_password_in_the_url_stays_out():
    definition, notes = exported(client(base_url="https://" + "user:pw" + "@x.test/v1"))
    assert definition["servers"] == [{"url": "https://x.test/v1"}]
    assert "pw" not in json.dumps([definition, notes])
    assert notes == ["the credentials in base_url are left out"]


def test_the_server_of_an_endpoint_as_the_client_uses_it():
    class Shop(Client):
        base_url = "https://x.test"

        @GET("/", base_url="https://upload.test")
        def f(self) -> None: ...

    class Test(Shop):
        base_url = "https://dev.test"

    assert only(Shop)[0]["servers"] == [{"url": "https://upload.test"}]
    assert "servers" not in only(Test)[0]
    for cls, host in ((Shop, "upload"), (Test, "dev")):
        assert build_request(cls().f).url == f"https://{host}.test/"


def test_a_removed_content_type():
    class Api(Client):
        base_url = "https://x.test"
        headers = {"Content-Type": "application/vnd.x+json"}

        @POST("/a")
        def kept(self, pet: Pet) -> None: ...

        @POST("/b", headers={"content-type": None})
        def removed(self, pet: Pet) -> None: ...

    paths = exported(Api)[0]["paths"]
    api = Api()
    for path, method in (("/a", api.kept), ("/b", api.removed)):
        (media,) = paths[path]["post"]["requestBody"]["content"]
        assert build_request(method, Pet("a")).headers["Content-Type"] == media


def test_values_that_a_definition_cannot_hold():
    class Api(Client):
        @GET(
            "/a",
            examples={200: {"x": float("nan")}, 201: {"x": 1}},
            query={"q": {"a", "b"}},
        )
        def number(self) -> Any: ...

        @POST("/b", json={"tags": {"a", "b"}, "n": 1})
        def order(self) -> None: ...

    definition, notes = exported(Api)
    answers = definition["paths"]["/a"]["get"]["responses"]
    assert "examples" not in answers["200"]["content"]["application/json"]
    assert "examples" in answers["201"]["content"]["application/json"]
    content = definition["paths"]["/b"]["post"]["requestBody"]["content"]
    assert content["application/json"]["schema"]["properties"] == {
        "tags": {},
        "n": {"const": 1},
    }
    assert notes == [
        "number: the fixed value of q has no order, so it is left out",
        "number: the example of 200 is not JSON",
        "order: the fixed value of tags has no order, so it is left out",
    ]


def test_a_form_with_only_a_style_that_openapi_lacks():
    class Api(Client):
        @POST("/")
        def f(self, point: Annotated[Point, FormParam(style="deep")]) -> None: ...

    body, notes = body_of(Api)
    assert body["content"] == {
        "application/x-www-form-urlencoded": {
            "schema": {"type": "object", "properties": {}}
        }
    }
    assert notes == ["f: OpenAPI has no style for point, sent as 'deep'"]


def test_tags_that_do_not_tell_models_apart():
    @dataclass
    class A:
        kind: Union[Literal["a"], str]

    @dataclass
    class B:
        kind: Union[Literal["b"], str]

    schema, _, _ = schema_of(Union[A, B])
    assert schema == {"anyOf": [{"$ref": f"{REF}A"}, {"$ref": f"{REF}B"}]}


def test_a_converter_that_reads_numbers_from_texts():
    notes = schema_of(List[int], Converter(coerce=True))[2]
    assert len(notes) == 1 and "coerce=True" in notes[0]


class ToolSchema(pydantic.BaseModel):
    type: str
    properties: Dict[str, Any]
    required: List[str]
    default: Optional[Inner] = None


class First(pydantic.BaseModel):
    inner: Inner


class Second(pydantic.BaseModel):
    inner: Inner
    tool: ToolSchema


def test_pydantic_fields_named_like_keywords():
    class Api(Client):
        @PATCH("/")
        def f(self, tool: ToolSchema) -> ToolSchema: ...

    components = exported(Api)[0]["components"]["schemas"]
    names = ["type", "properties", "required", "default"]
    for name in ("ToolSchema", "ToolSchemaPatch"):
        assert list(components[name]["properties"]) == names
        assert components[name]["properties"]["required"]["type"] == "array"
    assert components["ToolSchema"]["required"] == names[:3]


def test_a_pydantic_model_inside_others_goes_in_once():
    _, components, _ = schema_of(Tuple[Inner, First, Second, ToolSchema])
    assert sorted(components) == ["First", "Inner", "Second", "ToolSchema"]
    # Another class with the same name is not the same.
    other = pydantic.create_model("Inner", z=(int, ...))
    _, components, _ = schema_of(Tuple[First, other])
    assert sorted(components) == ["First", "Inner", "Inner2"]


def test_an_error_example_keeps_the_model():
    class Api(Client):
        @GET(
            "/",
            error_models={"4XX": Failure, "default": Pet},
            examples={404: {"code": 1}, 500: {}},
        )
        def f(self) -> None: ...

    answers = only(Api)[0]["responses"]
    for status, name in ("404", "Failure"), ("500", "Pet"):
        content = answers[status]["content"]["application/json"]
        assert content["schema"] == {"$ref": f"{REF}{name}"} and content["examples"]
    assert "examples" not in answers["4XX"]["content"]["application/json"]


def test_inherited_headers_of_a_service_are_noted():
    class Versioned(Service):
        headers = {"X-Api-Version": "2"}

    class Pets(Versioned, path="/pets"):
        @GET("/")
        def f(self) -> None: ...

    assert exported(client(pets=service(Pets)))[1] == [
        "fixed headers of Pets: X-Api-Version"
    ]


def test_missing_types():
    class Files(Service, path="/users/{user_id}"):
        user_id: "Missing"  # type: ignore[name-defined]  # noqa: F821

        @GET("/")
        def f(self) -> None: ...

    @dataclass
    class Hole:
        x: "Missing"  # type: ignore[name-defined]  # noqa: F821

    class Api(Client):
        @GET("/")
        def f(self) -> Hole: ...

    for cls in (client(files=service(Files)), Api):
        with pytest.raises(TypeError, match="Missing"):
            export(cls)


def test_hooks_for_sending_only():
    class Weight(Money): ...

    chosen = Converter()
    chosen.register_unstructure_hook(Money, lambda m: m.text)
    chosen.register_unstructure_hook(Color, lambda c: c.name)

    class Api(Client):
        converter = chosen

        @POST("/")
        def f(self, body: Body[Union[Money, Weight]], color: Color) -> List[Color]: ...

    given = {Money: {"type": "string"}, Weight: {"type": "string", "pattern": "kg$"}}
    definition, _ = exported(Api, schemas=given)
    operation = definition["paths"]["/"]["post"]
    body = operation["requestBody"]["content"]["application/json"]["schema"]
    assert body == {"anyOf": [{"$ref": f"{REF}Money"}, {"$ref": f"{REF}Weight"}]}
    assert definition["components"]["schemas"]["Color"]["enum"] == ["red", "blue"]


def test_a_key_that_can_be_unset():
    class Change(TypedDict):
        name: str
        tag: Union[str, Unset]

    class Api(Client):
        base_url = "https://x.test"

        @POST("/")
        def f(self, change: Body[Change]) -> Change: ...

    components = exported(Api)[0]["components"]["schemas"]
    assert components["ChangeInput"]["required"] == ["name"]
    assert components["Change"]["required"] == ["name", "tag"]
    assert (
        build_request(Api().f, {"name": "a", "tag": UNSET}).content == b'{"name":"a"}'
    )


def test_the_media_type_on_another_server():
    class Api(Client):
        base_url = "https://x.test"
        headers = {"Content-Type": "application/vnd.x+json"}

        @POST("/", base_url="https://other.test", auth=None)
        def f(self, pet: Pet) -> None: ...

    (media,) = body_of(Api)[0]["content"]
    assert (
        build_request(Api().f, Pet("a")).headers["Content-Type"]
        == media
        == "application/json"
    )


def test_the_url_is_the_one_that_is_called():
    class Api(Client):
        base_url = "https://x.test/v1/"

        @GET("/a")
        def slash(self) -> None: ...

        @GET("/b", base_url="https://y.test/up/")
        def other(self) -> None: ...

        @POST("")
        def itself(self) -> None: ...

        @POST("", base_url="https://y.test/graphql")
        def query(self) -> None: ...

    definition, _ = exported(Api)
    top = definition["servers"][0]["url"]
    urls = {
        operation["operationId"]: operation.get("servers", [{"url": top}])[0]["url"]
        + path
        for path, item in definition["paths"].items()
        for operation in item.values()
    }
    api = Api()
    assert len(urls) == 4
    for name, url in urls.items():
        assert build_request(getattr(api, name)).url == url


def test_errors_as_text():
    class Api(Client):
        error_models = {400: bytes, "default": str}

        @GET("/")
        def f(self) -> None: ...

    answers = only(Api)[0]["responses"]
    assert [list(answers[s]["content"].values()) for s in ("400", "default")] == [
        [{}],
        [{}],
    ]
    assert "application/json" not in json.dumps(answers)


def test_answers_without_a_body():
    class Api(Client):
        @PUT(
            "/",
            examples={
                200: {"name": "Rex"},
                204: MockResponse(204),
                409: MockResponse(409),
            },
        )
        def f(self) -> Optional[Pet]: ...

    operation, notes = only(Api)
    assert "content" in operation["responses"]["200"]
    assert operation["responses"]["204"] == {"description": "No Content"}
    assert operation["responses"]["409"] == {"description": "Conflict"}
    assert not notes


def test_the_media_type_as_a_parameter():
    Kind = Literal["image/png", "image/gif"]

    class Api(Client):
        @PUT("/a")
        def any(self, data: Body[bytes], content_type: Header[str]) -> None: ...

        @PUT("/b")
        def some(
            self, data: Body[bytes], content_type: Header[Optional[Kind]] = None
        ) -> None: ...

    paths = exported(Api)[0]["paths"]
    assert list(paths["/a"]["put"]["requestBody"]["content"]) == ["*/*"]
    assert list(paths["/b"]["put"]["requestBody"]["content"]) == [
        "application/octet-stream",
        "image/png",
        "image/gif",
    ]


def test_a_fixed_accept_header():
    class Api(Client):
        headers = {"Accept": "application/vnd.api+json, */*;q=0.1"}

        @GET("/", examples={200: {"name": "Rex"}})
        def f(self) -> Pet: ...

    content = only(Api)[0]["responses"]["200"]["content"]
    assert list(content) == ["application/vnd.api+json"]
    assert set(content["application/vnd.api+json"]) == {"schema", "examples"}


def test_missing_types_in_error_models():
    @dataclass
    class Hole:
        x: "Missing"  # type: ignore[name-defined]  # noqa: F821

    class Api(Client):
        error_models = {"default": Hole}

        @GET("/")
        def f(self) -> None: ...

    with pytest.raises(TypeError, match="Missing"):
        export(Api)


def test_a_given_schema_that_is_a_reference():
    class Api(Client):
        @POST("/", json={"currency": "EUR"})
        def pay(self, pet: Pet) -> None: ...

    outside = {"$ref": "https://x.test/pet.json"}
    body, notes = (
        only(Api, schemas={Pet: outside})[0]["requestBody"],
        exported(Api, schemas={Pet: outside})[1],
    )
    schema = body["content"]["application/json"]["schema"]
    assert schema["properties"] == {"currency": {"const": "EUR"}}
    assert len(notes) == 1


def test_a_body_of_bytes_or_a_model():
    class Api(Client):
        @POST("/")
        def f(self, data: Body[Union[bytes, Pet]]) -> None: ...

    assert body_of(Api)[0]["content"] == {
        "application/json": {"schema": {"$ref": f"{REF}Pet"}},
        "application/octet-stream": {},
    }


class Endless(pydantic.BaseModel):
    top: float = float("inf")


class SentA(pydantic.BaseModel):
    kind: Literal["a"] = pydantic.Field(serialization_alias="type")


class SentB(pydantic.BaseModel):
    kind: Literal["b"] = pydantic.Field(serialization_alias="type")


def test_pydantic_details():
    _, components, notes = schema_of(Endless)
    assert "default" not in components["Endless"]["properties"]["top"]
    assert notes == ["a default of Endless is not JSON, so it is left out"]

    class Api(Client):
        @POST("/")
        def f(self, body: Body[Union[SentA, SentB]]) -> Union[SentA, SentB]: ...

    definition, _ = exported(Api)
    operation = definition["paths"]["/"]["post"]
    assert "anyOf" in operation["requestBody"]["content"]["application/json"]["schema"]
    answer = operation["responses"]["2XX"]["content"]["application/json"]["schema"]
    assert answer["discriminator"]["propertyName"] == "kind"


def test_a_set_inside_a_fixed_model():
    @dataclass
    class Tags:
        tags: Any

    class Api(Client):
        @POST("/", json={"filter": Tags({"a", "b"})})
        def f(self) -> None: ...

    body, notes = body_of(Api)
    assert body["content"]["application/json"]["schema"]["properties"] == {"filter": {}}
    assert len(notes) == 1


def test_two_form_fields_with_one_name():
    class Api(Client):
        @POST("/")
        def f(
            self,
            first: Annotated[str, FormParam(name="tag")],
            second: Annotated[str, FormParam(name="tag")],
        ) -> None: ...

    body, notes = body_of(Api)
    (media,) = body["content"].values()
    assert media["schema"]["required"] == ["tag"]
    assert notes == ["f: tag is sent by two parameters"]


def test_examples_with_their_own_media_type():
    problem = {"Content-Type": "application/problem+json"}

    class Api(Client):
        error_models = {"4XX": Failure}

        @GET(
            "/",
            examples={
                409: MockResponse(409, json={"code": 1}, headers=problem),
                410: MockResponse(410, content=b'{"code": 2}', headers=problem),
            },
        )
        def f(self) -> None: ...

    operation, notes = only(Api)
    for status, code in ("409", 1), ("410", 2):
        media = operation["responses"][status]["content"]["application/problem+json"]
        assert media["schema"] == {"$ref": f"{REF}Failure"}
        assert media["examples"]["example"]["value"] == {"code": code}
    assert not notes


class Tagged(pydantic.BaseModel):
    tags: Set[str] = {"a", "b", "c", "d"}


def test_the_default_of_a_set_has_one_order():
    _, components, _ = schema_of(Tagged)
    assert components["Tagged"]["properties"]["tags"]["default"] == ["a", "b", "c", "d"]


def test_fixed_values_that_may_be_secret():
    class Api(Client):
        @POST("/", query={"api_key": "s3cret"}, json={"token": "s3cret", "n": 1})
        def f(self) -> None: ...

    operation, notes = only(Api)
    assert "s3cret" not in json.dumps([operation, notes])
    assert by_name(operation)["api_key"]["required"] is True
    assert len(notes) == 2


def test_the_media_type_of_a_form():
    class Api(Client):
        base_url = "https://x.test"

        @POST(
            "/",
            headers={
                "Content-Type": "application/x-www-form-urlencoded; charset=utf-8"
            },
        )
        def f(self, name: Form[str]) -> None: ...

    (media,) = body_of(Api)[0]["content"]
    assert build_request(Api().f, "a").headers["Content-Type"] == media


def test_tags_that_overlap():
    @dataclass
    class A:
        kind: Literal["a", "b"]

    @dataclass
    class B:
        kind: Literal["b", "c"]

    schema, _, _ = schema_of(Annotated[Union[A, B], Discriminator("kind")])
    assert schema == {"anyOf": [{"$ref": f"{REF}A"}, {"$ref": f"{REF}B"}]}


@dataclass
class Spot:
    """A place."""

    x: int
    color: Optional[Color] = None
    note: Optional[str] = None


class Car(pydantic.BaseModel):
    color: Color
    spot: Spot


def test_a_class_used_directly_and_inside_a_pydantic_model():
    class Api(Client):
        @GET("/")
        def find(self, color: Color) -> Tuple[Spot, Car]: ...

        @POST("/")
        def add(self, car: Car, dry: Query[Optional[Color]] = None) -> Car: ...

    components = exported(Api)[0]["components"]["schemas"]
    assert sorted(components) == ["Car", "Color", "Spot"]
    assert "x-wirecall" not in json.dumps(components)
    # A schema that is given counts inside too.
    given = {Color: {"type": "string", "description": "Any."}}
    components = exported(Api, schemas=given)[0]["components"]["schemas"]
    assert components["Color"] == given[Color]


def test_two_classes_with_one_name_inside_pydantic_models():
    def model(tp: Any) -> Any:
        inner = pydantic.create_model("Part", z=(tp, ...))
        return pydantic.create_model(f"With{tp.__name__}", part=(inner, ...))

    _, components, _ = schema_of(Tuple[model(int), model(str)])
    assert sorted(components) == ["Part", "Part2", "Withint", "Withstr"]


class OwnSchema(pydantic.BaseModel):
    @classmethod
    def model_json_schema(cls, mode="validation", ref_template=""):  # type: ignore
        return {"type": "object", "x-own": True}


@dataclass
class Described:
    n: Annotated[int, pydantic.Field(description="How many.")] = 5


class Around(pydantic.BaseModel):
    inner: Described


def test_models_that_describe_themselves():
    _, components, notes = schema_of(OwnSchema)
    assert components == {"OwnSchema": {"type": "object", "x-own": True}}
    assert not notes


def test_the_order_of_the_endpoints_does_not_matter():
    for tp in (Tuple[Described, Around], Tuple[Around, Described]):
        _, components, _ = schema_of(tp)
        assert components["Described"]["properties"]["n"]["description"] == "How many."


def test_a_given_schema_inside_a_pydantic_model_stays_as_it_is():
    class Api(Client):
        @PATCH("/")
        def f(self, around: Around) -> None: ...

    given = {
        "type": "object",
        "required": ["n"],
        "x": {"$ref": "https://x.test/Around"},
    }
    components = exported(Api, schemas={Described: given})[0]["components"]["schemas"]
    assert components["Described"] == given and "DescribedPatch" not in components


def test_a_query_field_that_can_be_null_is_not_required():
    @dataclass
    class Needed:
        status: Optional[str]
        n: int

    class Api(Client):
        @GET("/")
        def f(self, needed: Query[Needed]) -> None: ...

    found = by_name(only(Api)[0])
    assert "required" not in found["status"] and found["n"]["required"] is True


ORDER_SCHEMA = {
    "type": "object",
    "properties": {"money": {"$ref": "#/$defs/Money"}},
    "$defs": {"Money": {"type": "string"}},
}


class Constant(pydantic.BaseModel):
    @classmethod
    def model_json_schema(cls, mode="validation", ref_template=""):  # type: ignore
        return ORDER_SCHEMA


class Team(pydantic.BaseModel):
    inner: Described

    @classmethod
    def model_json_schema(cls, **options: Any) -> Any:
        return {**super().model_json_schema(**options), "x-team": "shop"}


def test_more_models_that_describe_themselves():
    class Api(Client):
        @POST("/")
        def f(self, body: Constant) -> Constant: ...

    for _ in range(2):
        components = exported(Api)[0]["components"]["schemas"]
        assert sorted(components) == ["Constant", "Money"]
    assert "$defs" in ORDER_SCHEMA
    given = {Described: {"type": "object", "x": 1}}
    _, components, _ = schema_of(Tuple[Team, Described], schemas=given)
    assert components["Described"] == given[Described] and len(components) == 2
    assert components["Team"]["x-team"] == "shop"


def test_query_fields_whose_schema_allows_null():
    @dataclass
    class Find:
        kind: Literal["a", None]
        any: Any
        n: int

    class Api(Client):
        @GET("/")
        def f(self, find: Query[Find]) -> None: ...

    found = by_name(only(Api)[0])
    assert [name for name, item in found.items() if "required" in item] == ["n"]
    given = {"type": "object", "properties": {"q": True}, "required": ["q"]}
    found = by_name(only(Api, schemas={Find: given})[0])
    assert found == {"q": {"in": "query", "schema": True}}
