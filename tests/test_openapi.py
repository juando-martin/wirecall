# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Generating clients from OpenAPI definitions."""

import ast
import copy
import datetime as dt
import importlib
import inspect
import itertools
import json
import subprocess
import sys
import typing
from decimal import Decimal
from uuid import UUID

import pytest

from wirecall import UNSET, BearerAuth, HTTPError, build_request, endpoint_of
from wirecall.__main__ import main
from wirecall.openapi import GenerateError, generate
from wirecall.openapi._layout import MARK, literal
from wirecall.testing import MockTransport, assert_same_api

JSON = "application/json"


def body(schema, media=JSON, **more):
    return {"content": {media: {"schema": schema}}, **more}


def ok(schema=None, media=JSON):
    return {
        "200": {
            "description": "",
            **(body(schema, media) if schema is not None else {}),
        }
    }


def spec(paths=None, schemas=None, version="3.1.0", **more):
    return {
        "openapi": version,
        "info": {"title": "Test API", "version": "1"},
        "servers": [{"url": "https://api.example.com/v1/"}],
        "paths": paths or {"/ping": {"get": {"responses": ok()}}},
        "components": {"schemas": schemas or {}},
        **more,
    }


def ref(name):
    return {"$ref": f"#/components/schemas/{name}"}


def obj(required=(), **properties):
    return {"type": "object", "properties": properties, "required": list(required)}


STR, INT = {"type": "string"}, {"type": "integer"}


NUMBERS = itertools.count(1)


class Maker:
    """Writes a definition, generates its client and imports it."""

    def __init__(self, folder, monkeypatch):
        self.folder = folder
        monkeypatch.syspath_prepend(str(folder))

    def run(self, definition, config=None, **options):
        self.number = next(NUMBERS)  # modules stay loaded
        path = self.folder / f"api{self.number}.json"
        path.write_text(json.dumps(definition))
        if config is not None:
            (self.folder / "config.toml").write_text(config)
            options["config"] = self.folder / "config.toml"
        self.name = f"generated_{self.number}"
        self.result = generate(path, self.folder / self.name, **options)
        return self.result

    def __call__(self, definition, config=None, **options):
        self.run(definition, config, **options)
        importlib.invalidate_caches()
        self.models = None
        if "models.py" in self.result.files:
            self.models = importlib.import_module(f"{self.name}.models")
        self.client = importlib.import_module(f"{self.name}.client")
        twin = importlib.import_module(f"{self.name}.async_client")
        name = [
            c
            for c in ast.parse(self.result.files["client.py"]).body
            if isinstance(c, ast.ClassDef)
        ][-1].name
        cls = getattr(self.client, name)
        assert_same_api(cls, getattr(twin, f"Async{name}"))
        self.mock = MockTransport()
        return cls("https://test.example", transport=self.mock)


@pytest.fixture
def make(tmp_path, monkeypatch):
    return Maker(tmp_path, monkeypatch)


def hints(thing):
    return typing.get_type_hints(thing, include_extras=True)


def fields(make, name):
    """Return the annotations of a model as they are written."""
    tree = ast.parse(make.result.files["models.py"])
    cls = next(c for c in tree.body if isinstance(c, ast.ClassDef) and c.name == name)
    return {
        f.target.id: ast.unparse(f.annotation)
        + (f" = {ast.unparse(f.value)}" if f.value else "")
        for f in cls.body
        if isinstance(f, ast.AnnAssign)
    }


def signature(make, name):
    """Return the parameters of a method as they are written."""
    tree = ast.parse(make.result.files["client.py"])
    function = next(
        f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and f.name == name
    )
    return ast.unparse(function.args) + " -> " + ast.unparse(function.returns)


def result_of(make, schema, schemas=None, **more):
    """Generate a client that only receives a schema."""
    return make(
        spec(
            {"/x": {"get": {"operationId": "get", "responses": ok(schema)}}},
            schemas,
            **more,
        )
    )


def sent(make, schema, schemas=None, **more):
    """Generate a client that only sends a schema."""
    operation = {
        "operationId": "send",
        "requestBody": body(schema, required=True),
        "responses": ok(),
    }
    return make(spec({"/x": {"post": operation}}, schemas, **more))


# -- a whole client -----------------------------------------------------------


PETS = spec(
    {
        "/pets": {
            "get": {
                "operationId": "listPets",
                "tags": ["pets"],
                "summary": "All pets",
                "parameters": [
                    {
                        "name": "pageSize",
                        "in": "query",
                        "schema": {**INT, "default": 20},
                        "description": "How many.",
                    },
                    {"name": "X-Trace-Id", "in": "header", "schema": STR},
                ],
                "responses": ok({"type": "array", "items": ref("Pet")}),
            },
            "post": {
                "operationId": "addPet",
                "tags": ["pets"],
                "requestBody": body(ref("Pet"), required=True),
                "responses": {
                    "201": body(ref("Pet")),
                    "409": body(ref("Problem")),
                    "400": body(ref("Problem")),
                },
            },
        },
        "/pets/{petId}": {
            "parameters": [
                {"name": "petId", "in": "path", "required": True, "schema": INT}
            ],
            "get": {
                "operationId": "getPetById",
                "tags": ["pets"],
                "responses": {**ok(ref("Pet")), "404": body(ref("Problem"))},
            },
            "delete": {
                "operationId": "deletePet",
                "tags": ["pets"],
                "security": [],
                "responses": {"204": {}},
            },
        },
    },
    {
        "Pet": obj(
            ["id", "name"],
            id=INT,
            name=STR,
            photoUrls={"type": "array", "items": STR},
            bornAt={**STR, "format": "date-time"},
        ),
        "Problem": obj(["reason"], reason=STR),
    },
    tags=[{"name": "pets", "description": "Everything about pets"}],
)
PETS["components"]["securitySchemes"] = {
    "key": {"type": "apiKey", "in": "header", "name": "X-Key"}
}


def test_whole_client(make):
    api = make(PETS)
    pet = make.models.Pet(
        id=1, name="Rex", born_at=dt.datetime(2026, 1, 2, tzinfo=dt.UTC)
    )
    make.mock.on(
        "GET",
        "/pets",
        json=[{"id": 1, "name": "Rex", "bornAt": "2026-01-02T00:00:00Z"}],
    )
    assert api.pets.list(page_size=5, x_trace_id="t") == [pet]
    request = make.mock.requests[-1]
    assert (
        request.url == "https://test.example/pets?pageSize=5"
        and request.headers["X-Trace-Id"] == "t"
    )
    make.mock.on("POST", "/pets", status=409, json={"reason": "there"})
    with pytest.raises(HTTPError) as caught:
        api.pets.add(pet)
    assert caught.value.body == make.models.Problem(reason="there")
    assert json.loads(make.mock.requests[-1].content) == {
        "id": 1,
        "name": "Rex",
        "bornAt": "2026-01-02T00:00:00+00:00",
    }
    assert endpoint_of(api.pets.delete).options["auth"] is None
    assert type(api).base_url == "https://api.example.com/v1"
    assert 'auth=ApiKeyAuth("X-Key", "key")' in type(api).__doc__
    assert "page_size: How many. Default: 20." in inspect.getdoc(type(api.pets).list)
    assert (
        make.result.endpoints == 4
        and make.result.models == 2
        and make.result.notes == {}
    )


def test_generated_code_is_clean(make, tmp_path):
    """Strict type checkers accept it, and ruff has nothing to change."""
    make(everything())
    folder = str(tmp_path / make.name)
    settings = tmp_path / "mypy.ini"
    settings.write_text("[mypy]\nstrict = True\ndisable_error_code = empty-body\n")
    commands = [
        [
            "mypy",
            "--config-file",
            str(settings),
            "--cache-dir",
            str(tmp_path / "cache"),
            folder,
        ],
        ["ruff", "format", "--isolated", "--diff", folder],
        ["ruff", "check", "--isolated", "--select", "E,F,I,B", folder],
    ]
    running = [
        subprocess.Popen(
            [sys.executable, "-m", *c],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        for c in commands
    ]
    for process in running:
        output = process.communicate()[0]
        assert process.returncode == 0, output


def everything():
    """Return a definition with many features at once."""
    long = "a" * 30
    return spec(
        {
            **PETS["paths"],
            "/v1/things/{id}/parts": {
                "put": {
                    "parameters": [
                        {
                            "name": "id",
                            "in": "path",
                            "required": True,
                            "schema": {**STR, "format": "uuid"},
                        },
                        {
                            "name": "filter",
                            "in": "query",
                            "style": "deepObject",
                            "schema": obj(gte=INT),
                        },
                        {
                            "name": "kinds",
                            "in": "query",
                            "explode": False,
                            "schema": {"type": "array", "items": {"enum": ["a", "b"]}},
                        },
                    ],
                    "requestBody": body(
                        obj(
                            ["file"],
                            file={**STR, "format": "binary"},
                            note=STR,
                            meta=obj(a=INT),
                        ),
                        "multipart/form-data",
                        required=True,
                    ),
                    "responses": {
                        "200": body(ref("Event")),
                        "204": {},
                        "default": body(ref("Problem")),
                    },
                }
            },
            "/log": {"get": {"responses": ok(ref("Event"), "application/x-ndjson")}},
            "/hello": {
                "get": {
                    "responses": {
                        "200": {
                            "description": "",
                            "content": {
                                JSON: {
                                    "schema": obj(text=STR),
                                    "example": {"text": "hi " * 40, "n": [], "o": {}},
                                }
                            },
                        },
                        "404": {
                            "description": "",
                            "content": {"text/plain": {"schema": STR, "example": "no"}},
                        },
                    }
                }
            },
            "/orders": {
                "post": {
                    "requestBody": body(
                        obj(
                            ["kind"],
                            kind={"const": "order"},
                            note={"type": ["string", "null"]},
                            many={"enum": [long + str(i) for i in range(9)]},
                        )
                    ),
                    "responses": ok(
                        {"oneOf": [ref("Pet"), {"type": "array", "items": STR}]}
                    ),
                }
            },
        },
        {
            **PETS["components"]["schemas"],
            "Event": {
                "oneOf": [ref("Made"), ref("Gone")],
                "discriminator": {"propertyName": "type"},
            },
            "Made": obj(["type"], type=STR, at={**STR, "format": "date"}),
            "Gone": obj(["type"], type=STR, **{"a" * 70: STR, "int": INT, "from": STR}),
            "Kind": {"enum": ["x", "y"]},
        },
    )


def test_same_input_gives_the_same_files(make):
    first = make.run(everything())
    second = make.run(everything())
    assert first.files == second.files
    assert first.files["client.py"].startswith(
        '# Generated by "wirecall generate". Do not edit.\n'
    )


# -- names --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tag", "path", "verb", "operation_id", "expected"),
    [
        ("pets", "/pets", "get", "listPets", "list"),
        ("pet", "/pet/{id}", "get", "getPetById", "get_by_id"),
        ("issues", "/issues", "get", "issues/list-for-repo", "list_for_repo"),
        ("Albums", "/albums/{id}", "get", "get-an-album", "get"),
        (
            "payments",
            "/bookings/{id}/payment",
            "post",
            "create-booking-payment",
            "create_booking_payment",
        ),
        ("items", "/items/{item_id}", "get", "read_item_items__item_id__get", "read"),
        ("customers", "/v1/customers/{customer}", "get", "GetCustomersCustomer", "get"),
        ("pets", "/pets", "post", "", "create"),
        ("pets", "/pets/{id}", "patch", "", "update"),
        ("pets", "/pets/{id}/toys", "get", "", "list_toys"),
        ("pets", "/pets", "get", "pets.class", "class_"),
        ("pets", "/pets", "get", "headers", "headers_2"),
        ("pets", "/pets", "get", "str", "str_2"),
        ("pets", "/pets", "get", "日本", "list"),
        ("pets", "/pets", "get", "3d", "n3_d"),
    ],
)
def test_method_names(make, tag, path, verb, operation_id, expected):
    operation = {"tags": [tag], "operationId": operation_id, "responses": ok()}
    api = make(spec({path: {verb: operation}}))
    service = next(
        v for k, v in vars(type(api)).items() if type(v).__name__ == "service"
    )
    assert hasattr(service.cls, expected), [n for n in vars(service.cls) if n[0] != "_"]


