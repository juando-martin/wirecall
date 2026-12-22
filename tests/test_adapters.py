# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Clients built on the pydantic and cattrs converters."""

import datetime as dt
import json
from typing import Dict, List, Optional

import attrs
import pydantic
import pytest
from cattrs.gen import make_dict_structure_fn, make_dict_unstructure_fn, override
from cattrs.preconf.json import make_converter

from wirecall import (
    GET,
    PATCH,
    POST,
    Client,
    DecodeError,
    Stream,
    build_request,
    camel_case,
)
from wirecall.cattrs import CattrsConverter
from wirecall.pydantic import PydanticConverter


class Model(pydantic.BaseModel):
    id: int
    when: Optional[dt.date] = None
    page_size: int = pydantic.Field(1, alias="pageSize")


@attrs.define
class Attrs:
    id: int
    when: Optional[dt.date] = None
    page_size: int = 1


def cattrs_converter():
    converter = make_converter()
    names = {"page_size": override(rename="pageSize")}
    converter.register_structure_hook(
        Attrs, make_dict_structure_fn(Attrs, converter, **names)
    )
    converter.register_unstructure_hook(
        Attrs, make_dict_unstructure_fn(Attrs, converter, **names)
    )
    return CattrsConverter(converter, camel_case)


def client(tp, own):
    class Api(Client):
        converter = own

        @GET("/x")
        def get(self, max_items: int = 5) -> tp: ...

        @GET("/all")
        def all(self) -> Dict[str, List[tp]]: ...

        @GET("/stream")
        def stream(self) -> Stream[tp]: ...

        @POST("/x")
        def add(self, item: tp) -> Optional[tp]: ...

        @PATCH("/x")
        def patch(self, item: tp) -> None: ...

    return Api


@pytest.mark.parametrize(
    "tp, converter",
    [(Model, PydanticConverter(camel_case)), (Attrs, cattrs_converter())],
)
def test_adapter(mock, tp, converter):
    api = client(tp, converter)("http://api", transport=mock)
    data = {"id": 1, "when": "2026-12-19", "pageSize": 3}
    mock.on("GET", "/x", json=data).on("GET", "/all", json={"a": [data]}).on(
        "POST", "/x"
    )
    mock.on("GET", "/stream", content=json.dumps(data).encode() + b"\n{}\n")
    item = api.get()
    assert (item.id, item.when, item.page_size) == (1, dt.date(2026, 12, 19), 3)
    assert mock.requests[0].url.endswith("?maxItems=5")
    assert api.all() == {"a": [item]}
    assert json.loads(build_request(api.add, item).content) == data
    assert api.add(item) is None
    stream = api.stream()
    assert next(stream) == item
    with pytest.raises(DecodeError, match="Api.stream: line 2"):
        next(stream)
    mock.on("GET", "/x", json={"id": "nope"})
    with pytest.raises(DecodeError, match="Api.get.*id"):
        api.get()


def test_pydantic_partial_and_none():
    api = client(Model, PydanticConverter())("http://api", transport=object())
    assert json.loads(build_request(api.patch, Model(id=1, when=None)).content) == {
        "id": 1,
        "when": None,
    }
    api = client(Model, PydanticConverter(exclude_none=True))(
        "http://api", transport=object()
    )
    assert json.loads(build_request(api.add, Model(id=1)).content) == {
        "id": 1,
        "pageSize": 1,
    }


class Opaque:
    pass


@pytest.mark.parametrize("converter", [PydanticConverter(), CattrsConverter()])
def test_unknown_types_fail_at_import(converter):
    with pytest.raises(TypeError, match="Api.get"):
        client(Opaque, converter)
