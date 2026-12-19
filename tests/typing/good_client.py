# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""A client that must pass mypy and pyright in strict mode."""
# pyright: strict

from dataclasses import dataclass
from typing import Any, Dict, Generator, Generic, List, Optional, TypeVar, assert_type

from wirecall import (
    GET,
    HTTP,
    INJECTED,
    POST,
    Body,
    Client,
    Form,
    Header,
    Lines,
    Request,
    Response,
    Retry,
    Service,
    Stream,
    WithResponse,
    build_request,
    service,
    verb,
)

T = TypeVar("T")
PROPFIND = verb("PROPFIND", idempotent=True)


@dataclass
class Pet:
    id: int
    name: str


class Crud(Service, Generic[T]):
    @GET("/{id}", none_on=404)
    def get(self, id: int) -> Optional[T]: ...

    @POST()
    def add(self, item: Body[T]) -> T: ...


class Pets(Crud[Pet], path="/pet"):
    client: "PetStore"
    timeout = 10
    retry = Retry(attempts=2)

    @GET("/findByStatus")
    def find_by_status(self, status: List[str]) -> List[Pet]: ...

    @GET("/{pet_id}", timeout=(1, 2))
    def find(
        self, pet_id: int, *, request: Request = INJECTED
    ) -> Generator[Request, Response, Optional[Pet]]:
        response = yield request
        if response.status_code == 404:
            return None
        return response.parse(Pet)

    @GET("/inventory")
    def inventory(
        self, *, request: Request = INJECTED
    ) -> Generator[Request, Response, Dict[str, int]]:
        request.headers["X-Trace-Id"] = self.client.new_trace_id()
        return (yield request).parse(Dict[str, int])

    @POST("/{pet_id}")
    def rename(
        self, pet_id: int, name: Form[str], x_trace: Header[str] = "1"
    ) -> None: ...

    @GET("/log")
    def log(self) -> Lines: ...

    @GET("/all")
    def all(self) -> Stream[Pet]: ...

    @PROPFIND("/{pet_id}")
    def props(self, pet_id: int) -> WithResponse[bytes]: ...

    @HTTP("PURGE", "/{pet_id}")
    def purge(self, pet_id: int) -> None: ...


class PetStore(Client):
    pets = service(Pets)

    def new_trace_id(self) -> str:
        return "1"

    def send(self, request: Request, *, stream: bool) -> Response:
        return super().send(request, stream=stream)


def use(api: PetStore) -> None:
    assert_type(api.pets, Pets)
    assert_type(api.pets.get(1), Optional[Pet])
    assert_type(api.pets.add(Pet(1, "Rex")), Pet)
    assert_type(api.pets.find(pet_id=1), Optional[Pet])
    assert_type(api.pets.find_by_status(["sold"]), List[Pet])
    assert_type(api.pets.inventory(), Dict[str, int])
    assert_type(api.pets.rename(1, name="Rex"), None)
    with api.pets.log() as lines:
        for line in lines:
            assert_type(line, str)
    with api.pets.all() as pets:
        assert_type(next(pets), Pet)
    assert_type(api.pets.props(1).data, bytes)
    assert_type(api.with_options(timeout=3, retry=None), PetStore)
    assert_type(api.request("GET", "/pet/1", returns=Pet), Pet)
    untyped: Any = api.request("GET", "/pet/1")
    assert_type(build_request(api.pets.get, 1), Request)
    print(untyped)
