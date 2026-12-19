# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""A complete client for the Swagger Petstore, version 3.

Start the server with a container, and run this file::

    podman run --rm -p 127.0.0.1:8080:8080 docker.io/swaggerapi/petstore3:unstable
    python examples/petstore.py http://127.0.0.1:8080/api/v3
"""

import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Annotated, Dict, List, Literal, Optional, Union

from wirecall import (
    DELETE,
    GET,
    POST,
    PUT,
    Body,
    Client,
    Converter,
    Header,
    Query,
    QueryParam,
    Service,
    camel_case,
    service,
)

Status = Literal["available", "pending", "sold"]


@dataclass
class Category:
    """A kind of pet."""

    id: Optional[int] = None
    name: Optional[str] = None


@dataclass
class Tag:
    """A label on a pet."""

    id: Optional[int] = None
    name: Optional[str] = None


@dataclass
class Pet:
    """A pet in the store."""

    name: str
    photo_urls: List[str]
    id: Optional[int] = None
    category: Optional[Category] = None
    tags: List[Tag] = field(default_factory=list)
    status: Optional[Status] = None


@dataclass
class Order:
    """A purchase order."""

    id: Optional[int] = None
    pet_id: Optional[int] = None
    quantity: Optional[int] = None
    ship_date: Optional[Union[datetime, str]] = None
    status: Optional[Literal["placed", "approved", "delivered"]] = None
    complete: Optional[bool] = None


@dataclass
class User:
    """A customer who can log in."""

    username: str
    id: Optional[int] = None
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    email: Optional[str] = None
    password: Optional[str] = None
    phone: Optional[str] = None
    user_status: Optional[int] = None


class Pets(Service, path="/pet"):
    """Everything about the pets."""

    @GET("/{pet_id}", none_on=404)
    def get(self, pet_id: int) -> Optional[Pet]:
        """Return a pet, or ``None`` if it does not exist."""
        ...

    @GET("/findByStatus")
    def find_by_status(self, status: Status) -> List[Pet]:
        """Return the pets with a status."""
        ...

    @GET("/findByTags")
    def find_by_tags(self, tags: List[str]) -> List[Pet]:
        """Return the pets that have any of the tags."""
        ...

    @POST()
    def add(self, pet: Pet) -> Pet:
        """Add a pet and return it as the store saved it."""
        ...

    @PUT()
    def update(self, pet: Pet) -> Pet:
        """Replace a pet that has the same ID."""
        ...

    @POST("/{pet_id}")
    def rename(
        self,
        pet_id: int,
        name: Query[Optional[str]] = None,
        status: Query[Optional[Status]] = None,
    ) -> None:
        """Change the name or the status of a pet."""
        ...

    @DELETE("/{pet_id}")
    def delete(self, pet_id: int, api_key: Header[Optional[str]] = None) -> None:
        """Remove a pet."""
        ...

    @POST("/{pet_id}/uploadImage")
    def upload_image(
        self,
        pet_id: int,
        image: Body[Union[bytes, Path]],
        additional_metadata: Optional[str] = None,
    ) -> Pet:
        """Add a picture to a pet and return the pet."""
        ...


class Orders(Service, path="/order"):
    """Purchase orders."""

    @POST()
    def place(self, order: Order) -> Order:
        """Place an order."""
        ...

    @GET("/{order_id}", none_on=404)
    def get(self, order_id: int) -> Optional[Order]:
        """Return an order, or ``None`` if it does not exist."""
        ...

    @DELETE("/{order_id}")
    def delete(self, order_id: int) -> None:
        """Cancel an order."""
        ...


class Store(Service, path="/store"):
    """The store itself."""

    orders = service(Orders)

    @GET("/inventory")
    def inventory(self) -> Dict[str, int]:
        """Return how many pets have each status."""
        ...


class Users(Service, path="/user"):
    """Customers."""

    @POST()
    def create(self, user: User) -> User:
        """Add a user."""
        ...

    @POST("/createWithList")
    def create_all(self, users: List[User]) -> List[User]:
        """Add several users and return them.

        The specification promises a single user, but the server sends a list.
        """
        ...

    @GET("/login")
    def log_in(
        self, username: str, password: Annotated[str, QueryParam(secret=True)]
    ) -> str:
        """Start a session and return a message about it."""
        ...

    @GET("/logout")
    def log_out(self) -> None:
        """End the session."""
        ...

    @GET("/{username}", none_on=404)
    def get(self, username: str) -> Optional[User]:
        """Return a user, or ``None`` if there is none with that name."""
        ...

    @PUT("/{username}")
    def update(self, username: str, user: User) -> None:
        """Replace a user."""
        ...

    @DELETE("/{username}")
    def delete(self, username: str) -> None:
        """Remove a user."""
        ...


class PetStore(Client):
    """The Petstore API."""

    converter = Converter(field_name=camel_case)
    pets = service(Pets)
    store = service(Store)
    users = service(Users)


def main() -> None:
    """Add a pet, change it and remove it."""
    url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080/api/v3"
    with PetStore(url, timeout=10) as api:
        rex = api.pets.add(Pet("Rex", ["https://example.com/rex.png"], id=4711))
        print("added", rex)
        api.pets.rename(4711, name="Max", status="sold")
        print("now", api.pets.get(4711))
        api.pets.delete(4711)
        print("after deleting it:", api.pets.get(4711))
        print("inventory:", api.store.inventory())


if __name__ == "__main__":
    main()