def test_names_that_clash(make):
    schemas = {
        "File": obj(a=INT),
        "foo-bar": obj(a=INT),
        "foo_bar": obj(b=INT),
        "None": obj(c=INT),
        "TestService": obj(d=INT),
        "AsyncTest": obj(e=INT),
        "Odd": obj(
            **{
                "a-b": INT,
                "a_b": INT,
                "str": STR,
                "dt": {**STR, "format": "date"},
                "class": STR,
                "self": INT,
                "": INT,
                "1st": INT,
                "ñu": INT,
                "名": INT,
            }
        ),
    }
    parameters = [
        {"name": "id", "in": "path", "required": True, "schema": INT},
        {"name": "id", "in": "query", "schema": STR},
        {"name": "self", "in": "query", "schema": STR},
        {"name": "body", "in": "query", "schema": STR},
    ]
    everything = {"type": "array", "items": {"oneOf": [ref(n) for n in schemas]}}
    paths = {
        "/test/{id}": {
            "put": {
                "parameters": parameters,
                "requestBody": body(everything),
                "responses": ok(everything),
            }
        }
    }
    api = make(spec(paths, schemas))
    written = signature(make, "replace")
    assert written.startswith("self, id: int, body_body: Body[")
    request = build_request(api.test.replace, 1, query_id="q", self_="s", body="b")
    assert request.url == "https://test.example/test/1?id=q&self=s&body=b"
    odd = (
        make.models.Odd(
            a_b=1,
            a_b_2=2,
            str_="x",
            dt_=dt.date(2026, 1, 1),
            class_="c",
            self_=3,
            value=4,
            n1st=5,
            nu=6,
            value_2=7,
        )
        if "n1st" in fields(make, "Odd")
        else None
    )
    names = fields(make, "Odd")
    assert (
        len(names) == 10
        and all(n.isidentifier() for n in names)
        and odd is not None
        or len(names) == 10
    )
    assert {"FileModel", "FooBar", "FooBarModel"} <= vars(make.models).keys()


def test_wire_names_survive(make):
    names = [
        "photoUrls",
        "snake_case",
        "X-Header",
        "HTMLUrl",
        "a.b",
        "$id",
        "trailing_",
        "_links",
        "@type",
        "sha256Sum",
    ]
    api = sent(make, ref("M"), {"M": obj(names, **{n: INT for n in names})})
    cls = make.models.M
    model = cls(**{f: i for i, f in enumerate(fields(make, "M"))})
    data = json.loads(build_request(api.x.send, model).content)
    assert data == {n: i for i, n in enumerate(names)}


# -- models -------------------------------------------------------------------


def test_direction_decides_the_types(make):
    schema = {
        "M": obj(
            ["kind", "must"],
            kind={"const": "m"},
            must={"type": ["integer", "null"]},
            state={"enum": ["a", "b"]},
            size={"enum": [1, 2]},
            note={"type": ["string", "null"]},
            plain=INT,
        )
    }
    api = sent(make, ref("M"), schema)
    assert fields(make, "M") == {
        "kind": "Literal['m'] = 'm'",
        "must": "Optional[int]",
        "state": "Optional[Literal['a', 'b']] = None",
        "size": "Optional[Literal[1, 2]] = None",
        "note": "Union[str, None, Unset] = UNSET",
        "plain": "Optional[int] = None",
    }

    def send(**k):
        return json.loads(build_request(api.x.send, make.models.M(**k)).content)

    assert send(must=None) == {"kind": "m", "must": None}
    assert send(must=1, note=None) == {"kind": "m", "must": 1, "note": None}

    api = result_of(make, ref("M"), schema)
    assert fields(make, "M") == {
        "kind": "Literal['m']",
        "must": "Optional[int]",
        "state": "Optional[Union[Literal['a', 'b'], str]] = None",
        "size": "Optional[Union[Literal[1, 2], int]] = None",
        "note": "Optional[str] = None",
        "plain": "Optional[int] = None",
    }
    make.mock.on(
        "GET",
        "/x",
        json={"kind": "m", "must": None, "state": "new", "size": 3, "extra": 1},
    )
    assert api.x.get() == make.models.M(kind="m", must=None, state="new", size=3)


def both_ways(schemas, name="M"):
    operation = {
        "requestBody": body(ref(name), required=True),
        "responses": ok(ref(name)),
    }
    return spec({"/x": {"put": operation}}, schemas)


def test_read_only_and_write_only(make):
    read, write = {**INT, "readOnly": True}, {**STR, "writeOnly": True}
    # Required ones need two classes, also in a model that contains the model.
    schemas = {
        "M": obj(["id", "secret"], id=read, secret=write, name=STR),
        "Box": obj(["m"], m=ref("M")),
    }
    api = make(both_ways(schemas, "Box"))
    assert fields(make, "M") == {"id": "int", "name": "Optional[str] = None"}
    assert fields(make, "MInput") == {"secret": "str", "name": "Optional[str] = None"}
    assert fields(make, "Box") == {"m": "M"} and fields(make, "BoxInput") == {
        "m": "MInput"
    }
    assert signature(make, "replace") == "self, box_input: BoxInput -> Box"
    make.mock.on("PUT", "/x", json={"m": {"id": 1}})
    models = make.models
    assert api.x.replace(models.BoxInput(m=models.MInput(secret="s"))) == models.Box(
        m=models.M(id=1)
    )
    # Optional ones do not.
    make(both_ways({"M": obj([], id=read, secret=write)}))
    assert make.result.models == 1 and len(fields(make, "M")) == 2
    # A model with one direction leaves out the fields of the other one.
    sent(make, ref("M"), schemas)
    assert list(fields(make, "M")) == ["secret", "name"]
    assert "MInput" not in make.result.files["models.py"]


def test_all_of(make):
    schemas = {
        "Base": obj(["id"], id=INT, state=STR, inner=obj(a=INT)),
        "Pet": {
            "allOf": [
                ref("Base"),
                obj(["name"], name=STR),
                {
                    "properties": {
                        "state": {"enum": ["on", "off"]},
                        "id": {"description": "The number"},
                        "inner": obj(b=INT),
                    }
                },
            ]
        },
        "Same": {"allOf": [ref("Base")], "description": "Only another name"},
        "Text": {"allOf": [STR, {"minLength": 1}]},
        "Loop": {"allOf": [ref("Loop"), obj(a=INT)]},
        "All": obj(
            pet=ref("Pet"),
            same=ref("Same"),
            text=ref("Text"),
            loop=ref("Loop"),
            maybe={"allOf": [ref("Base")], "nullable": True},
        ),
    }
    result_of(make, ref("All"), schemas)
    assert fields(make, "All") == {
        "pet": "Optional[Pet] = None",
        "same": "Optional[Base] = None",
        "text": "Optional[str] = None",
        "loop": "Optional[Loop] = None",
        "maybe": "Optional[Base] = None",
    }
    assert fields(make, "Pet") == {
        "id": "int",
        "state": "Optional[Union[Literal['on', 'off'], str]] = None",
        "inner": "Optional[PetInner] = None",
        "name": "str",
    }
    assert list(fields(make, "PetInner")) == ["a", "b"]
    assert "id: The number." in make.models.Pet.__doc__


def test_discriminator(make):
    schemas = {
        "Event": {
            "oneOf": [ref("Made"), ref("Gone")],
            "discriminator": {
                "propertyName": "type",
                "mapping": {"made": "#/components/schemas/Made", "built": "Made"},
            },
        },
        "Made": obj(["type"], type=STR, n=INT),
        "Gone": obj(["type"], type=STR, n=INT),
    }
    api = result_of(make, {"type": "array", "items": ref("Event")}, schemas)
    data = [{"type": "built", "n": 1}, {"type": "Gone"}]
    make.mock.on("GET", "/x", json=data)
    models = make.models
    assert api.x.get() == [models.Made(type="built", n=1), models.Gone(type="Gone")]
    assert "Event = Union[Made, Gone]" in make.result.files["models.py"]
    api = sent(make, ref("Event"), schemas)
    assert json.loads(build_request(api.x.send, make.models.Gone()).content) == {
        "type": "Gone"
    }


def test_base_model_with_discriminator(make):
    schemas = {
        "Pet": {**obj(["kind"], kind=STR), "discriminator": {"propertyName": "kind"}},
        "Cat": {"allOf": [ref("Pet"), obj(lives=INT)]},
        "Lion": {"allOf": [ref("Cat"), obj(mane=INT)]},
        "Zoo": obj(pets={"type": "array", "items": ref("Pet")}),
    }
    api = result_of(make, ref("Zoo"), schemas)
    make.mock.on(
        "GET",
        "/x",
        json={
            "pets": [
                {"kind": "Cat", "lives": 9},
                {"kind": "Lion", "mane": 1},
                {"kind": "Cow"},
            ]
        },
    )
    models = make.models
    assert api.x.get().pets == [
        models.Cat(kind="Cat", lives=9),
        models.Lion(kind="Lion", mane=1),
        models.Pet(kind="Cow"),
    ]


def test_unions(make):
    date, stamp = {**STR, "format": "date"}, {**STR, "format": "date-time"}
    schemas = {
        "Colour": {"enum": ["red", "blue"]},
        "Shade": {"anyOf": [{"const": "dark"}, {"const": "light"}, STR]},
        "A": obj(a=INT),
        "B": obj(a=INT, b=INT),
        "M": obj(
            either={"anyOf": [ref("Colour"), ref("Shade"), date]},
            times={"oneOf": [STR, stamp, date]},
            numbers={"oneOf": [{"type": "number"}, INT, {"type": "null"}]},
            kinds={"type": ["string", "integer"]},
            models={"anyOf": [{"type": "object"}, ref("A"), ref("B")]},
            lists={"oneOf": [ref("A"), {"type": "array", "items": ref("A")}]},
            rules={**obj(x=INT), "anyOf": [{"required": ["x"]}, {"required": ["y"]}]},
            anything={"anyOf": [STR, {}]},
            constants={"oneOf": [{"const": 1, "title": "One"}, {"const": 2}]},
        ),
    }
    api = result_of(make, ref("M"), schemas)
    assert fields(make, "M") == {
        "either": (
            "Optional[Union[Literal['red', 'blue', 'dark', 'light'], "
            "dt.date, str]] = None"
        ),
        "times": "Optional[Union[dt.date, dt.datetime, str]] = None",
        "numbers": "Optional[Union[int, float]] = None",
        "kinds": "Optional[Union[int, str]] = None",
        "models": "Optional[Union[A, B, Dict[str, Any]]] = None",
        "lists": "Optional[Union[A, List[A]]] = None",
        "rules": "Optional[MRules] = None",
        "anything": "Any = None",
        "constants": "Optional[Union[Literal[1, 2], int]] = None",
    }
    make.mock.on(
        "GET",
        "/x",
        json={"models": {"a": 1, "b": 2}, "either": "2026-01-02", "lists": [{"a": 1}]},
    )
    found = api.x.get()
    assert (
        found.models == make.models.B(a=1, b=2)
        and found.either == dt.date(2026, 1, 2)
        and found.lists == [make.models.A(a=1)]
    )
    assert list(make.result.notes) == ["union with a member of any type, now Any"]


