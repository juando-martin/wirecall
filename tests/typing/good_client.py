# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""A client that must pass mypy and pyright in strict mode."""
# pyright: strict

from dataclasses import dataclass
from typing import (
    Annotated,
    Any,
    AsyncIterator,
    Coroutine,
    Dict,
    Generator,
    Generic,
    List,
    Optional,
    Self,
    TypeVar,
    assert_type,
)

from wirecall import (
    GET,
    HTTP,
    INJECTED,
    POST,
    AsyncClient,
    AsyncHttpxTransport,
    AsyncLines,
    AsyncPaginated,
    AsyncResponse,
    AsyncService,
    AsyncStream,
    BaseResponse,
    BearerAuth,
    Body,
    Client,
    Event,
    Form,
    Header,
    HTTPError,
    Lines,
    LinkPages,
    Paginated,
    RateLimit,
    RefreshingAuth,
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
from wirecall.xml import Xml, XmlElement, dump_xml, load_xml, xml_model

T = TypeVar("T")


@xml_model("prop", ns="DAV:")
@dataclass
class Prop:
    size: Annotated[Optional[int], XmlElement("getcontentlength")] = None


class Files(Client):
    @GET("/{name}")
    def prop(self, name: str) -> Xml[Prop]: ...
    @GET("/{name}")
    def maybe(self, name: str) -> Optional[Xml[Prop]]: ...
    @POST("/{name}")
    def change(self, name: str, prop: Xml[Prop]) -> None: ...


def check_xml(files: Files) -> None:
    assert_type(files.prop("a"), Prop)
    assert_type(files.maybe("a"), Optional[Prop])
    files.change("a", Prop(size=1))
    assert_type(load_xml(b"<prop/>", Prop), Prop)
    assert_type(dump_xml(Prop()), bytes)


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
    request_rate_limit = [RateLimit(10), RateLimit(1000, per=3600)]

    @GET("/findByStatus", request_rate_limit=RateLimit(1, per=5, max_wait=None))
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


class AsyncCrud(AsyncService, Generic[T]):
    @GET("/{id}", none_on=404)
    async def get(self, id: int) -> Optional[T]:
        """Return an item."""
        ...


class AsyncPets(AsyncCrud[Pet], path="/pet"):
    client: "AsyncPetStore"

    @GET("/findByStatus")
    async def find_by_status(self, status: List[str]) -> List[Pet]: ...

    @GET("/events")
    def events(self) -> AsyncStream[Pet]:
        """Follow the changes of all pets."""
        ...

    @GET("/log")
    def log(self) -> AsyncLines: ...

    @GET("/photo", stream=True)
    def photo(self) -> AsyncResponse: ...

    @POST("/photo")
    async def send_photo(self, photo: Body[AsyncIterator[bytes]]) -> None: ...

    async def both(self) -> Optional[Pet]:
        return await self.get(1) or await self.get(2)


class AsyncPetStore(AsyncClient):
    pets = service(AsyncPets)

    async def send(self, request: Request, *, stream: bool) -> AsyncResponse:
        return await super().send(request, stream=stream)

    def error_for_response(self, response: BaseResponse) -> HTTPError:
        return super().error_for_response(response)


async def use_async() -> None:
    transport = AsyncHttpxTransport(pool_timeout=None)
    async with AsyncPetStore("", transport=transport, auth=BearerAuth("t")) as api:
        assert_type(api, AsyncPetStore)
        call: Coroutine[Any, Any, Optional[Pet]] = api.pets.get(1)
        await call
        assert_type(await api.pets.get(1), Optional[Pet])
        assert_type(await api.pets.find_by_status(["sold"]), List[Pet])
        assert_type(await api.with_options(timeout=3).pets.both(), Optional[Pet])
        assert_type(await api.request("GET", "/pet/1", returns=Pet), Pet)
        request = build_request(api.pets.get, 1)
        async with await api.send(request, stream=True) as response:
            async for line in response.iter_lines():
                assert_type(line, str)
            assert_type(await response.read(), bytes)


async def get_token() -> str:
    return "t"


async def use_streams(api: AsyncPetStore) -> None:
    async with api.pets.events() as events:
        assert_type(events, AsyncStream[Pet])
        assert_type(events.response.status_code, int)
        async for pet in events:
            assert_type(pet, Pet)
    async with api.pets.log() as log:
        assert_type(log, AsyncLines)
        assert_type([line async for line in log], List[str])
    async with api.pets.photo() as response:
        await api.pets.send_photo(response.iter_bytes())
    async with api.stream("GET", "/x", returns=AsyncStream[Pet]) as pets:
        assert_type(pets, AsyncStream[Pet])
    async with api.stream("GET", "/x") as raw:
        assert_type(raw, AsyncResponse)
    AsyncPetStore("", auth=RefreshingAuth(get_token))
    AsyncPetStore("", auth=BearerAuth(get_token))
    RefreshingAuth(lambda: "t")


class Lists(Service):
    @GET("/pets", pagination=LinkPages(items="pets"))
    def pets(self) -> Paginated[Pet]: ...


class Events(Service):
    @POST("/chat", json={"stream": True})
    def chat(self, pet: Pet) -> Stream[Event[Pet]]: ...


def use_events(api: Events) -> None:
    with api.chat(Pet(1, "Rex")) as events:
        for event in events:
            assert_type(event.data, Pet)
            assert_type(event.id, Optional[str])


class AsyncLists(AsyncService):
    @GET("/pets", pagination=LinkPages(items="pets"))
    def pets(self) -> AsyncPaginated[Pet]: ...


def use_pages(api: Lists) -> None:
    assert_type([pet for pet in api.pets()], List[Pet])
    for page in api.pets().pages(start="/pets?page=2"):
        assert_type(page.items, List[Pet])
        assert_type(page.response.parse(Pet), Pet)


async def use_async_pages(api: AsyncLists) -> None:
    assert_type([pet async for pet in api.pets()], List[Pet])
    async for page in api.pets().pages():
        assert_type(page.next, str | int | None)


class Orders(Service, path="/orders"):
    @GET("/{order_id}")
    def get(self, order_id: int) -> str: ...


class User(Service, path="/users/{user_id}"):
    user_id: int
    orders = service(Orders)


class TypedUser(User):
    def __call__(self, user_id: int) -> Self:
        return super().__call__(user_id)


class AsyncUser(AsyncService, path="/users/{user_id}"):
    user_id: int

    @GET()
    async def get(self) -> str: ...


class Shop(Client):
    users = service(User)
    typed = service(TypedUser)


class AsyncShop(AsyncClient):
    users = service(AsyncUser)


async def use_bound(shop: Shop, async_shop: AsyncShop) -> None:
    assert_type(shop.users(5), User)
    assert_type(shop.users(user_id=5).user_id, int)
    assert_type(shop.users(5).orders.get(12), str)
    assert_type(shop.typed(5), TypedUser)
    assert_type(await async_shop.users(5).get(), str)
