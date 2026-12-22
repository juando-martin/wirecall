# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""The built-in converter."""

import datetime as dt
import decimal
import enum
import json
import uuid
from collections import namedtuple
from dataclasses import dataclass, field
from typing import (
    Annotated,
    Any,
    Dict,
    FrozenSet,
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
    UNSET,
    Converter,
    Discriminator,
    JsonName,
    JsonObject,
    StructureError,
    Unset,
    camel_case,
)

D = decimal.Decimal
T = TypeVar("T")


def read(data, tp, **options):
    converter = Converter(**options)
    converter.check(tp)
    return converter.structure(converter.load_json(json.dumps(data).encode(), tp), tp)


def send(obj, partial=False, **options):
    converter = Converter(**options)
    return json.loads(converter.dump_json(converter.unstructure(obj, partial=partial)))


class Size(enum.IntEnum):
    BIG = 1


@dataclass
class Tag:
    id: int
    name: Optional[str] = None


@dataclass
class Pet:
    id: int
    photo_urls: List[str] = field(default_factory=list)
    tags: List[Tag] = field(default_factory=list)
    kind: Annotated[str, JsonName("petKind")] = "dog"
    limit: Optional[int] = 10
    owner: Optional[str] = None


@dataclass
class Page(Generic[T]):
    items: List[T]


@pytest.mark.parametrize(
    "data, tp, value",
    [
        (1, int, 1),
        (1, float, 1.0),
        (1.5, float, 1.5),
        (True, bool, True),
        ("2026-12-19", dt.date, dt.date(2026, 12, 19)),
        (
            "2026-12-19T10:00:00Z",
            dt.datetime,
            dt.datetime(2026, 12, 19, 10, tzinfo=dt.UTC),
        ),
        ("10:30:00", dt.time, dt.time(10, 30)),
        ("1.10", D, D("1.10")),
        (str(uuid.UUID(int=5)), uuid.UUID, uuid.UUID(int=5)),
        ("YWI=", bytes, b"ab"),
        (1, Size, Size.BIG),
        ("a", Literal["a", "b"], "a"),
        ([1, 2], List[int], [1, 2]),
        ([1, 2], Tuple[int, ...], (1, 2)),
        ([1, "a"], Tuple[int, str], (1, "a")),
        ([1, 1], Set[int], {1}),
        ([1], FrozenSet[int], frozenset({1})),
        ({"a": 1}, Dict[str, int], {"a": 1}),
        ({"5": 1}, Dict[int, int], {5: 1}),
        (None, Optional[int], None),
        (5, Union[int, str], 5),
        (5, Union[int, float], 5),
        ({"a": [1.5]}, Any, {"a": [1.5]}),
        ({"items": [{"id": 1}]}, Page[Tag], Page([Tag(1)])),
        (5, "int | None", 5),
    ],
)
def test_reads(data, tp, value):
    if tp == "int | None":
        tp = int | None
    result = read(data, tp)
    assert result == value and type(result) is type(value)


@pytest.mark.parametrize(
    "data, tp, message",
    [
        ("5", int, "expected int, got str"),
        (True, int, "expected int, got bool"),
        (1.0, int, "expected int, got float"),
        (1, bool, "expected bool, got int"),
        (1, str, "expected str, got int"),
        (None, int, "expected int, got null"),
        ({}, List[int], "expected array, got object"),
        ([1], Tuple[int, int], "expected 2 items, got 1"),
        ("x", Literal["a"], "expected one of 'a', got str"),
        (
            {"id": 1, "tags": [{"id": 1}, {"id": "x"}]},
            Pet,
            r"\.tags\[1\]\.id: expected int",
        ),
        ({}, Pet, r"\.id: missing"),
        ({"a": "x"}, Dict[str, int], r"\['a'\]: expected int"),
        ("nope", dt.date, "expected date"),
        ("***", bytes, "base64"),
        (2, Size, "not a value of Size"),
        ([], Union[int, str], "expected one of int, str"),
    ],
)
def test_rejects(data, tp, message):
    with pytest.raises(StructureError, match=message):
        read(data, tp)


def test_decimals_keep_their_digits():
    converter = Converter()

    @dataclass
    class Price:
        amount: D
        rate: float
        extra: Any

    raw = b'{"amount": 0.10000000000000000001, "rate": 1.5, "extra": [2.5]}'
    price = converter.structure(converter.load_json(raw, Price), Price)
    assert price == Price(D("0.10000000000000000001"), 1.5, [2.5])
    assert type(price.rate) is float and type(price.extra[0]) is float
    assert send(D("1.10")) == "1.10"
    assert send(D("1.10"), decimal_as_number=True) == 1.1


def test_coerce():
    assert read("3", int, coerce=True) == 3
    assert read("true", bool, coerce=True) is True
    assert read("1.5", float, coerce=True) == 1.5
    assert read("3", Union[int, str], coerce=True) == "3"
    for data in ("1.5", 1.5, "x"):
        with pytest.raises(StructureError):
            read(data, int, coerce=True)