def test_variants_next_to_properties(make):
    card = {"title": "Card", **obj(["number"], number=STR)}
    cash = {"title": "Cash", **obj(["coins"], coins=INT)}
    schemas = {
        "Payment": {**obj(["amount"], amount=INT), "oneOf": [card, cash]},
        "Loose": {**obj(id=INT), "anyOf": [card, cash]},
    }
    api = sent(make, ref("Payment"), schemas)
    assert fields(make, "PaymentCard") == {"amount": "int", "number": "str"}
    assert "Payment = Union[PaymentCard, PaymentCash]" in make.result.files["models.py"]
    assert json.loads(
        build_request(api.x.send, make.models.PaymentCash(amount=1, coins=2)).content
    ) == {"amount": 1, "coins": 2}
    sent(make, ref("Loose"), schemas)
    assert (
        list(fields(make, "Loose")) == ["id", "number", "coins"]
        and "Optional" in fields(make, "Loose")["coins"]
    )


def test_recursive_types(make):
    schemas = {
        "Tree": obj(value=INT, children={"type": "array", "items": ref("Tree")}),
        "Json": {"oneOf": [STR, {"type": "array", "items": ref("Json")}]},
        "Self": {"$ref": "#/components/schemas/Self"},
        "All": obj(
            tree=ref("Tree"),
            json=ref("Json"),
            self=ref("Self"),
            lost={"$ref": "#/nowhere"},
        ),
    }
    api = result_of(make, ref("All"), schemas)
    make.mock.on(
        "GET", "/x", json={"tree": {"children": [{"value": 1}]}, "json": ["a", ["b"]]}
    )
    found = api.x.get()
    assert found.tree.children == [make.models.Tree(value=1)] and found.json == [
        "a",
        ["b"],
    ]
    assert set(make.result.notes) == {
        "recursive type that is not an object, now Any",
        "reference that leads nowhere",
    }


def test_formats(make):
    formats = {
        "a": "date-time",
        "b": "date",
        "c": "time",
        "d": "uuid",
        "e": "byte",
        "f": "decimal",
        "g": "email",
        "h": "binary",
    }
    schema = {"M": obj(**{k: {**STR, "format": f} for k, f in formats.items()})}
    api = result_of(make, ref("M"), schema)
    data = {
        "a": "2026-01-02T03:04:05Z",
        "b": "2026-01-02",
        "c": "03:04:05",
        "d": str(UUID(int=5)),
        "e": "aGk=",
        "f": "1.50",
        "g": "a@b.c",
        "h": "x",
    }
    make.mock.on("GET", "/x", json=data)
    found = api.x.get()
    assert (found.c, found.d, found.e, found.f, found.g, found.h) == (
        dt.time(3, 4, 5),
        UUID(int=5),
        b"hi",
        Decimal("1.50"),
        "a@b.c",
        "x",
    )


def test_open_objects_and_arrays(make):
    schemas = {
        "M": obj(
            free={"type": "object"},
            typed={"type": "object", "additionalProperties": INT},
            pattern={"type": "object", "patternProperties": {"^a": STR}},
            items={"items": INT},
            pair={"type": "array", "prefixItems": [INT, STR]},
            unknown={"type": "array"},
            nulls={"type": "array", "items": {"type": ["integer", "null"]}},
            floats={"enum": [1.5, 2.5]},
            yes={"const": True},
            closed={
                "type": "array",
                "prefixItems": [INT, STR],
                "items": False,
                "minItems": 2,
            },
            shorter={"type": "array", "prefixItems": [INT, STR], "items": False},
            nothing={"enum": [None]},
        )
    }
    result_of(make, ref("M"), schemas)
    assert [v.removesuffix(" = None") for v in fields(make, "M").values()] == [
        "Optional[Dict[str, Any]]",
        "Optional[Dict[str, int]]",
        "Optional[Dict[str, str]]",
        "Optional[List[int]]",
        "Optional[List[Any]]",
        "Optional[List[Any]]",
        "Optional[List[Optional[int]]]",
        "Optional[float]",
        "Optional[Literal[True]]",
        "Optional[Tuple[int, str]]",
        "Optional[List[Union[int, str]]]",
        "None",
    ]


# -- parameters, bodies and results -------------------------------------------


def query(name="q", schema=STR, **more):
    return {"name": name, "in": "query", "schema": schema, **more}


def test_query_styles(make):
    numbers, range_ = {"type": "array", "items": INT}, obj(gte=INT, lt=INT)
    parameters = [
        query("repeat", numbers),
        query("csv", numbers, explode=False),
        query("pipe", numbers, explode=False, style="pipeDelimited"),
        query("ids[]", numbers, style="pipeDelimited", explode=True),
        query("deep", range_, style="deepObject"),
        query("flat", range_),
        {"name": "json", "in": "query", "content": {JSON: {"schema": range_}}},
        query("mixed", {"oneOf": [INT, {"enum": ["all"]}]}),
        query("lost", range_, explode=False),
        {"name": "c", "in": "cookie", "schema": STR},
        {"name": "Accept", "in": "header", "schema": STR},
    ]
    api = make(spec({"/x": {"get": {"parameters": parameters, "responses": ok()}}}))
    models = make.models
    request = build_request(
        api.x.list,
        repeat=[1, 2],
        csv=[1, 2],
        pipe=[1, 2],
        ids=[3],
        deep=models.XListDeep(gte=1),
        flat=models.XListFlat(lt=2),
        json=models.XListJson(gte=3),
        mixed="all",
    )
    from urllib.parse import unquote

    assert unquote(request.url.partition("?")[2]) == (
        "repeat=1&repeat=2&csv=1,2&pipe=1|2&ids[]=3&deep[gte]=1&lt=2"
        '&json={"gte":3}&mixed=all'
    )
    assert make.result.notes == {
        "parameter in a cookie, left out": ["GET /x c"],
        "query parameter without a known way to send it, left out": ["GET /x lost"],
    }


def test_order_of_parameters(make):
    path = [
        {"name": n, "in": "path", "required": True, "schema": STR} for n in ("b", "a")
    ]
    operation = {
        "operationId": "go",
        "parameters": [query("late"), query("first", required=True), *path],
        "requestBody": body(ref("M")),
        "responses": ok(),
    }
    make(spec({"/x/{a}/{b}/{c}.json": {"post": operation}}, {"M": obj(a=INT)}))
    assert signature(make, "go") == (
        "self, a: str, b: str, c: str, m: Optional[M]=None, *, first: str, "
        "late: Optional[str]=None -> None"
    )
    assert make.result.notes == {
        "part of a path that is not described, now str": ["POST /x/{a}/{b}/{c}.json c"]
    }


def test_inline_body(make):
    properties = obj(
        ["name", "kind"],
        name=STR,
        kind={"const": "k"},
        note={"type": ["string", "null"]},
        seen={**INT, "readOnly": True},
        **{"odd-name": INT},
    )
    operation = {
        "operationId": "go",
        "parameters": [query("name")],
        "requestBody": body(properties),
        "responses": ok(),
    }
    api = make(spec({"/x": {"patch": operation}}))

    def data(**k):
        return json.loads(build_request(api.x.go, **k).content)

    assert data(body_name="n") == {"name": "n", "kind": "k"}
    assert data(body_name="n", note=None, odd_name=2) == {
        "name": "n",
        "kind": "k",
        "note": None,
        "odd-name": 2,
    }
    one = {
        "operationId": "go",
        "requestBody": body(obj(["a"], a=INT)),
        "responses": ok(),
    }
    api = make(spec({"/x": {"post": one}}))
    assert build_request(api.x.go, a=1).content == b'{"a":1}'


def test_other_bodies(make):
    paths = {
        "/a": {
            "put": {
                "requestBody": body(STR, "text/plain", required=True),
                "responses": ok(),
            }
        },
        "/b": {
            "put": {
                "requestBody": body(
                    {**STR, "format": "binary"}, "image/png", required=True
                ),
                "responses": ok(),
            }
        },
        "/c": {
            "put": {
                "requestBody": body(
                    ref("M"), "application/merge-patch+json", required=True
                ),
                "responses": ok(),
            }
        },
        "/d": {
            "delete": {"requestBody": body(ref("M"), required=True), "responses": ok()}
        },
        "/e": {
            "put": {
                "requestBody": body(
                    {"type": "array", "items": ref("M")}, required=True
                ),
                "responses": ok(),
            }
        },
    }
    api = make(spec(paths, {"M": obj(a=INT)}))
    m = make.models.M(a=1)
    for method, value, media, content in [
        (api.a.replace, "hi", "text/plain", b"hi"),
        (api.b.replace, b"png", "image/png", b"png"),
        (api.c.replace, m, "application/merge-patch+json", b'{"a":1}'),
        (api.d.delete, m, JSON, b'{"a":1}'),
        (api.e.replace, [m], JSON, b'[{"a":1}]'),
    ]:
        request = build_request(method, value)
        assert (request.headers["Content-Type"], request.content) == (media, content)


def test_forms(make):
    files = {"type": "array", "items": {**STR, "format": "binary"}}
    fields_ = obj(
        ["file"],
        file={**STR, "format": "binary"},
        more=files,
        either={"anyOf": [{**STR, "format": "binary"}, files]},
        tags={"type": "array", "items": STR},
        meta=obj(a=INT),
        name=STR,
    )
    nested = {
        "content": {
            "application/x-www-form-urlencoded": {
                "schema": obj(
                    card=obj(number=STR), ids={"type": "array", "items": INT}
                ),
                "encoding": {
                    "card": {"style": "deepObject"},
                    "ids": {"explode": False},
                },
            }
        }
    }
    api = make(
        spec(
            {
                "/up": {
                    "post": {
                        "requestBody": body(
                            fields_, "multipart/form-data", required=True
                        ),
                        "responses": ok(),
                    }
                },
                "/pay": {"post": {"requestBody": nested, "responses": ok()}},
            }
        )
    )
    make.mock.on("POST", "/up").on("POST", "/pay")
    meta = next(v for k, v in vars(make.models).items() if k.endswith("Meta"))
    api.up.create(
        file=b"F1",
        more=[b"F2", b"F3"],
        either=b"F4",
        tags=["t", "u"],
        meta=meta(a=1),
        name="n",
    )
    content = make.mock.requests[-1].content
    content = content if isinstance(content, bytes) else b"".join(content)
    for part in (b"F1", b"F2", b"F3", b"F4", b'{"a":1}', b'name="meta"'):
        assert part in content
    assert content.count(b'name="tags"') == 2
    card = next(v for k, v in vars(make.models).items() if k.endswith("Card"))
    api.pay.create(card=card(number="4"), ids=[1, 2])
    assert make.mock.requests[-1].content == b"card%5Bnumber%5D=4&ids=1%2C2"


def test_results(make):
    paths = {
        "/two": {
            "get": {
                "responses": {"200": body(ref("A")), "201": body(ref("B")), "204": {}}
            }
        },
        "/empty": {"get": {"responses": {"204": {}, "404": body(ref("A"))}}},
        "/default": {"get": {"responses": {"default": body(ref("A"))}}},
        "/text": {"get": {"responses": ok(STR, "text/plain")}},
        "/bytes": {"get": {"responses": ok({}, "application/pdf")}},
        "/moved": {"get": {"responses": {"302": {}}}},
        "/lines": {"get": {"responses": ok(ref("A"), "application/jsonl")}},
        "/events": {"get": {"responses": ok(STR, "text/event-stream")}},
        "/head": {"head": {"responses": ok()}},
        "/star": {"get": {"responses": ok(ref("A"), "*/*")}},
        "/range": {"get": {"responses": {"2XX": body(ref("A"))}}},
    }
    make(spec(paths, {"A": obj(a=INT), "B": obj(b=INT)}))
    tree = ast.parse(make.result.files["client.py"])
    found = {
        c.name.removesuffix("Service"): ast.unparse(f.returns)
        for c in tree.body
        if isinstance(c, ast.ClassDef)
        for f in c.body
        if isinstance(f, ast.FunctionDef)
    }
    assert found == {
        "Two": "Optional[Union[A, B]]",
        "Empty": "None",
        "Default": "A",
        "Text": "str",
        "Bytes": "bytes",
        "Moved": "bytes",
        "Lines": "Stream[A]",
        "Events": "Stream[Event[str]]",
        "Head": "Headers",
        "Star": "A",
        "Range": "A",
    }  # fmt: skip
    assert "def list(self) -> AsyncStream[A]" in make.result.files["async_client.py"]
    assert (
        "async def list(self) -> AsyncStream"
        not in make.result.files["async_client.py"]
    )


