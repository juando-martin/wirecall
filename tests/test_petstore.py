# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""The example client against the real Petstore server, in a container."""

import asyncio
import logging
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from wirecall import (
    Client,
    HTTPError,
    JsonObject,
    Lines,
    Request,
    WithResponse,
    endpoint_of,
)
from wirecall._endpoint import endpoints_of

sys.path.insert(0, str(Path(__file__).parent.parent / "examples"))
import async_petstore as ap
import petstore as p

IMAGE = "docker.io/swaggerapi/petstore3:unstable"
TOOL = shutil.which("podman") or shutil.which("docker")

pytestmark = [
    pytest.mark.petstore,
    pytest.mark.skipif(TOOL is None, reason="needs podman or docker"),
    pytest.mark.xdist_group("petstore"),
]


@pytest.fixture(scope="module")
def url():
    command = [TOOL, "run", "-d", "--rm", "-p", "127.0.0.1::8080", IMAGE]
    started = subprocess.run(command, capture_output=True, text=True)
    if started.returncode:
        pytest.fail(f"the container did not start: {started.stderr}")
    name = started.stdout.strip()
    try:
        port = subprocess.run(
            [TOOL, "port", name, "8080"], capture_output=True, text=True, check=True
        )
        address = f"http://{port.stdout.split()[0]}/api/v3"
        with Client(address, timeout=2) as probe:
            for _ in range(120):
                try:
                    probe.request("GET", "/openapi.json", returns=bytes)
                    break
                except Exception:
                    time.sleep(0.25)
            else:
                pytest.fail("the server did not answer")
        yield address
    finally:
        subprocess.run([TOOL, "stop", "-t", "1", name], capture_output=True)


@pytest.fixture
def api(url):
    with p.PetStore(url) as api:
        yield api


def test_every_operation_is_declared(api):
    spec = api.request("GET", "/openapi.json", returns=JsonObject)
    theirs = {
        (m.upper(), path.lower()) for path, item in spec.paths.items() for m in item
    }
    ours = set()
    for part in (api.pets, api.store, api.store.orders, api.users):
        for name in endpoints_of(type(part)):
            endpoint = endpoint_of(getattr(part, name))
            ours.add((endpoint.method, endpoint.path.replace("_", "").lower()))
    assert ours == theirs


def test_pets(api, tmp_path):
    pet = p.Pet(
        "Réx",
        ["u1"],
        id=9001,
        category=p.Category(1, "Dogs"),
        tags=[p.Tag(1, "brave one")],
        status="available",
    )
    assert api.pets.add(pet) == pet
    assert api.pets.get(9001) == pet
    assert pet in api.pets.find_by_status("available")
    assert pet in api.pets.find_by_tags(["brave one", "none"])
    api.pets.rename(9001, name="Mäx & co", status="pending")
    assert (api.pets.get(9001).name, api.pets.get(9001).status) == (
        "Mäx & co",
        "pending",
    )
    pet.status = "sold"
    assert api.pets.update(pet).status == "sold"
    image = tmp_path / "rex.png"
    image.write_bytes(b"PNG" * 50_000)
    assert len(api.pets.upload_image(9001, image).photo_urls) == 2
    assert len(api.pets.upload_image(9001, b"PNG", "a note").photo_urls) == 3
    api.pets.delete(9001, api_key="special")
    assert api.pets.get(9001) is None


def test_store(api):
    order = p.Order(
        id=77,
        pet_id=1,
        quantity=2,
        ship_date=datetime(2026, 12, 19, tzinfo=UTC),
        status="placed",
        complete=True,
    )
    assert api.store.orders.place(order) == order
    assert api.store.orders.get(77) == order
    api.store.orders.delete(77)
    assert api.store.orders.get(77) is None
    assert all(isinstance(n, int) for n in api.store.inventory().values())


def test_users(api, caplog):
    caplog.set_level(logging.DEBUG)
    user = p.User(
        "ana maría/x",
        id=50,
        first_name="Ana",
        email="ana@example.com",
        password="pw",
        user_status=1,
    )
    simple = p.User("ana", id=51, first_name="Ana", password="pw", user_status=1)
    assert api.users.create(simple) == simple
    assert api.users.create_all([simple, user]) == [simple, user]
    assert api.users.get("ana") == simple
    assert api.users.get("nobody") is None
    assert "session" in api.users.log_in("ana", "pw-S3CRET")
    assert "S3CRET" not in caplog.text
    api.users.log_out()
    simple.first_name = "Anna"
    api.users.update("ana", simple)
    assert api.users.get("ana").first_name == "Anna"
    api.users.delete("ana")
    assert api.users.get("ana") is None