def test_unknown_keys():
    assert read({"id": 1, "x": 2}, Tag) == Tag(1)
    with pytest.raises(StructureError, match=r"\.x: unknown key"):
        read({"id": 1, "x": 2}, Tag, unknown="error")


def test_names_and_none():
    pet = Pet(1, ["u"], [Tag(2)], limit=None)
    assert send(pet, field_name=camel_case) == {
        "id": 1,
        "photoUrls": ["u"],
        "tags": [{"id": 2}],
        "petKind": "dog",
        "limit": None,
    }
    assert send(Tag(1), omit_none=False) == {"id": 1, "name": None}
    assert read(
        {"id": 1, "photoUrls": ["u"], "petKind": "cat"}, Pet, field_name=camel_case
    ) == Pet(1, ["u"], kind="cat")


def test_required_nullable_field_round_trips():
    @dataclass
    class M:
        a: Optional[int]

    assert send(M(None)) == {"a": None}
    assert read(send(M(None)), M) == M(None)


def test_unset():
    @dataclass
    class Patch:
        name: Union[str, Unset] = UNSET
        status: Union[str, None, Unset] = UNSET

    assert send(Patch()) == {}
    assert send(Patch(status=None), partial=True) == {"status": None}
    assert read({}, Patch) == Patch()


def test_dicts_are_kept_as_they_are():
    assert send(
        {"a_b": None, 5: dt.date(2026, 1, 1), "t": Tag(1)}, field_name=camel_case
    ) == {
        "a_b": None,
        "5": "2026-01-01",
        "t": {"id": 1},
    }


def test_nan_is_rejected():
    with pytest.raises(ValueError):
        send(float("nan"))


def test_typed_dict():
    class Movie(TypedDict):
        the_title: str
        year: NotRequired[int]

    assert read({"the_title": "x"}, Movie, field_name=camel_case) == {"the_title": "x"}
    with pytest.raises(StructureError, match=r"\.the_title: missing"):
        read({"year": 1}, Movie)
    with pytest.raises(StructureError, match=r"\.year: expected int"):
        read({"the_title": "x", "year": "y"}, Movie)


def test_json_object():
    obj = read({"a": {"b": [{"c": 1}]}, "items": 2}, JsonObject)
    assert obj.a.b[0].c == 1 and obj["items"] == 2 and "a" in obj
    assert send(obj) == {"a": {"b": [{"c": 1}]}, "items": 2}
    with pytest.raises(AttributeError, match="no key"):
        obj.nope
    with pytest.raises(TypeError):
        obj["a"] = 1


# -- annotated classes --------------------------------------------------------


class Plain:
    id: int
    name: Annotated[str, JsonName("theName")] = "x"
    _cache: Dict[str, Any]


class WithInit:
    id: int

    def __init__(self, id: int, verbose: bool = False) -> None:
        if id < 0:
            raise ValueError("id must not be negative")
        self.id = id


def test_annotated_classes():
    plain = read({"id": 1}, Plain)
    assert (plain.id, plain.name) == (1, "x")
    assert send(plain) == {"id": 1, "theName": "x"}
    assert send(read({"id": 3}, WithInit)) == {"id": 3}
    with pytest.raises(StructureError, match="must not be negative"):
        read({"id": -1}, WithInit)
    with pytest.raises(StructureError, match=r"\.id: missing"):
        read({}, Plain)


def test_classes_that_cannot_be_converted():
    class Nothing:
        pass

    class Mismatch:
        id: int

        def __init__(self, other: int) -> None: ...

    class Extra:
        id: int

        def __init__(self, id: int, needed: int) -> None: ...

    Point = namedtuple("Point", "x")
    for cls, message in [
        (Nothing, "no annotated fields"),
        (Mismatch, "'id'"),
        (Extra, "'needed'"),
        (Point, "NamedTuple"),
        (T, "not filled in"),
    ]:
        with pytest.raises(TypeError, match=message):
            Converter().check(cls)
    with pytest.raises(TypeError, match="no annotated fields"):
        Converter().unstructure(Nothing())


# -- hooks and unions ---------------------------------------------------------


class Animal:
    pass


@dataclass
class Cat(Animal):
    kind: Literal["cat"]
    lives: int = 9


@dataclass
class Dog(Animal):
    kind: Literal["dog"]
    name: str = ""


@dataclass
class ByKeysA:
    a: int
    same: int = 0


@dataclass
class ByKeysB:
    b: int
    same: int = 0


@dataclass
class Loose:
    same: int = 0