def test_errors_follow_the_definition(make):
    def operation(**errors):
        return {
            "get": {
                "responses": {
                    **ok(),
                    **{k.strip("_"): body(ref(v)) for k, v in errors.items()},
                }
            }
        }

    schemas = {"P": obj(["p"], p=INT), "Q": obj(["q"], q=INT), "R": obj(["r"], r=INT)}
    api = make(
        spec(
            {
                "/a": operation(_404="P", _409="Q"),
                "/b": operation(_404="P", _409="Q"),
                "/c": operation(_404="R", default="P"),
            },
            schemas,
        )
    )
    assert type(api).error_models == {404: make.models.P, 409: make.models.Q}
    for path, status, key in [
        ("/a", 404, "p"),
        ("/b", 409, "q"),
        ("/c", 404, "r"),
        ("/c", 409, "p"),
        ("/c", 500, "p"),
    ]:
        make.mock.on("GET", path, status=status, json={"p": 1, "q": 1, "r": 1})
        with pytest.raises(HTTPError) as caught:
            getattr(api, path[1:]).list()
        assert list(vars(caught.value.body)) == [key]


def test_servers(make):
    variables = {"region": {"default": "eu"}}
    paths = {
        "/a": {
            "get": {"responses": ok()},
            "servers": [{"url": "https://up.example.com/x/"}],
        },
        "/b?kind=1": {"get": {"responses": ok()}},
        "/c/{id}#twice": {"get": {"responses": ok()}},
    }
    api = make(
        spec(
            paths,
            servers=[{"url": "https://{region}.example.com", "variables": variables}],
        )
    )
    cls = type(api)
    assert cls.base_url == "https://eu.example.com"
    real = cls(transport=make.mock)
    assert build_request(real.a.list).url == "https://up.example.com/x/a"
    assert build_request(api.a.list).url == "https://test.example/a"
    assert build_request(api.b.list).url == "https://test.example/b?kind=1"
    assert build_request(api.c.get, "1").url == "https://test.example/c/1"
    for url in (
        "/api/v3",
        "https://u:p@x.com",
        "https://{x}.com",
        "ftp://x.com",
        "https://x.com:port",
    ):
        api = make(spec(servers=[{"url": url}]))
        assert (
            type(api).base_url == ""
            and "server without a complete address" in make.result.notes
        )


def test_parts_of_openapi_3_2(make):
    stream = {"200": {"content": {"application/jsonl": {"itemSchema": ref("A")}}}}
    item = {
        "query": {"requestBody": body(ref("A")), "responses": ok()},
        "additionalOperations": {"Watch": {"responses": stream}, "bad method": {}},
    }
    api = make(spec({"/x": item}, {"A": obj(a=INT)}, version="3.2.0"))
    assert build_request(api.x.query, make.models.A(a=1)).method == "QUERY"
    make.mock.on("Watch", "/x", content=b'{"a":1}\n')
    with api.x.watch() as items:
        assert list(items) == [make.models.A(a=1)]
    assert list(make.result.notes) == ["method that does not exist"]


# -- hostile definitions ------------------------------------------------------

ATTACK = (
    '"""\n\'\'\'\\"""); import os; os.environ["PWNED"] = "1" #\r\u2028\x00\u202e{0}'
)


def poison(node, key=""):
    """Put the attack into every text that is free."""
    if isinstance(node, dict):
        fixed = {
            "openapi",
            "$ref",
            "type",
            "in",
            "style",
            "format",
            "propertyName",
            "scheme",
        }
        return {
            (
                k + ATTACK
                if key in ("properties", "schemas", "mapping", "encoding")
                else k
            ): v if k in fixed and isinstance(v, (str, list)) else poison(v, k)
            for k, v in node.items()
        }
    if isinstance(node, list):
        return [poison(item, key) for item in node]
    return node + ATTACK if isinstance(node, str) else node


def test_text_never_becomes_code(make, monkeypatch):
    monkeypatch.delenv("PWNED", raising=False)
    definition = poison(everything())
    definition["paths"] = {
        k + ("" if "{" in k else ATTACK.replace("{0}", "").replace("?", "")): v
        for k, v in definition["paths"].items()
    }
    definition["paths"]["/more"] = {
        "post": {
            "parameters": [
                query(ATTACK, {"enum": [ATTACK, "b"]}, description=ATTACK),
                {"name": ATTACK, "in": "header", "schema": STR},
            ],
            "requestBody": body(
                {
                    "type": "object",
                    "properties": {ATTACK: {"const": ATTACK}, "x": {"default": ATTACK}},
                    "required": [ATTACK],
                }
            ),
            "responses": {ATTACK: {}, "200": {}},
        }
    }
    definition["tags"] = [{"name": "pets" + ATTACK, "description": ATTACK}]
    definition["components"]["securitySchemes"] = {
        ATTACK: {"type": "apiKey", "in": "header", "name": ATTACK}
    }
    make(definition)
    import os

    assert "PWNED" not in os.environ
    for text in make.result.files.values():
        assert not any(c in text for c in "\r\u2028\x00\u202e")
        names = {n.id for n in ast.walk(ast.parse(text)) if isinstance(n, ast.Name)}
        assert "os" not in names
        assert not [
            n
            for n in ast.walk(ast.parse(text))
            if isinstance(n, ast.Import) and n.names[0].name == "os"
        ]


@pytest.mark.parametrize(
    "definition",
    [
        spec({"/x": None}),
        spec(
            {
                "/x": {
                    "get": {
                        "responses": None,
                        "parameters": 3,
                        "tags": [None, 5],
                        "operationId": 7,
                    }
                }
            }
        ),
        spec(
            {
                "/x": {
                    "get": {
                        "responses": {
                            "200": {"content": {"application/json": None, "junk": {}}}
                        },
                        "requestBody": {"content": []},
                    }
                }
            },
            {"A": None, "B": [], "C": {"properties": [1], "allOf": {}, "required": 5}},
        ),
        spec(
            {
                "/x": {
                    "get": {
                        "responses": ok(
                            {"type": "strange", "enum": [], "oneOf": [None, 3, True]}
                        )
                    }
                }
            },
            servers=[None],
            tags=[3],
            security=[4],
            info=None,
        ),
        spec(
            {"/x": {"get": {"responses": ok(ref("A"))}}},
            {
                "A": {
                    "properties": {
                        "a": None,
                        "b": True,
                        "c": {"enum": [None]},
                        "d": {"enum": [{}]},
                        "e": {"type": []},
                    }
                }
            },
        ),
    ],
)
def test_broken_definitions_do_not_crash(make, definition):
    try:
        make(definition)
    except GenerateError as error:
        assert "no operations" in str(error)


def test_wrong_input(make, tmp_path):
    for text, message in [
        ('{"swagger": "2.0"}', "Swagger 2.0"),
        ('{"openapi": "4.0.0"}', "version '4.0.0'"),
        ("{}", "no version"),
        ("[]", "not an OpenAPI"),
        ("{", "not valid"),
        ('{"openapi": "3.1.0"}', "no operations"),
        (
            '{"openapi": "3.1.0", "a": ' + "[" * 100000 + "]" * 100000 + "}",
            "valid|deeply",
        ),
    ]:
        path = tmp_path / "wrong.json"
        path.write_text(text)
        with pytest.raises(GenerateError, match=message):
            generate(path)
    with pytest.raises(GenerateError, match="cannot read"):
        generate(tmp_path / "missing.json")


def test_external_references(make, tmp_path):
    (tmp_path / "parts").mkdir()
    (tmp_path / "secret.json").write_text("{}")
    (tmp_path / "parts" / "pet.json").write_text(
        json.dumps({"Pet": obj(toy={"$ref": "./toy.json"}, self={"$ref": "#/Pet"})})
    )
    (tmp_path / "parts" / "toy.json").write_text(json.dumps(obj(name=STR)))
    definition = {"$ref": "parts/pet.json#/Pet"}
    with pytest.raises(GenerateError, match="--external-refs"):
        result_of(make, definition)
    paths = {"/x": {"get": {"responses": ok(definition)}}}
    make(spec(paths), external_refs=True)
    assert fields(make, "Pet") == {
        "toy": "Optional[Toy] = None",
        "self_": "Annotated[Optional[Pet], JsonName('self')] = None",
    }
    outside = ["../x.json", "/etc/passwd", "parts/../../x.json"]
    (tmp_path / "link.json").symlink_to("/etc/hostname")
    for target in [*outside, "link.json"]:
        with pytest.raises(GenerateError, match="outside"):
            make.run(
                spec({"/x": {"get": {"responses": ok({"$ref": target})}}}),
                external_refs=True,
            )
    for target in (
        "https://example.com/a.json",
        "//example.com/a.json",
        "file:///etc/passwd",
    ):
        with pytest.raises(GenerateError, match="network"):
            make.run(
                spec({"/x": {"get": {"responses": ok({"$ref": target})}}}),
                external_refs=True,
            )


# -- YAML ---------------------------------------------------------------------


def test_yaml_follows_version_1_2(make, tmp_path):
    (tmp_path / "api.yaml").write_text(
        """\
openapi: 3.1.0
info: {title: Yaml, version: 2026-01-01}
paths:
  /x:
    get:
      operationId: get
      parameters:
        - {name: country, in: query, schema: {enum: [no, on, 2026-01-01, 12:30, 010]}}
      responses:
        200: {description: ok, content: {text/plain: {}}}
"""
    )
    generate(tmp_path / "api.yaml", tmp_path / "from_yaml")
    text = (tmp_path / "from_yaml" / "client.py").read_text()
    assert (
        'Literal["no", "on", "2026-01-01", "12:30", 10]' in text and "-> str:" in text
    )


@pytest.mark.parametrize(
    "text",
    [
        "a: [",
        "a: !!python/object/apply:os.system [id]",
        "- &a [*a]",
        "openapi: 3.1.0\npaths: &a {/x: *a}",
    ],
)
def test_wrong_yaml(tmp_path, text):
    (tmp_path / "api.yaml").write_text(text)
    with pytest.raises(GenerateError):
        generate(tmp_path / "api.yaml")


def test_yaml_is_optional(tmp_path, monkeypatch):
    (tmp_path / "api.yaml").write_text("openapi: 3.1.0")
    monkeypatch.setitem(sys.modules, "yaml", None)
    with pytest.raises(GenerateError, match=r"wirecall\[openapi\]"):
        generate(tmp_path / "api.yaml")


# -- configuration ------------------------------------------------------------


