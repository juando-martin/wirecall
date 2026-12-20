# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Mistakes that mypy and pyright must report, one on each marked line."""
# pyright: strict

from wirecall import (
    GET,
    AsyncClient,
    AsyncLines,
    AsyncService,
    Client,
    HttpxTransport,
    Service,
    build_request,
    service,
)


class Pets(Service, path="/pet"):
    client: "PetStore"

    @GET("/{pet_id}")
    def get(self, pet_id: int) -> str: ...

    @GET("/x", timeuot=3)  # error
    def misspelt(self) -> None: ...

    @GET("/y", request_rate_limit=10)  # error
    def unlimited(self) -> None: ...

    def helper(self) -> str:
        return str(self.client.new_trace())  # error


class PetStore(Client):
    pets = service(Pets)


def use(api: PetStore) -> None:
    api.pets.get("one")  # error
    api.pets.get()  # error
    number: int = api.pets.get(1)  # error
    api.with_options(timeuot=3)  # error
    build_request(api.pets.get, "one")  # error
    print(number)


class AsyncPets(AsyncService, path="/pet"):
    @GET("/{pet_id}")
    async def get(self, pet_id: int) -> str: ...

    @GET("/log")
    def log(self) -> AsyncLines: ...


class AsyncPetStore(AsyncClient):
    pets = service(AsyncPets)


async def use_async(api: AsyncPetStore) -> None:
    await api.pets.get("one")  # error
    text: str = api.pets.get(1)  # error
    AsyncPetStore("", transport=HttpxTransport())  # error
    with api.pets.log():  # error
        print(text)
    await api.pets.log()  # error