def test_undeclared_calls(api, url):
    page = api.request("GET", "/openapi.json", returns=WithResponse[JsonObject])
    assert page.data.info.title and page.status_code == 200
    with api.request("GET", "/openapi.json", returns=Lines) as lines:
        assert sum(len(line) for line in lines) > 1000
    with pytest.raises(HTTPError) as caught:
        api.request("GET", "/pet/not-a-number")
    assert caught.value.status_code == 400
    assert api.send(Request("GET", f"{url}/pet/1"), stream=False).status_code == 200


def test_the_example_runs(url):
    script = Path(p.__file__)
    result = subprocess.run(
        [sys.executable, str(script), url], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert "after deleting it: None" in result.stdout


def test_async_client(url, tmp_path):
    async def main():
        async with ap.AsyncPetStore(url) as api:
            pet = p.Pet(
                "Réx",
                ["u1"],
                id=9101,
                category=p.Category(1, "Dogs"),
                status="available",
            )
            assert await api.pets.add(pet) == pet
            assert await api.pets.get(9101) == pet
            assert pet in await api.pets.find_by_status("available")
            await api.pets.rename(9101, name="Mäx & co", status="pending")
            assert (await api.pets.get(9101)).name == "Mäx & co"
            image = tmp_path / "rex.png"
            image.write_bytes(b"PNG" * 50_000)
            assert len((await api.pets.upload_image(9101, image)).photo_urls) == 2
            await api.pets.delete(9101)
            assert await api.pets.get(9101) is None
            order = p.Order(id=78, pet_id=1, quantity=2, status="placed", complete=True)
            assert await api.store.orders.place(order) == order
            await api.store.orders.delete(78)
            user = p.User("eva", id=52, first_name="Eva", password="pw", user_status=1)
            assert await api.users.create_all([user]) == [user]
            assert "session" in await api.users.log_in("eva", "pw")
            found = await asyncio.gather(*(api.users.get("eva") for _ in range(50)))
            assert found == [user] * 50
            await api.users.delete("eva")

    asyncio.run(main())


def test_async_example_runs(url):
    script = Path(ap.__file__)
    result = subprocess.run(
        [sys.executable, str(script), url], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert "None]" in result.stdout


@pytest.fixture(scope="module")
def generated(url, tmp_path_factory):
    """Clients generated from the definition that the server itself publishes."""
    from wirecall.openapi import generate

    folder = tmp_path_factory.mktemp("generated")
    with Client(url) as plain:
        (folder / "api.json").write_bytes(
            plain.request("GET", "/openapi.json", returns=bytes)
        )
    generate(folder / "api.json", folder / "generated_petstore")
    sys.path.insert(0, str(folder))
    try:
        import generated_petstore.async_client as async_client
        import generated_petstore.client as client
        import generated_petstore.models as models

        yield client, async_client, models
    finally:
        sys.path.remove(str(folder))


def test_generated_client(url, generated, tmp_path):
    client, _, m = generated
    with client.SwaggerPetstore(url) as api:
        pet = m.Pet(
            id=4711,
            name="Ada",
            photo_urls=["a"],
            tags=[m.Tag(id=1, name="t")],
            status="sold",
        )
        assert api.pet.add(pet) == pet
        assert api.pet.get_by_id(4711) == pet
        assert pet in api.pet.find_by_status(status="sold")
        assert pet in api.pet.find_by_tags(tags=["t", "other"])
        api.pet.update_with_form(4711, name="Eva", status="pending")
        assert api.pet.get_by_id(4711).name == "Eva"
        # The server answers with a pet, although its definition promises an
        # ApiResponse.
        api.pet.upload_file(4711, b"data", additional_metadata="x")
        assert len(api.pet.get_by_id(4711).photo_urls) == 2
        when = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
        order = api.store.place_order(
            m.Order(id=3, pet_id=4711, quantity=1, ship_date=when, status="placed")
        )
        assert order.ship_date == when and api.store.get_order_by_id(3) == order
        assert all(type(n) is int for n in api.store.get_inventory().values())
        api.user.create(m.User(id=9, username="eva", first_name="Eva"))
        assert api.user.get_by_name("eva").first_name == "Eva"
        api.pet.delete(4711, api_key="k")
        with pytest.raises(HTTPError) as caught:
            api.pet.get_by_id(4711)
        assert caught.value.status_code == 404


def test_generated_async_client(url, generated):
    _, client, m = generated

    async def main():
        async with client.AsyncSwaggerPetstore(url) as api:
            pet = m.Pet(id=4712, name="Ada", photo_urls=[])
            await api.pet.add(pet)
            found = await asyncio.gather(*(api.pet.get_by_id(4712) for _ in range(5)))
            await api.pet.delete(4712)
            return found, pet

    found, pet = asyncio.run(main())
    assert [f.name for f in found] == [pet.name] * 5