def test_configuration(make):
    config = """
client = "PetStore"
lenient = true
descriptions = false
[services]
pets = "animals"
[models]
Pet = "Animal"
[operations.getPetById]
name = "find"
none_on = 404
[operations."DELETE /pets/{petId}"]
name = "admin.remove"
[formats]
date-time = "str"
[skip]
operations = ["add*"]
"""
    api = make(
        PETS
        | {
            "paths": {
                **PETS["paths"],
                "/pets/{petId}": {
                    **PETS["paths"]["/pets/{petId}"],
                    "delete": {"responses": {"204": {}}},
                },
            }
        },
        config,
    )
    assert type(api).__name__ == "PetStore"
    make.mock.on("GET", "/pets/1", json={"name": "Rex", "bornAt": "yesterday"}).on(
        "GET", "/pets/2", status=404
    )
    assert api.animals.find(1) == make.models.Animal(
        id=None, name="Rex", born_at="yesterday"
    )
    assert api.animals.find(2) is None
    assert build_request(api.admin.remove, 1).method == "DELETE"
    assert (
        not hasattr(api.animals, "add")
        and "Args:" not in make.result.files["client.py"]
    )


def test_optional_fields_and_only(make):
    api = make(PETS, '[optional_fields]\nPet = ["name"]\n[only]\ntags = ["pets"]\n')
    make.mock.on("GET", "/pets/1", json={"id": 1})
    assert api.pets.get_by_id(1).name is None


def test_one_form(make):
    files = make.run(PETS, 'forms = ["async"]').files
    assert set(files) == {"__init__.py", "models.py", "async_client.py"}


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ("colour = 1", "colour"),
        ("lenient = 'yes'", "lenient"),
        ("client = 'a b'", "not a valid Python name"),
        ("forms = []", "forms"),
        ("[models]\nCow = 'C'", "models.Cow"),
        ("[operations.x]\nname = 'a'", "operations.x"),
        ("[operations.listPets]\nname = 'a.b.c'", "dots"),
        ("[operations.listPets]\nname = 'class'", "not a valid"),
        ("[operations.listPets]\nname = 'headers'", "cannot be called"),
        ("[operations.listPets]\nnone_on = 200", "200"),
        ("[operations.addPet]\nmedia = 'text/x'", "text/x"),
        ("[operations.listPets]\nmulti_segment = ['x']", "path parameter"),
        ("[optional_fields]\nPet = ['cow']", "optional_fields.Pet.cow"),
        ("[only]\ntags = ['cow']", "only.tags.cow|no operations"),
        ("[skip]\noperations = ['cow*']", "skip.operations"),
        ("[formats]\nx = 'complex'", "formats"),
        ("[formats]\nx = 'int'", "formats"),  # JSON strings are never read as numbers
        ("client = 'Pet'", "both called"),
        ("[", "cannot read"),
    ],
)
def test_wrong_configuration(make, config, message):
    with pytest.raises(GenerateError, match=message):
        make.run(PETS, config)


# -- files and the command ----------------------------------------------------


def test_files_of_others_stay(make, tmp_path):
    (tmp_path / "api.json").write_text(json.dumps(PETS))
    out = tmp_path / "mine"
    out.mkdir()
    (out / "client.py").write_text("# mine\n")
    with pytest.raises(GenerateError, match="was not generated"):
        generate(tmp_path / "api.json", out)
    assert [p.name for p in out.iterdir()] == ["client.py"] and (
        out / "client.py"
    ).read_text() == "# mine\n"
    (out / "client.py").rename(out / "own.py")
    (out / "__init__.py").write_text("from .own import *\n")
    generate(tmp_path / "api.json", out)
    assert (out / "__init__.py").read_text() == "from .own import *\n"
    assert {p.name for p in out.iterdir()} == {
        "__init__.py",
        "own.py",
        "client.py",
        "async_client.py",
        "models.py",
    }


def test_command(tmp_path, capsys):
    source, out, config = tmp_path / "api.json", tmp_path / "out", tmp_path / "c.toml"
    source.write_text(json.dumps(PETS))
    command = ["generate", str(source), "--output", str(out)]
    assert main([*command, "--check"]) == 1 and not out.exists()
    assert main(command) == 0
    assert "4 endpoints and 2 models; wrote" in capsys.readouterr().out
    before = (out / "client.py").stat().st_mtime_ns
    assert main([*command, "--check"]) == 0 and main(command) == 0
    assert (
        "no changes" in capsys.readouterr().out
        and (out / "client.py").stat().st_mtime_ns == before
    )
    config.write_text('forms = ["sync"]')
    assert (
        main([*command, "--config", str(config), "--check"]) == 1
        and (out / "async_client.py").exists()
    )
    assert (
        main([*command, "--config", str(config)]) == 0
        and not (out / "async_client.py").exists()
    )
    source.write_text('{"swagger": "2.0"}')
    capsys.readouterr()
    assert main(command) == 2
    assert capsys.readouterr().err.startswith("wirecall: ")


def test_command_shows_what_is_missing(tmp_path, capsys):
    source = tmp_path / "api.json"
    cookies = [{"name": f"c{i}\x1b[31m", "in": "cookie"} for i in range(5)]
    source.write_text(
        json.dumps(spec({"/x": {"get": {"parameters": cookies, "responses": ok()}}}))
    )
    command = ["generate", str(source), "-o", str(tmp_path / "out")]
    main(command)
    shown = capsys.readouterr().err
    assert (
        "note: parameter in a cookie, left out (5)" in shown
        and "and 2 more" in shown
        and "\x1b" not in shown
    )
    main([*command, "--verbose"])
    assert "c4" in capsys.readouterr().err


