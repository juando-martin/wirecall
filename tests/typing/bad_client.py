# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""Mistakes that mypy and pyright must report, one on each marked line."""
# pyright: strict

from wirecall import GET, Client, Service, build_request, service


class Pets(Service, path="/pet"):
    client: "PetStore"

    @GET("/{pet_id}")
    def get(self, pet_id: int) -> str: ...

    @GET("/x", timeuot=3)  # error
    def misspelt(self) -> None: ...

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