def test_hooks():
    converter = Converter()
    converter.register_structure_hook(Tag, lambda data, tp: Tag(int(data)))
    converter.register_unstructure_hook(Tag, lambda tag: str(tag.id))
    assert converter.structure(["7"], List[Tag]) == [Tag(7)]
    assert converter.unstructure([Tag(7)]) == ["7"]
    assert converter.to_param(Tag(7)) == "7"
    with pytest.raises(StructureError, match=r"\[0\]: ValueError"):
        converter.structure(["x"], List[Tag])
    converter.register_subclass_resolver(
        Animal, lambda data: {"cat": Cat, "dog": Dog}[data["kind"]]
    )
    converter.check(Animal)
    assert converter.structure({"kind": "cat"}, Animal) == Cat("cat")
    with pytest.raises(StructureError):
        converter.structure({"kind": "cow"}, Animal)


def test_unions_of_models():
    assert read({"kind": "dog", "name": "Rex"}, Union[Cat, Dog]) == Dog("dog", "Rex")
    assert read(
        {"kind": "dog"}, Annotated[Union[Cat, Dog], Discriminator("kind")]
    ) == Dog("dog")
    assert read({"b": 1}, Union[ByKeysA, ByKeysB]) == ByKeysB(1)
    assert (
        read(None, Optional[Annotated[Union[Cat, Dog], Discriminator("kind")]]) is None
    )
    with pytest.raises(StructureError, match="no model for 'cow'"):
        read({"kind": "cow"}, Annotated[Union[Cat, Dog], Discriminator("kind")])
    with pytest.raises(StructureError, match=r"\.lives"):
        read({"kind": "cat", "lives": "x"}, Union[Cat, Dog])
    with pytest.raises(StructureError, match=r"\.id: expected int"):
        read({"id": "x"}, Union[Tag, List[Tag]])


@pytest.mark.parametrize(
    "tp, message",
    [
        (Union[ByKeysA, Loose], "cannot tell ByKeysA, Loose apart"),
        (Union[str, dt.datetime], "put datetime first"),
        (Union[str, uuid.UUID], "put UUID first"),
        (Union[str, Literal["a"]], "first"),
        (Union[float, int], "put int first"),
        (Union[dt.datetime, dt.date], "put date first"),
        (Union[Dict[str, Any], Tag], "put Tag first"),
        (Annotated[Union[ByKeysA, ByKeysB], Discriminator("kind")], "no Literal field"),
    ],
)
def test_ambiguous_unions(tp, message):
    with pytest.raises(TypeError, match=message):
        Converter().check(tp)
    with pytest.raises(TypeError, match="Holder.value"):
        Converter().check(
            dataclass(type("Holder", (), {"__annotations__": {"value": tp}}))
        )
    if "no Literal" not in message:
        Converter().check_send(tp)


def test_ordered_unions_work():
    assert read("2026-12-19", Union[dt.datetime, str]) == dt.datetime(2026, 12, 19)
    assert read("hello", Union[dt.datetime, str]) == "hello"
    assert read(5, Union[Literal["all"], int]) == 5


# -- pydantic -----------------------------------------------------------------


class Inner(pydantic.BaseModel):
    x: Optional[int] = None


class Model(pydantic.BaseModel):
    id: int
    the_name: str = pydantic.Field("n", alias="theName")
    limit: Optional[int] = 10
    owner: Optional[str] = None
    inner: List[Inner] = []


def test_pydantic():
    model = read({"id": 1, "theName": "Rex"}, Model)
    assert model.the_name == "Rex"
    model = Model(id=1, limit=None, inner=[Inner(), Inner(x=1)])
    assert send(model) == {
        "id": 1,
        "theName": "n",
        "limit": None,
        "inner": [{}, {"x": 1}],
    }
    assert send(Model(id=1, owner=None), partial=True) == {"id": 1, "owner": None}
    assert send({"m": Inner(x=2)}) == {"m": {"x": 2}}
    with pytest.raises(StructureError, match=r"\.inner\[0\]\.x"):
        read({"id": 1, "inner": [{"x": "a"}]}, Model)


def test_recursive_model():
    converter = Converter()
    converter.check(Node)
    assert converter.structure({"next": {"next": None}}, Node) == Node(Node(None))


@dataclass
class Node:
    next: Optional["Node"] = None


def test_models_are_checked_once(monkeypatch):
    converter, checked = Converter(), []
    original = Converter._model
    monkeypatch.setattr(
        Converter, "_model", lambda self, tp: checked.append(tp) or original(self, tp)
    )
    converter.check(Node)
    first = len(checked)
    converter.check(List[Node])
    assert first and len(checked) == first


def test_failed_check_is_not_remembered():
    @dataclass
    class Inner:
        value: complex

    @dataclass
    class Outer:
        inner: Inner

    converter = Converter()
    for _ in range(2):
        with pytest.raises(TypeError, match="Outer.inner"):
            converter.check(Outer)
    converter.register_structure_hook(complex, lambda data, tp: complex(data))
    converter.check(Outer)


def test_hook_makes_checks_run_again():
    @dataclass
    class A:
        x: int

    @dataclass
    class B:
        x: int

    @dataclass
    class Holder:
        value: A

    converter = Converter()
    converter.check(Holder)
    assert converter._checked[True]
    converter.register_subclass_resolver(B, lambda data: B)
    assert not converter._checked[True]