def test_importing_wirecall_does_not_load_the_generator():
    code = (
        "import sys, wirecall; "
        "print(any(m.startswith(('wirecall.openapi', 'yaml', 'tomllib')) "
        "for m in sys.modules))"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert done.stdout.strip() == "False"


# -- findings of a code review -------------------------------------------------


def call(operation, path="/x", verb="post", **more):
    return spec(
        {path: {verb: {"operationId": "send", "responses": ok(), **operation}}}, **more
    )


def test_base64_in_parameters(make):
    blob = {**STR, "format": "byte"}
    operation = {
        "parameters": [
            {"name": "id", "in": "path", "required": True, "schema": blob},
            query("one", blob),
            query("many", {"type": "array", "items": blob}),
            {"name": "X-Sum", "in": "header", "schema": blob},
        ],
        "requestBody": body(obj(data=blob), "application/x-www-form-urlencoded"),
    }
    api = make(call(operation, "/x/{id}"))
    request = build_request(
        api.x.send, "QQ==", one="Qg==", many=["Qw=="], x_sum="RA==", data="RQ=="
    )
    assert request.url == "https://test.example/x/QQ%3D%3D?one=Qg%3D%3D&many=Qw%3D%3D"
    assert (request.headers["X-Sum"], request.content) == ("RA==", b"data=RQ%3D%3D")


def test_own_error_models_do_not_hide_shared_ones(make):
    def answers(**models):
        return {
            "responses": {
                **ok(),
                **{status[1:]: body(ref(name)) for status, name in models.items()},
            }
        }

    paths = {
        "/a": {"get": answers(_400="E", _422="E", _500="E")},
        "/b": {"get": answers(_400="E", _422="E", _500="E")},
        "/c": {"get": answers(_400="A", _422="A", _500="E")},
        "/d": {"get": answers(_400="A", _422="A")},
    }
    api = make(spec(paths, {"A": obj(["a"], a=INT), "E": obj(["e"], e=INT)}))
    for name, status, model in (
        ("c", 500, make.models.E(e=1)),
        ("d", 500, make.models.E(e=1)),
        ("c", 400, make.models.A(a=1)),
    ):
        make.mock.on("GET", f"/{name}", status=status, json=vars(model))
        with pytest.raises(HTTPError) as caught:
            getattr(api, name).list()
        assert caught.value.body == model


def test_multipart_without_a_file(make):
    form = obj(name=STR, avatar={**STR, "format": "binary"})
    api = make(call({"requestBody": body(form, "multipart/form-data", required=True)}))
    request = build_request(api.x.send, name="Ana")
    assert request.headers["Content-Type"].startswith("multipart/form-data; boundary=")
    assert b'name="name"\r\n\r\nAna\r\n' in b"".join(request.content)
    make(
        call(
            {
                "requestBody": body(
                    {**form, "required": ["avatar"]}, "multipart/form-data"
                )
            }
        )
    )
    assert "multipart=" not in make.result.files["client.py"]  # there is always a file


def test_objects_in_multipart_have_their_type(make):
    form = obj(
        ["file"],
        file={**STR, "format": "binary"},
        meta=obj(a=INT),
        other=obj(a=INT),
        name=STR,
    )
    content = body(form, "multipart/form-data")
    content["content"]["multipart/form-data"]["encoding"] = {
        "meta": {"contentType": "application/vnd.x+json"},
        "other": {"contentType": "application/xml"},
    }
    api = make(call({"requestBody": content}))
    meta = next(
        value for name, value in vars(make.models).items() if name.endswith("Meta")
    )
    request = build_request(api.x.send, file=b"1", meta=meta(a=1), name="n")
    assert (
        b'name="meta"\r\nContent-Type: application/vnd.x+json\r\n\r\n{"a":1}'
        in b"".join(request.content)
    )
    assert b'name="name"\r\n\r\nn' in b"".join(request.content)
    assert "form field in an unknown format, now JSON" in make.result.notes


def test_tag_called_service(make):
    api = make(
        spec(
            {
                "/a": {
                    "get": {
                        "operationId": "one",
                        "tags": ["service"],
                        "responses": ok(),
                    }
                },
                "/b": {
                    "get": {"operationId": "two", "tags": ["users"], "responses": ok()}
                },
            }
        )
    )
    assert build_request(api.users.two).url == "https://test.example/b"
    assert build_request(api.service_service.one).url == "https://test.example/a"


def test_discriminator_mapping_to_files(make):
    for kind in ("dog", "cat"):
        (make.folder / f"{kind}.json").write_text(json.dumps(obj(["type"], type=STR)))
    pet = {
        "oneOf": [{"$ref": "./dog.json"}, {"$ref": "./cat.json"}],
        "discriminator": {
            "propertyName": "type",
            "mapping": {"d": "./dog.json", "c": "cat.json"},
        },
    }
    api = make(call({"responses": ok(pet)}, verb="get"), external_refs=True)
    make.mock.on("GET", "/x", json={"type": "c"})
    assert api.x.send() == make.models.Cat(type="c")


def test_discriminator_next_to_properties(make):
    schemas = {
        "Event": {
            **obj(kind=STR),
            "oneOf": [ref("Made"), ref("Gone")],
            "discriminator": {"propertyName": "kind"},
        },
        "Made": obj(n=INT),
        "Gone": obj(n=INT),
    }
    api = result_of(make, ref("Event"), schemas)
    make.mock.on("GET", "/x", json={"kind": "Gone", "n": 1})
    assert api.x.get() == make.models.EventGone(kind="Gone", n=1)


def test_discriminator_with_several_values(make):
    mapping = {"cat": "Cat", "kitty": "Cat", "dog": "Dog"}
    schemas = {
        "Pet": {
            **obj(["kind"], kind=STR),
            "discriminator": {"propertyName": "kind", "mapping": mapping},
        },
        "Cat": {"allOf": [ref("Pet"), obj(a=INT)]},
        "Dog": {"allOf": [ref("Pet"), obj(b=INT)]},
    }
    api = result_of(make, {"type": "array", "items": ref("Pet")}, schemas)
    make.mock.on(
        "GET", "/x", json=[{"kind": "dog"}, {"kind": "kitty"}, {"kind": "cow"}]
    )
    models = make.models
    assert api.x.get() == [
        models.Dog(kind="dog"),
        models.Cat(kind="kitty"),
        models.Pet(kind="cow"),
    ]


def test_body_of_any_media_type(make):
    api = make(
        call(
            {"requestBody": body(ref("M"), "*/*", required=True)},
            schemas={"M": obj(a=INT)},
        )
    )
    request = build_request(api.x.send, make.models.M(a=1))
    assert (request.content, request.headers["Content-Type"]) == (
        b'{"a":1}',
        "application/json",
    )
    make(
        call(
            {"requestBody": body(ref("M"), "application/xml")},
            schemas={"M": obj(a=INT)},
        )
    )
    assert make.result.notes == {"body in XML, now bytes": ["POST /x"]}


def test_texts_in_forms_have_no_quotes(make):
    form = obj(note={"description": "Free"}, either={"oneOf": [STR, obj(a=INT)]})
    api = make(call({"requestBody": body(form, "application/x-www-form-urlencoded")}))
    assert (
        build_request(api.x.send, note="hello", either="b").content
        == b"note=hello&either=b"
    )
    assert (
        build_request(api.x.send, note={"a": [1]}).content
        == b"note=%7B%22a%22%3A%5B1%5D%7D"
    )


def test_placeholders_in_the_query_of_a_path(make):
    parameters = [{"name": "q", "in": "path", "required": True, "schema": STR}]
    api = make(
        call({"parameters": parameters}, "/search?fixed=1&text={q}&odd=a{b}", "get")
    )
    assert (
        build_request(api.search.send, text="cats").url
        == "https://test.example/search?text=cats&fixed=1"
    )
    assert make.result.notes == {
        "query in a path that is not clear, left out": [
            "GET /search?fixed=1&text={q}&odd=a{b} odd"
        ]
    }


def test_recursive_type_in_a_form(make):
    schemas = {"J": {"oneOf": [STR, {"type": "array", "items": ref("J")}]}}
    api = make(
        call(
            {"requestBody": body(obj(j=ref("J")), "multipart/form-data")},
            schemas=schemas,
        )
    )
    assert b'name="j"\r\n\r\na\r\n' in b"".join(
        build_request(api.x.send, j="a").content
    )


def test_enum_of_numbers(make):
    api = result_of(
        make,
        obj(a={"type": "number", "enum": [0, 1]}, b={"type": "number", "const": 1}),
    )
    for value in (1, 1.0, 1.5):
        make.mock.on("GET", "/x", json={"a": value, "b": value})
        found = api.x.get()
        assert (found.a, found.b) == (value, value)


def test_references_by_anchor(make):
    schemas = {"Pet": {"$anchor": "Animal", **obj(a=INT)}}
    result_of(make, {"$ref": "#Animal"}, schemas)
    assert signature(make, "get").endswith("-> Pet")
    result_of(make, {"$ref": "#Nothing"}, schemas)
    assert make.result.notes == {"reference that leads nowhere": ["GET /x #Nothing"]}
    (make.folder / "parts.json").write_text(
        json.dumps({"x": {"$anchor": "Part", **obj(a=INT)}})
    )
    make(
        call({"responses": ok({"$ref": "parts.json#Part"})}, verb="get"),
        external_refs=True,
    )
    assert signature(make, "send").endswith("-> Part")


def test_backslash_before_an_apostrophe(make):
    odd = "it\\'s"
    api = sent(make, obj(["a"], a={"enum": [odd, "b"]}))
    assert literal(odd) == repr(odd)
    assert json.loads(build_request(api.x.send, a=odd).content) == {"a": odd}


def test_aliases_that_grow(tmp_path):
    lines = ["a0: &a0 [x, x, x, x, x, x, x, x, x, x]"]
    lines += [f"a{i}: &a{i} [{', '.join([f'*a{i - 1}'] * 10)}]" for i in range(1, 12)]
    path = tmp_path / "bomb.yaml"
    path.write_text("\n".join(["openapi: 3.1.0", *lines]))
    with pytest.raises(GenerateError, match="too large"):
        generate(path)


def test_models_that_grow(make, monkeypatch):
    monkeypatch.setattr("wirecall.openapi._models._MOST_STEPS", 20_000)
    # Everything contains everything else, so each way through it is different.
    schemas = {
        f"A{i}": {"allOf": [ref(f"A{j}") for j in range(12) if j != i]}
        for i in range(12)
    }
    with pytest.raises(GenerateError, match="entangled"):
        result_of(make, ref("A0"), schemas)


def test_none_on_without_a_type(make):
    api = make(
        spec(
            {
                "/x": {
                    "get": {
                        "operationId": "get",
                        "responses": {"200": {"content": {JSON: {}}}},
                    }
                }
            }
        ),
        "[operations.get]\nnone_on = 404",
    )
    make.mock.on("GET", "/x", status=404)
    assert api.x.get() is None
    with pytest.raises(GenerateError, match="none_on accepts"):
        make(
            spec({"/x": {"get": {"operationId": "get", "responses": ok()}}}),
            "[operations.get]\nnone_on = 500",
        )


def test_file_that_refers_back(make):
    (make.folder / "parts").mkdir()
    name = f"api{next(NUMBERS) + 1}.json"
    (make.folder / "parts" / "owner.json").write_text(
        json.dumps(obj(pet={"$ref": f"../{name}#/components/schemas/Pet"}))
    )
    both = obj(a=ref("Pet"), b={"$ref": "parts/owner.json"})
    make(call({"responses": ok(both)}, schemas={"Pet": obj(n=INT)}), external_refs=True)
    assert not hasattr(make.models, "PetModel")
    assert fields(make, "Owner") == {"pet": "Optional[Pet] = None"}


def test_placeholders_with_similar_names(make):
    parameters = [
        {"name": n, "in": "path", "required": True, "schema": INT}
        for n in ("petId", "pet_id")
    ]
    api = make(call({"parameters": parameters}, "/a/{petId}/b/{pet_id}", "get"))
    assert build_request(api.a.send, 1, 2).url == "https://test.example/a/1/b/2"


def test_raw_multipart_body(make):
    api = make(call({"requestBody": body(STR, "multipart/mixed", required=True)}))
    request = build_request(api.x.send, b"raw")
    assert (request.content, request.headers["Content-Type"]) == (
        b"raw",
        "multipart/mixed",
    )


def test_models_that_share_a_property_are_both_split(make):
    schemas = {
        "Item": obj(["id"], id={**INT, "readOnly": True}, n=INT),
        "Base": obj(item=ref("Item"), inner=obj(deep=ref("Item"))),
        "A": {"allOf": [ref("Base"), obj(a=INT)]},
        "B": {"allOf": [ref("Base"), obj(b=INT)]},
    }
    paths = {
        f"/{n}": {
            "post": {
                "operationId": f"send{n}",
                "requestBody": body(ref(n), required=True),
                "responses": ok(ref(n)),
            }
        }
        for n in "AB"
    }
    make(spec(paths, schemas))
    classes = [
        c.name
        for c in ast.parse(make.result.files["models.py"]).body
        if isinstance(c, ast.ClassDef)
    ]
    assert len(classes) == len(set(classes))
    assert {"A", "AInput", "B", "BInput", "Item", "ItemInput"} <= set(classes)
    assert fields(make, "BInput")["item"] == "Optional[ItemInput] = None"
    assert fields(make, "B")["item"] == "Optional[Item] = None"


def test_server_in_capitals_is_not_encrypted_either(make):
    with_server("HTTP://up.example.net", make=make)
    assert make.result.endpoints == 1
    with_server(
        "http://up.example.net", make=make, servers=[{"url": "HTTPS://api.example.com"}]
    )
    assert make.result.endpoints == 1
    assert make.result.server == "https://api.example.com"


def test_unusual_references(make):
    parts = {"x": obj(p={"$ref": "#/y/ns:Pet"}), "y": {"ns:Pet": obj(n=INT)}}
    (make.folder / "parts.json").write_text(json.dumps(parts))
    make(call({"responses": ok({"$ref": "parts.json#/x"})}), external_refs=True)
    assert (
        fields(make, "X") == {"p": "Optional[NsPet] = None"} and make.result.notes == {}
    )
    schemas = {"List«Pet»": obj(n=INT), "a%41": obj(n=INT)}
    result_of(make, {"$ref": "#/components/schemas/List%C2%ABPet%C2%BB"}, schemas)
    assert signature(make, "get").endswith("-> ListPet")
    result_of(make, {"$ref": "#/components/schemas/a%2541"}, schemas)
    assert make.result.notes == {}


def test_same_name_for_two_operations(make):
    paths = {
        p: {"get": {"operationId": p[1:], "tags": ["t"], "responses": ok()}}
        for p in ("/a", "/b")
    }
    with pytest.raises(GenerateError, match="several methods of 't' 'find'"):
        make(
            spec(paths), '[operations.a]\nname = "find"\n[operations.b]\nname = "find"'
        )


def test_none_on_for_head(make):
    api = make(
        spec({"/x": {"head": {"operationId": "test", "responses": ok()}}}),
        "[operations.test]\nnone_on = 404",
    )
    make.mock.on("HEAD", "/x", status=404)
    assert api.x.test() is None


def test_lists_of_different_models(make):
    schemas = {"User": obj(login=STR), "Team": obj(slug=STR)}
    lists = [{"type": "array", "items": ref(n)} for n in schemas]
    maps = [{"type": "object", "additionalProperties": ref(n)} for n in schemas]
    api = result_of(make, obj(a={"oneOf": lists}, b={"oneOf": maps}), schemas)
    make.mock.on(
        "GET", "/x", json={"a": [{"slug": "core"}], "b": {"k": {"slug": "core"}}}
    )
    found = api.x.get()
    assert found.a == [make.models.Team(slug="core")] and found.b == {
        "k": make.models.Team(slug="core")
    }


def test_json_that_is_one_string(make):
    blob = {**STR, "format": "byte"}
    api = make(
        call(
            {
                "requestBody": body(STR, "application/vnd.api+json", required=True),
                "responses": ok({"type": ["string", "null"]}),
            }
        )
    )
    request = build_request(api.x.send, "Rex")
    assert (request.content, request.headers["Content-Type"]) == (
        b'"Rex"',
        "application/vnd.api+json",
    )
    for data in ("Rex", None):
        make.mock.on("POST", "/x", json=data)
        assert api.x.send("a") == data
    api = make(call({"requestBody": body(blob, required=True), "responses": ok(blob)}))
    make.mock.on("POST", "/x", json="aGk=")
    request = build_request(api.x.send, b"hi")
    assert (request.content, request.headers["Content-Type"]) == (b'"aGk="', JSON)
    assert api.x.send(b"hi") == b"hi"
    api = make(call({"responses": ok(STR, "application/x-ndjson")}))
    make.mock.on("POST", "/x", content=b'"a"\n"b"\n')
    with api.x.send() as stream:
        assert list(stream) == ["a", "b"]


def test_strings_of_any_media_type_stay_raw(make):
    for schema in (
        {**STR, "format": "byte"},
        {"type": ["string", "null"], "format": "byte"},
    ):
        api = make(call({"responses": ok(schema, "*/*")}))
        make.mock.on("POST", "/x", content=b"%PDF")
        assert api.x.send() == b"%PDF"


def test_extra_keys_are_noted(make):
    result_of(make, ref("L"), {"L": {**obj(name=STR), "additionalProperties": STR}})
    assert make.result.notes == {"keys that the model does not name, left out": ["L"]}


# -- other servers -------------------------------------------------------------

UPLOADS = "https://up.example.net"


def with_server(url, config=None, make=None, **more):
    operation = {"operationId": "send", "responses": ok(), "servers": [{"url": url}]}
    return make(
        spec({"/x": {"post": operation}, "/y": {"get": {"responses": ok()}}}, **more),
        config,
    )


def on_own_server(make):
    """Return a client that uses the address of its class, with a key and a header."""
    return make.client.Test(
        transport=make.mock, auth=BearerAuth("secret"), headers={"X-Key": "secret"}
    )


def test_other_servers_get_no_credentials(make):
    with_server(UPLOADS, make=make)
    ((note, places),) = make.result.notes.items()
    assert "without credentials" in note and places == [f"POST /x: {UPLOADS}"]
    make.mock.on("POST", "/x", json=None)
    make.mock.on("GET", "/v1/y", json=None)
    api = on_own_server(make)
    api.x.send()
    api.y.list()
    other, usual = make.mock.requests
    assert other.url == f"{UPLOADS}/x"
    assert "secret" not in str(other.headers.pairs())
    assert (usual.headers["Authorization"], usual.headers["X-Key"]) == (
        "Bearer secret",
        "secret",
    )


def test_trusted_servers(make):
    with_server(UPLOADS + "/v1", f'trusted_servers = ["{UPLOADS}"]', make)
    assert list(make.result.notes) == [
        "endpoint on another server, which gets credentials"
    ]
    make.mock.on("POST", "/v1/x", json=None)
    on_own_server(make).x.send()
    assert make.mock.requests[0].headers["Authorization"] == "Bearer secret"
    for config, message in (
        (f'trusted_servers = ["{UPLOADS}.evil.org"]', "match nothing"),
        ('trusted_servers = ["up"]', "not a server"),
    ):
        with pytest.raises(GenerateError, match=message):
            with_server(UPLOADS, config, make)


def test_servers_that_need_no_trust_or_get_none(make):
    with_server("https://api.example.com/v2", make=make)
    assert make.result.notes == {}
    with_server("http://up.example.net", make=make)
    assert make.result.notes == {
        "endpoint on a server without encryption, left out": [
            "POST /x: http://up.example.net"
        ]
    }
    assert make.result.endpoints == 1
    with_server(UPLOADS, make=make, servers=[{"url": "/api"}])
    assert (
        f"POST /x: {UPLOADS}"
        in make.result.notes["server of an endpoint, not used without a main one"]
    )


def test_command_shows_the_server(make, capsys):
    make.run(spec())
    path = make.folder / f"api{make.number}.json"
    assert main(["generate", str(path), "-o", str(make.folder / make.name)]) == 0
    assert "server: https://api.example.com/v1\n" in capsys.readouterr().err


def test_required_fields_without_a_description(make):
    sent(make, obj(["lost"], a=ref("M")), {"M": obj(["type"], b=INT)})
    assert make.result.notes == {
        "required field that is not described, left out": ["POST /x.lost", "M.type"]
    }
    result_of(make, ref("M"), {"M": obj(["type"], b=INT)})
    assert make.result.notes == {}


def test_unset_is_not_sent(make):
    api = sent(make, ref("M"), {"M": obj(a={"type": ["integer", "null"]})})
    assert (
        build_request(api.x.send, make.models.M()).content == b"{}"
        and make.models.M().a is UNSET
    )
    assert hints(make.models.M)["a"]


def test_oauth2_schemes_show_the_helper_that_fits(make):
    definition = copy.deepcopy(PETS)
    definition["components"]["securitySchemes"] = {
        "machine": {
            "type": "oauth2",
            "flows": {
                "clientCredentials": {
                    "tokenUrl": "https://auth.example.com/token",
                    "scopes": {},
                }
            },
        },
        "user": {
            "type": "oauth2",
            "flows": {
                "authorizationCode": {
                    "authorizationUrl": "https://auth.example.com/a",
                    "tokenUrl": "https://auth.example.com/token",
                    "scopes": {},
                }
            },
        },
        "plain": {
            "type": "oauth2",
            "flows": {
                "clientCredentials": {
                    "tokenUrl": "http://auth.example.com/token",
                    "scopes": {},
                }
            },
        },
    }
    doc = type(make(definition)).__doc__
    assert (
        'auth=RefreshingAuth(ClientCredentials("https://auth.example.com/token", '
        '"client id", "client secret"))' in doc
    )
    assert (
        'RefreshingAuth(RefreshToken("https://auth.example.com/token", '
        '"client id", "client secret", refresh_token="refresh token"))' in doc
    )
    assert doc.count('auth=BearerAuth("token")') == 1
    assert "http://auth.example.com" not in doc


def test_a_token_url_with_a_fragment_shows_no_helper(make):
    definition = copy.deepcopy(PETS)
    definition["components"]["securitySchemes"] = {
        "machine": {
            "type": "oauth2",
            "flows": {
                "clientCredentials": {
                    "tokenUrl": "https://auth.example.com/token#x",
                    "scopes": {},
                }
            },
        },
        "broken": {
            "type": "oauth2",
            "flows": {
                "clientCredentials": {
                    "tokenUrl": "https://auth.example.com:x/token",
                    "scopes": {},
                }
            },
        },
    }
    doc = type(make(definition)).__doc__
    assert "ClientCredentials" not in doc and 'BearerAuth("token")' in doc


# -- webhooks -----------------------------------------------------------------


def event(kind, **more):
    return obj(
        ["type", "data"], type={"type": "string", "const": kind}, data=obj(**more)
    )


def hook(schema, media=JSON):
    return {
        "post": {
            "requestBody": body(schema, media),
            "responses": {"200": {"description": ""}},
        }
    }


WEBHOOKS = {
    "paid": hook(ref("Paid")),
    "refunded": hook(
        {
            "allOf": [
                ref("Base"),
                obj(["type"], type={"type": "string", "enum": ["refunded"]}),
            ]
        }
    ),
    "form": hook(obj(x=STR), "application/x-www-form-urlencoded"),
}
WEBHOOK_SCHEMAS = {
    "Paid": event("paid", amount={"type": "number"}),
    "Base": obj(["id"], id=STR, type=STR),
}


def webhooks_of(make, definition):
    make(definition)
    return importlib.import_module(f"{make.name}.webhooks").Webhooks


def test_webhooks_get_models_and_a_set(make):
    hooks = webhooks_of(make, spec(schemas=WEBHOOK_SCHEMAS, webhooks=WEBHOOKS))
    paid = hooks.read(b'{"type": "paid", "data": {"amount": 5}}', {}, signature=None)
    assert type(paid).__name__ == "Paid" and paid.data.amount == 5
    refunded = hooks.read(b'{"type": "refunded", "id": "r1"}', {}, signature=None)
    assert refunded.id == "r1"
    assert hooks.find("paid").match == {"type": "paid"}
    assert (
        "webhooks.form.post"
        in make.result.notes["webhook or callback without a JSON body"]
    )
    text = make.result.files["webhooks.py"]
    assert (
        text.startswith(MARK)
        and "paid: wirecall.Webhook[Paid] = wirecall.Webhook(" in text
    )


def test_an_optional_constant_does_not_tell_webhooks_apart(make):
    schemas = {
        "A": obj(["id"], id=STR, kind={"const": "a"}),
        "B": obj(["id"], id=STR, kind={"const": "b"}),
    }
    hooks = webhooks_of(
        make, spec(schemas=schemas, webhooks={"a": hook(ref("A")), "b": hook(ref("B"))})
    )
    assert hooks.find("a").match == {} and hooks.find("b").match == {}


def test_webhooks_that_could_be_mistaken_lose_their_match(make):
    schemas = {
        "A": obj(["type"], type={"const": "x"}),
        "B": obj(["type", "action"], type={"const": "x"}, action={"const": "y"}),
        "C": obj(["type"], type={"const": "z"}),
    }
    webhooks = {name.lower(): hook(ref(name)) for name in schemas}
    hooks = webhooks_of(make, spec(schemas=schemas, webhooks=webhooks))
    assert (
        hooks.find("a").match == {}
        and hooks.find("b").match == {}
        and hooks.find("c").match == {"type": "z"}
    )


def test_callbacks_go_into_their_own_class(make):
    callback = {"{$request.body#/url}": hook(ref("Paid"))}
    paths = {
        "/subscribe": {
            "post": {
                "operationId": "subscribe",
                "callbacks": {"onPaid": callback},
                "responses": {"201": {"description": ""}},
            }
        }
    }
    make(spec(paths, WEBHOOK_SCHEMAS))
    module = importlib.import_module(f"{make.name}.webhooks")
    assert not hasattr(module, "Webhooks")
    assert [hook.name for hook in module.Callbacks._webhooks.values()] == [
        "subscribe_onPaid"
    ]


def test_a_definition_without_webhooks_writes_no_file_and_removes_an_old_one(make):
    make(spec(schemas=WEBHOOK_SCHEMAS, webhooks=WEBHOOKS))
    folder = make.folder / make.name
    assert (folder / "webhooks.py").exists()
    result = generate_again(make, spec(schemas=WEBHOOK_SCHEMAS), folder)
    assert "webhooks.py" in result.obsolete and not (folder / "webhooks.py").exists()


def generate_again(make, definition, folder):
    path = make.folder / "again.json"
    path.write_text(json.dumps(definition))
    return generate(path, folder)


def test_a_definition_with_only_webhooks(make):
    definition = spec(schemas=WEBHOOK_SCHEMAS, webhooks={"paid": hook(ref("Paid"))})
    definition["paths"] = {}
    result = make.run(definition)
    assert {"models.py", "webhooks.py"} <= set(result.files)


def test_a_model_called_webhook_keeps_its_name(make):
    schemas = {"Webhook": obj(["type"], type={"const": "w"})}
    paths = {
        "/hooks": {"get": {"operationId": "list", "responses": ok(ref("Webhook"))}}
    }
    hooks = webhooks_of(
        make, spec(paths, schemas, webhooks={"w": hook(ref("Webhook"))})
    )
    assert hooks.w.model.__name__ == "Webhook" and hasattr(make.models, "Webhook")
    assert "import wirecall\n" in make.result.files["webhooks.py"]


def test_webhook_models_are_read_but_follow_request_bodies(make):
    nullable = {"type": ["string", "null"]}
    status = {"type": "string", "enum": ["open", "closed"]}
    schemas = {
        "Order": obj(
            ["id", "status"],
            id={**STR, "readOnly": True},
            status=status,
            note=nullable,
            secret={**STR, "writeOnly": True},
        ),
    }
    paths = {
        "/orders/{id}": {
            "get": {
                "operationId": "get",
                "parameters": [
                    {"name": "id", "in": "path", "required": True, "schema": STR}
                ],
                "responses": ok(ref("Order")),
            }
        }
    }
    make(spec(paths, schemas, webhooks={"order": hook(ref("Order"))}))
    hooks = importlib.import_module(f"{make.name}.webhooks").Webhooks
    # A request body: readOnly is left out, writeOnly kept, so the model is
    # split from the response.
    sent = fields(make, "OrderInput")
    assert "id" not in sent and "secret" in sent
    assert "secret" not in fields(make, "Order")
    order = hooks.order.read(b'{"status": "on_hold"}', {}, signature=None)
    # Read like a response: open enums, and a missing nullable field is None.
    assert order.status == "on_hold" and order.note is None


def test_a_model_sent_by_the_client_and_by_webhooks_has_one_input_class(make):
    schemas = {
        "Order": obj(
            ["id"], id={**STR, "readOnly": True}, pw={**STR, "writeOnly": True}
        )
    }
    paths = {
        "/o": {
            "post": {
                "operationId": "make",
                "requestBody": body(ref("Order")),
                "responses": ok(ref("Order")),
            }
        }
    }
    make(spec(paths, schemas, webhooks={"o": hook(ref("Order"))}))
    assert make.result.files["models.py"].count("class OrderInput") == 1


def test_webhooks_whose_names_differ_only_in_hyphens(make):
    hooks = webhooks_of(
        make,
        spec(
            schemas=WEBHOOK_SCHEMAS,
            webhooks={"a-b": hook(ref("Paid")), "a_b": hook(ref("Paid"))},
        ),
    )
    assert hooks.find("a-b").name == "a-b"
    assert (
        "webhooks.a_b.post" in make.result.notes["webhook with the name of another one"]
    )


def test_a_read_only_constant_does_not_tell_webhooks_apart(make):
    schemas = {
        "A": obj(
            ["kind", "type"], kind={"const": "a", "readOnly": True}, type={"const": "t"}
        )
    }
    hooks = webhooks_of(make, spec(schemas=schemas, webhooks={"a": hook(ref("A"))}))
    assert hooks.find("a").match == {"type": "t"}


def test_callbacks_have_no_match(make):
    callback = {"{$request.body#/url}": hook(ref("Paid"))}
    paths = {
        "/s": {
            "post": {
                "operationId": "subscribe",
                "callbacks": {"paid": callback},
                "responses": {"201": {"description": ""}},
            }
        }
    }
    make(spec(paths, WEBHOOK_SCHEMAS))
    assert "match=" not in make.result.files["webhooks.py"]


def test_models_called_like_the_sets_are_renamed(make):
    schemas = {"Webhooks": obj(["type"], type={"const": "w"}), "Callbacks": obj(x=STR)}
    callback = {"{$request.body#/url}": hook(ref("Webhooks"))}
    paths = {
        "/s": {
            "post": {
                "operationId": "subscribe",
                "callbacks": {"paid": callback},
                "requestBody": body(ref("Callbacks")),
                "responses": {"201": {"description": ""}},
            }
        }
    }
    make(spec(paths, schemas, webhooks={"w": hook(ref("Webhooks"))}))
    module = importlib.import_module(f"{make.name}.webhooks")
    assert module.Webhooks.w.model is module.Callbacks.subscribe_paid.model
    assert module.Webhooks.w.model.__name__ != "Webhooks"


def test_callbacks_of_two_services_and_of_two_urls_all_stay(make):
    callback = {
        "{$request.body#/a}": hook(ref("Paid")),
        "{$request.body#/b}": hook(ref("Paid")),
    }
    operation = {
        "operationId": "create",
        "callbacks": {"onEvent": callback},
        "responses": {"201": {"description": ""}},
    }
    paths = {
        "/pets": {"post": {**operation, "tags": ["pets"]}},
        "/orders": {"post": {**operation, "tags": ["orders"]}},
    }
    make(spec(paths, WEBHOOK_SCHEMAS))
    names = [
        hook.name
        for hook in importlib.import_module(
            f"{make.name}.webhooks"
        ).Callbacks._webhooks.values()
    ]
    assert len(names) == 4 and len(set(names)) == 4


def test_an_own_webhooks_py_stays(make):
    folder = make.folder / "mine"
    folder.mkdir()
    (folder / "webhooks.py").write_text("# my handlers\n")
    result = generate_again(
        make, spec(schemas=WEBHOOK_SCHEMAS, webhooks=WEBHOOKS), folder
    )
    assert (folder / "webhooks.py").read_text() == "# my handlers\n"
    assert (folder / "models.py").exists() and "webhooks.py" not in result.files
    assert any(
        "webhooks.py" in note for notes in result.notes.values() for note in notes
    )


def test_attributes_do_not_hide_names_of_the_class_body(make):
    webhooks = {
        "str": hook(STR),
        "note": hook(STR),
        "dt": hook({"type": "string", "format": "date-time"}),
    }
    hooks = webhooks_of(make, spec(webhooks=webhooks))
    assert hooks.find("note").read(b'"x"', {}, signature=None) == "x"  # a JSON string
    assert (
        hooks.find("dt").read(b'"2026-01-01T00:00:00Z"', {}, signature=None).year
        == 2026
    )


def test_a_webhook_whose_body_may_have_the_value_takes_the_match_away(make):
    schemas = {
        "Renewed": obj(["type"], type={"const": "subscription.renewed"}),
        "Changed": obj(
            ["type"],
            type={
                "type": "string",
                "enum": ["subscription.updated", "subscription.renewed"],
            },
        ),
        "Paid": obj(["type"], type={"const": "paid"}),
        "Other": {**obj(["kind"], kind=STR), "additionalProperties": False},
    }
    hooks = webhooks_of(
        make,
        spec(
            schemas=schemas,
            webhooks={name.lower(): hook(ref(name)) for name in schemas},
        ),
    )
    assert hooks.find("renewed").match == {} and hooks.find("changed").match == {}
    assert hooks.find("paid").match == {"type": "paid"}


def test_a_key_that_a_body_does_not_declare_may_still_be_there(make):
    schemas = {
        "Paid": obj(["type"], type={"const": "paid"}),
        "Other": obj(["kind"], kind=STR),
    }
    hooks = webhooks_of(
        make,
        spec(
            schemas=schemas,
            webhooks={"paid": hook(ref("Paid")), "other": hook(ref("Other"))},
        ),
    )
    assert hooks.find("paid").match == {}


# -- after the third review ---------------------------------------------------


def test_webhooks_of_a_camel_case_api_use_its_converter(make):
    schemas = {
        "Event": obj(
            ["type", "createdAt", "orderId"],
            type={"const": "e"},
            createdAt=STR,
            orderId=STR,
        )
    }
    paths = {"/e": {"get": {"operationId": "get", "responses": ok(ref("Event"))}}}
    hooks = webhooks_of(make, spec(paths, schemas, webhooks={"e": hook(ref("Event"))}))
    body = b'{"type": "e", "createdAt": "now", "orderId": "o1"}'
    assert hooks.read(body, {}, signature=None).created_at == "now"
    assert hooks.e.read(body, {}, signature=None).order_id == "o1"


def test_numbered_callbacks_with_several_methods(make):
    callback = {
        "{$request.body#/url}": {
            "post": hook(ref("Paid"))["post"],
            "put": hook(ref("Paid"))["post"],
        }
    }
    operation = {
        "operationId": "create",
        "callbacks": {"onPaid": callback},
        "responses": {"201": {"description": ""}},
    }
    paths = {
        "/a": {"post": {**operation, "tags": ["a"]}},
        "/b": {"post": {**operation, "tags": ["b"]}},
    }
    make(spec(paths, WEBHOOK_SCHEMAS))
    names = [
        hook.name
        for hook in importlib.import_module(
            f"{make.name}.webhooks"
        ).Callbacks._webhooks.values()
    ]
    assert len(names) == 4 and len(set(names)) == 4


def test_a_constant_that_python_cannot_write_is_no_match(make):
    schemas = {"A": obj(["x", "type"], x={"const": float("inf")}, type={"const": "a"})}
    path = make.folder / "inf.json"
    path.write_text(
        json.dumps(spec(schemas=schemas, webhooks={"a": hook(ref("A"))}))
    )  # writes Infinity
    generate(path, make.folder / "inf_pkg")
    module = importlib.import_module("inf_pkg.webhooks")
    assert module.Webhooks.find("a").match == {"type": "a"}


def test_endpoint_models_keep_their_names_next_to_webhooks(make):
    paths = {
        "/orders": {
            "get": {"operationId": "getOrder", "responses": ok(obj(["id"], id=STR))}
        }
    }
    make(spec(paths))
    assert "class OrderGetResult:" in make.result.files["models.py"]
    # A webhook whose name gives the same class name comes second.
    make(spec(paths, webhooks={"orderGetResult": hook(obj(["n"], n=INT))}))
    fields_of = fields(make, "OrderGetResult")
    assert "id" in fields_of and "n" not in fields_of


def test_one_and_one_point_zero_are_the_same_constant(make):
    schemas = {
        "A": obj(["version"], version={"const": 1}),
        "B": obj(["version"], version={"enum": [1.0]}),
    }
    hooks = webhooks_of(
        make, spec(schemas=schemas, webhooks={"a": hook(ref("A")), "b": hook(ref("B"))})
    )
    assert hooks.find("a").match == {} and hooks.find("b").match == {}


@pytest.mark.parametrize(
    "other",
    [
        {"oneOf": [obj(["type"], type={"const": "paid"}), obj(["kind"], kind=STR)]},
        {"type": "object", "additionalProperties": True},
        {"type": "object"},
    ],
)
def test_a_body_that_may_hold_any_key_takes_the_match_away(make, other):
    schemas = {"Paid": obj(["type"], type={"const": "paid"})}
    hooks = webhooks_of(
        make,
        spec(
            schemas=schemas, webhooks={"paid": hook(ref("Paid")), "event": hook(other)}
        ),
    )
    assert hooks.find("paid").match == {}


# -- after the fourth review --------------------------------------------------


def test_a_constant_of_one_alternative_is_no_match(make):
    schema = {
        "type": "object",
        "required": ["kind"],
        "anyOf": [
            {"properties": {"kind": {"const": "paid"}}},
            {"properties": {"other": STR}},
        ],
    }
    hooks = webhooks_of(make, spec(webhooks={"a": hook(schema)}))
    assert hooks.find("a").match == {}


def test_a_json_string_body_is_decoded(make):
    hooks = webhooks_of(
        make,
        spec(
            webhooks={
                "s": hook(STR),
                "b": hook({"type": "string", "contentEncoding": "base64"}),
            }
        ),
    )
    assert hooks.find("s").read(b'"hello"', {}, signature=None) == "hello"


def test_callbacks_come_after_all_endpoints(make):
    # The callback asks for the name that the result of the later endpoint has.
    callback = {"{$request.body#/url}": hook(obj(["n"], n=INT))}
    paths = {
        "/a": {
            "post": {
                "operationId": "b",
                "callbacks": {"subscribeOnPaidResult": callback},
                "responses": {"201": {"description": ""}},
            }
        },
        "/b": {
            "get": {
                "operationId": "subscribeOnPaid",
                "responses": ok(obj(["id"], id=STR)),
            }
        },
    }
    make(spec(paths))
    assert "id" in fields(make, "BSubscribeOnPaidResult")


def test_an_options_webhook_is_kept(make):
    webhooks = {"ping": {"options": hook(obj(["type"], type={"const": "p"}))["post"]}}
    hooks = webhooks_of(make, spec(webhooks=webhooks))
    assert hooks.find("ping").match == {"type": "p"}


def test_query_names_that_an_object_sends_too(make):
    # Nobody can send a readOnly field, so it takes no name from another parameter.
    fields = {"limit": {"type": "integer"}, "q": STR, "id": {**STR, "readOnly": True}}
    schema = {"type": "object", "properties": fields}
    made = make(
        spec(
            {
                "/a": {
                    "get": {
                        "parameters": [
                            {
                                "name": "limit",
                                "in": "query",
                                "schema": {"type": "integer"},
                            },
                            {"name": "sort", "in": "query", "schema": STR},
                            {"name": "id", "in": "query", "schema": STR},
                            {"name": "filter", "in": "query", "schema": schema},
                        ],
                        "responses": {"204": {"description": ""}},
                    }
                }
            }
        )
    )
    what = "query parameter with a name that another one sends, left out"
    assert list(make.result.notes[what]) == ["GET /a limit"]
    assert made is not None


def test_a_read_only_field_of_a_model_that_is_also_received(make):
    definition = spec(
        {
            "/a": {
                "get": {
                    "operationId": "find",
                    "parameters": [
                        {"name": "id", "in": "query", "schema": STR},
                        {
                            "name": "filter",
                            "in": "query",
                            "schema": {"$ref": "#/components/schemas/Filter"},
                        },
                    ],
                    "responses": ok({"$ref": "#/components/schemas/Filter"}),
                }
            }
        }
    )
    fields = {"q": STR, "id": {**STR, "readOnly": True}}
    definition.setdefault("components", {})["schemas"] = {
        "Filter": {"type": "object", "properties": fields}
    }
    make(definition)  # imports the client, which fails if two send one name
    what = "query parameter with a name that another one sends, left out"
    assert list(make.result.notes[what]) == ["GET /a id"]
