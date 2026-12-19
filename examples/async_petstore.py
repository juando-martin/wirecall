# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""The client of petstore.py for asyncio. Both share the models.

Start the server with a container, and run this file::

    podman run --rm -p 127.0.0.1:8080:8080 docker.io/swaggerapi/petstore3:unstable
    python examples/async_petstore.py http://127.0.0.1:8080/api/v3
"""

import asyncio
import sys
from pathlib import Path
from typing import Annotated, Dict, List, Optional, Union

from petstore import Order, Pet, Status, User

from wirecall import (
    DELETE,
    GET,
    POST,
    PUT,
    AsyncClient,
    AsyncService,
    Body,
    Converter,
    Header,
    Query,
    QueryParam,
    camel_case,
    service,
)


class AsyncPets(AsyncService, path="/pet"):
    """Everything about the pets."""

    @GET("/{pet_id}", none_on=404)
    async def get(self, pet_id: int) -> Optional[Pet]:
        """Return a pet, or ``None`` if it does not exist."""
        ...

    @GET("/findByStatus")
    async def find_by_status(self, status: Status) -> List[Pet]:
        """Return the pets with a status."""
        ...

    @GET("/findByTags")
    async def find_by_tags(self, tags: List[str]) -> List[Pet]:
        """Return the pets that have any of the tags."""
        ...

    @POST()
    async def add(self, pet: Pet) -> Pet:
        """Add a pet and return it as the store saved it."""
        ...

    @PUT()
    async def update(self, pet: Pet) -> Pet:
        """Replace a pet that has the same ID."""
        ...

    @POST("/{pet_id}")
    async def rename(
        self,
        pet_id: int,
        name: Query[Optional[str]] = None,
        status: Query[Optional[Status]] = None,
    ) -> None:
        """Change the name or the status of a pet."""
        ...

    @DELETE("/{pet_id}")
    async def delete(self, pet_id: int, api_key: Header[Optional[str]] = None) -> None:
        """Remove a pet."""
        ...

    @POST("/{pet_id}/uploadImage")
    async def upload_image(
        self,
        pet_id: int,
        image: Body[Union[bytes, Path]],
        additional_metadata: Optional[str] = None,
    ) -> Pet:
        """Add a picture to a pet and return the pet."""
        ...


class AsyncOrders(AsyncService, path="/order"):
    """Purchase orders."""

    @POST()
    async def place(self, order: Order) -> Order:
        """Place an order."""
        ...

    @GET("/{order_id}", none_on=404)
    async def get(self, order_id: int) -> Optional[Order]:
        """Return an order, or ``None`` if it does not exist."""
        ...

    @DELETE("/{order_id}")
    async def delete(self, order_id: int) -> None:
        """Cancel an order."""
        ...


class AsyncStore(AsyncService, path="/store"):
    """The store itself."""

    orders = service(AsyncOrders)

    @GET("/inventory")
    async def inventory(self) -> Dict[str, int]:
        """Return how many pets have each status."""
        ...


class AsyncUsers(AsyncService, path="/user"):
    """Customers."""

    @POST()
    async def create(self, user: User) -> User:
        """Add a user."""
        ...

    @POST("/createWithList")
    async def create_all(self, users: List[User]) -> List[User]:
        """Add several users and return them.

        The specification promises a single user, but the server sends a list.
        """
        ...

    @GET("/login")
    async def log_in(
        self, username: str, password: Annotated[str, QueryParam(secret=True)]
    ) -> str:
        """Start a session and return a message about it."""
        ...

    @GET("/logout")
    async def log_out(self) -> None:
        """End the session."""
        ...

    @GET("/{username}", none_on=404)
    async def get(self, username: str) -> Optional[User]:
        """Return a user, or ``None`` if there is none with that name."""
        ...

    @PUT("/{username}")
    async def update(self, username: str, user: User) -> None:
        """Replace a user."""
        ...

    @DELETE("/{username}")
    async def delete(self, username: str) -> None:
        """Remove a user."""
        ...


class AsyncPetStore(AsyncClient):
    """The Petstore API."""

    converter = Converter(field_name=camel_case)
    pets = service(AsyncPets)
    store = service(AsyncStore)
    users = service(AsyncUsers)


async def main() -> None:
    """Add some pets, and read them all at once."""
    url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080/api/v3"
    async with AsyncPetStore(url, timeout=10) as api:
        pets = [
            Pet(f"Rex {n}", ["https://example.com/rex.png"], id=n)
            for n in range(4711, 4716)
        ]
        # This server loses data if it gets several changes at the same time.
        for pet in pets:
            await api.pets.add(pet)
        found = await asyncio.gather(*(api.pets.get(n) for n in range(4711, 4717)))
        print("found:", [pet.name if pet else None for pet in found])
        for n in range(4711, 4716):
            await api.pets.delete(n)
        print("inventory:", await api.store.inventory())


if __name__ == "__main__":
    asyncio.run(main())
