# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Services that keep the values of the placeholders in their path."""

import asyncio
import gc
import sys
import threading
import weakref
from datetime import date
from typing import Annotated, Any, Generator, Generic, List, Optional, TypeVar

import pytest

from wirecall import (
    GET,
    INJECTED,
    AsyncClient,
    AsyncService,
    Client,
    LinkPages,
    Paginated,
    PathParam,
    Query,
    Request,
    Response,
    Service,
    build_request,
    endpoint_of,
    service,
    wait_until,
)
from wirecall.testing import (
    AsyncMockTransport,
    MockTransport,
    assert_same_api,
    check_examples,
)

URL = "http://api.test"
T = TypeVar("T")


class Items(Service, path="/items"):
    @GET()
    def list_all(self) -> List[int]: ...


class Orders(Service, path="/orders/{order_id}"):
    order_id: int
    items = service(Items)

    @GET()
    def get(self) -> int: ...


class Notes(Service, path="/notes/{note_id}"):
    """Its placeholder is filled by a parameter, as before."""

    @GET(examples={200: 7})
    def get(self, note_id: int) -> int: ...


class User(Service, path="/users/{user_id}"):
    user_id: int
    orders = service(Orders)
    notes = service(Notes)

    @GET()
    def get(self) -> int: ...

    @GET("/pages", pagination=LinkPages())
    def pages(self) -> Paginated[int]: ...

    @GET("/twice")
    def twice(
        self, *, request: Request = INJECTED
    ) -> Generator[Request, Response, int]:
        response = yield request
        return response.parse(int) + self.user_id


class Repo(Service, path="/repos/{owner}/{repo}"):
    repo: str
    owner: str

    @GET()
    def get(self) -> int: ...


class Api(Client):
    users = service(User)
    repos = service(Repo)


@pytest.fixture
def api():
    return Api(URL, transport=MockTransport())


def url(method, *args, **kwargs):
    return build_request(method, *args, **kwargs).url.removeprefix(URL)


def client_of(cls):
    return type("Made", (Client,), {"it": service(cls)})


def make(cls):
    return client_of(cls)(URL, transport=MockTransport()).it


# -- paths --------------------------------------------------------------------


def test_the_path_has_the_bound_values(api):
    user = api.users(5)
    assert url(user.get) == "/users/5"
    assert url(user.orders(12).get) == "/users/5/orders/12"
    assert url(user.orders(order_id=12).items.list_all) == "/users/5/orders/12/items"
    assert url(user.notes.get, 3) == "/users/5/notes/3"
    assert (user.user_id, user.orders(12).order_id) == (5, 12)


def test_positional_values_follow_the_path(api):
    assert url(api.repos("a", "b").get) == "/repos/a/b"
    assert url(api.repos(repo="b", owner="a").get) == "/repos/a/b"


def test_calls_are_sent():
    mock = (
        MockTransport()
        .on("GET", "/users/5", json=1)
        .on("GET", "/users/5/twice", json=2)
    )
    api = Api(URL, transport=mock)
    assert api.users(5).get() == 1
    assert api.users(5).twice() == 7
    assert [r.endpoint.path for r in mock.requests] == [
        "/users/{user_id}",
        "/users/{user_id}/twice",
    ]


def test_pages_of_a_bound_service():
    api = Api(URL, transport=MockTransport().on("GET", "/users/5/pages", json=[1, 2]))
    assert list(api.users(5).pages()) == [1, 2]


def test_async_client():
    class AsyncOrders(AsyncService, path="/orders"):
        @GET("/{order_id}")
        async def get(self, order_id: int) -> int: ...

    class AsyncUser(AsyncService, path="/users/{user_id}"):
        user_id: int
        orders = service(AsyncOrders)

    class AsyncApi(AsyncClient):
        users = service(AsyncUser)

    api = AsyncApi(
        URL, transport=AsyncMockTransport().on("GET", "/users/5/orders/12", json=1)
    )
    assert asyncio.run(api.users(5).orders.get(12)) == 1
    with pytest.raises(TypeError, match=r"call api\.users\(user_id\) first"):
        asyncio.run(api.users.orders.get(12))


def test_functions_that_take_an_endpoint(api):
    assert (
        endpoint_of(api.users(5).orders(1).get).path
        == "/users/{user_id}/orders/{order_id}"
    )
    api = Api(URL, transport=MockTransport().on("GET", "/users/5", json=3))
    assert wait_until(api.users(5).get, lambda n: n == 3, interval=1, deadline=5) == 3
    mock = MockTransport(examples=True)
    api = Api(URL, transport=mock)
    assert api.users(5).notes.get(1) == 7
    mock.use_example(api.users(5).notes.get, 200)
    assert api.users(6).notes.get(1) == 7
    assert check_examples(Api) == []


# -- values -------------------------------------------------------------------


@pytest.mark.parametrize("value", ["", "..", "a/../b", None])
def test_bad_values_fail_when_they_are_bound(api, value):
    with pytest.raises(ValueError, match=r"Repo\(\)"):
        api.repos("a", value)


def test_values_are_encoded(api):
    assert url(api.repos("a/b", "ñ").get) == "/repos/a%2Fb/%C3%B1"


def test_several_segments():
    class Files(Service, path="/files/{path}"):
        path: Annotated[str, PathParam(multi=True)]

        @GET()
        def get(self) -> int: ...

    assert url(make(Files)("a b/c").get) == "/files/a%20b/c"


def test_a_value_changed_later_does_not_change_the_path():
    class Name:
        text = "a"

        def __str__(self):
            return self.text

    from wirecall import Converter

    converter = Converter()
    converter.register_unstructure_hook(Name, str)

    class Named(Service, path="/names/{name}"):
        name: Name

        @GET()
        def get(self) -> int: ...

    made = type("Made", (Client,), {"converter": converter, "it": service(Named)})(
        URL, transport=MockTransport()
    )
    name = Name()
    bound = made.it(name)
    name.text = "b"
    assert url(bound.get) == "/names/a" and bound.name is name


@pytest.mark.parametrize(
    "args, kwargs",
    [
        ((), {}),
        ((1, 2), {}),
        ((1,), {"user_id": 1}),
        ((), {"user": 1}),
        ((1,), {"x": 1}),
    ],
)
def test_values_that_do_not_fit(api, args, kwargs):
    with pytest.raises(TypeError, match=r"User\(user_id\)"):
        api.users(*args, **kwargs)


def test_what_cannot_be_bound(api):
    with pytest.raises(TypeError, match="already has a value for user_id"):
        api.users(5)(6)
    with pytest.raises(TypeError, match="cannot be called"):
        api(5)
    with pytest.raises(TypeError, match="cannot be called"):
        api.users(5).notes(1)


def test_values_are_read_only(api):
    user = api.users(5)
    with pytest.raises(AttributeError, match="cannot be changed"):
        user.user_id = 6
    with pytest.raises(AttributeError):
        del user.user_id
    assert not hasattr(api.users, "user_id")
    assert user.user_id == 5


# -- instances ----------------------------------------------------------------


def test_an_unbound_service_says_what_to_call(api):
    with pytest.raises(
        TypeError,
        match=(
            r"User\.get\(\) needs a value for user_id; "
            r"call api\.users\(user_id\) first"
        ),
    ):
        api.users.get()
    with pytest.raises(
        TypeError, match=r"for user_id; call api\.users\(user_id\) first"
    ):
        api.users.orders(1).get()
    with pytest.raises(
        TypeError,
        match=r"for order_id; call api\.users\(user_id\)\.orders\(order_id\) first",
    ):
        api.users(5).orders.get()
    with pytest.raises(
        TypeError,
        match=(
            r"for user_id and order_id; "
            r"call api\.users\(user_id\)\.orders\(order_id\)"
        ),
    ):
        api.users.orders.items.list_all()


def test_services_below_are_cached_on_each_bound_one(api):
    five, six = api.users(5), api.users(6)
    assert five.orders is five.orders and five.orders is not six.orders
    assert api.users.orders is not five.orders
    assert url(six.orders(1).get) == "/users/6/orders/1"
    assert api.users(5) is not five and five.client is api


def test_a_bound_service_is_not_kept(api):
    found = weakref.ref(api.users(5))
    gc.collect()
    assert found() is None


def test_settings_of_the_instance_are_kept(api):
    api.users.timeout = 3
    api.users.orders.timeout = 4
    assert build_request(api.users(5).get).timeout == 3
    assert "orders" not in vars(api.users(5))


def test_state_is_not_shared_between_values():
    class Cached(Service, path="/{key}"):
        key: int

        def __init__(self):
            self.cache = {}
            self.seen = getattr(self, "key", None)

    it = make(Cached)
    one, two = it(1), it(2)
    one.cache["x"] = 1
    assert two.cache == {} == it.cache
    assert (it.seen, one.seen, two.seen) == (None, 1, 2)


def test_headers_made_for_each_value():
    class Keyed(Service, path="/{key}"):
        key: int

        def __init__(self):
            self.headers = {"X-Key": str(getattr(self, "key", "none"))}

        @GET()
        def get(self) -> int: ...

    assert build_request(make(Keyed)(1).get).headers["X-Key"] == "1"


def test_headers_of_one_value_do_not_reach_another(api):
    api.users.headers = {"A": "1"}
    five = api.users(5)
    five.headers["B"] = "2"
    request = build_request(api.users(6).get)
    assert request.headers["A"] == "1" and "B" not in request.headers


def test_private_names_of_a_service():
    class Busy(Service, path="/busy/{key}"):
        key: int
        items = service(Items)

        def __init__(self):
            self._calls = self._values = self._place = self._trail = self._binds = (
                self._binding
            ) = 3

    it = make(Busy)
    assert url(it(1).items.list_all) == "/busy/1/items"
    with pytest.raises(TypeError, match=r"call api\.it\(key\) first"):
        it.items.list_all()


def test_with_options_binds_with_the_new_client(api):
    other = api.with_options(timeout=3)
    assert build_request(other.users(5).get).timeout == 3
    assert api.users(5).client is api


def test_threads_bind_at_once(api):
    wrong = []

    def work(n):
        for i in range(200):
            user = api.users(n * 1000 + i)
            if url(user.orders(i).get) != f"/users/{n * 1000 + i}/orders/{i}":
                wrong.append(i)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(1, 5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert wrong == []


# -- checks when a class is created -------------------------------------------


def test_a_parameter_for_a_bound_value_is_an_error():
    with pytest.raises(
        TypeError, match=r"Both\.get: .*'user_id' fills .* binds already"
    ):

        class Both(Service, path="/users/{user_id}"):
            user_id: int

            @GET()
            def get(self, user_id: int) -> int: ...


@pytest.mark.parametrize(
    "hint, name", [(int, "user_id"), (Annotated[int, PathParam("user_id")], "uid")]
)
def test_a_parameter_below_a_service_that_binds(hint, name):
    space: dict = {}
    exec(f"def get(self, {name}: hint) -> int: ...", {"hint": hint}, space)
    child = type("Child", (Service,), {"get": GET("/x")(space["get"])})

    class Parent(Service, path="/users/{user_id}"):
        user_id: int
        child_ = service(child)

    with pytest.raises(TypeError, match="binds already"):
        client_of(Parent)


def test_a_placeholder_that_nobody_fills():
    with pytest.raises(TypeError, match="needs a parameter for {user_id}"):

        class Missing(Service, path="/users/{org}/{user_id}"):
            org: str

            @GET()
            def get(self) -> int: ...


def test_names_that_cannot_be_bound():
    with pytest.raises(TypeError, match="cannot start with '_'"):

        class Private(Service, path="/{_id}"):
            _id: int

    with pytest.raises(TypeError, match="used by the library"):

        class Reserved(Service, path="/{timeout}"):
            timeout: int

    with pytest.raises(TypeError, match="cannot give 'key' a value"):

        class Default(Service, path="/{key}"):
            key: int = 5

    with pytest.raises(TypeError, match="cannot give 'items' a value"):

        class Attached(Service, path="/{items}"):
            items: Any = service(Items)

    with pytest.raises(TypeError, match="cannot give 'user_id' a value"):

        class Later(User):
            @GET("/id")
            def user_id(self) -> int: ...


def test_types_that_cannot_be_bound():
    def bad(hint):
        return type(
            "Bad", (Service,), {"__annotations__": {"key": hint}}, path="/{key}"
        )

    for hint, message in [
        (List[int], "cannot be a list"),
        (dict, "cannot go into the path"),
        (Query[int], "cannot have the marker QueryParam"),
        (Annotated[int, PathParam("other")], "cannot rename"),
    ]:
        with pytest.raises(TypeError, match=f"Bad: .*{message}"):
            client_of(bad(hint))


def test_annotations_of_the_library_do_not_bind():
    class Odd(Service, path="/{headers}/{client}"):
        client: "Unknown"  # noqa: F821

        @GET()
        def get(self, headers: str, client: str) -> int: ...

    assert url(make(Odd).get, "a", "b") == "/a/b"
    with pytest.raises(TypeError, match="cannot be called"):
        make(Odd)("a", "b")


def test_an_annotation_of_a_type_that_only_type_checkers_know():
    class Typed(Service, path="/{key}"):
        client: "Unknown"  # noqa: F821
        key: "int"

        @GET()
        def get(self) -> int: ...

    assert url(make(Typed)(1).get) == "/1"


def test_a_class_without_a_module():
    code = 'class Loose(Service, path="/{key}"):\n    key: int\n    get = endpoint'

    @GET()
    def get(self) -> int: ...

    space = {"Service": Service, "endpoint": get, "__name__": "nowhere"}
    exec(code, space)
    assert url(make(space["Loose"])(1).get) == "/1"


def test_an_annotation_whose_type_comes_later():
    class Late(Service, path="/{key}"):
        key: "LateKey"  # noqa: F821

        @GET()
        def get(self) -> int: ...

    it = make(Late)
    with pytest.raises(TypeError, match="Late: .*LateKey"):
        it(1)
    globals()["LateKey"] = int
    try:
        assert url(it(1).get) == "/1"
    finally:
        del globals()["LateKey"]


def test_an_attribute_with_the_name_of_its_type():
    class Day(Service, path="/days/{date}"):
        date: date

        @GET()
        def get(self) -> int: ...

    class Quoted(Service, path="/days/{date}"):
        date: "date"

        @GET()
        def get(self) -> int: ...

    for cls in (Day, Quoted):
        assert url(make(cls)(date(2026, 1, 2)).get) == "/days/2026-01-02"


def test_other_annotations_with_the_name_of_the_value():
    class Day(Service, path="/days/{date}"):
        client: "Unknown"  # noqa: F821
        date: date

        @GET("/to")
        def to(self, other: date) -> int: ...

    assert (
        url(make(Day)(date(2026, 1, 2)).to, date(2026, 1, 3))
        == "/days/2026-01-02/to?other=2026-01-03"
    )


@pytest.mark.skipif(
    sys.version_info < (3, 14), reason="annotations are evaluated at once"
)
def test_an_unquoted_type_that_is_unknown_beside_the_value():
    class Day(Service, path="/days/{date}"):
        client: Unknown  # noqa: F821
        date: date

        @GET()
        def get(self) -> int: ...

    assert url(make(Day)(date(2026, 1, 2)).get) == "/days/2026-01-02"


def test_an_endpoint_with_the_name_of_the_type():
    class Days(Service, path="/days/{day}"):
        day: "date"

        @GET("/date")
        def date(self) -> str: ...

    assert url(make(Days)(date(2026, 1, 2)).date) == "/days/2026-01-02/date"


# -- inheritance --------------------------------------------------------------


def test_a_generic_service():
    class Scoped(Service, Generic[T], path="/scoped/{key}"):
        key: T

        @GET()
        def get(self) -> T: ...

    class Numbers(Scoped[int]):
        pass

    class Lists(Scoped[List[int]]):
        pass

    assert url(make(Numbers)(4).get) == "/scoped/4"
    with pytest.raises(TypeError, match="Lists: .*cannot be a list"):
        client_of(Lists)


def test_a_subclass_with_another_path():
    class People(User, path="/people/{user_id}"):
        pass

    class Me(User, path="/me"):
        pass

    assert url(make(People)(5).get) == "/people/5"
    me = make(Me)
    assert url(me.get) == "/me"
    me.user_id = 3
    assert me.user_id == 3


def test_a_typed_call():
    class Typed(User):
        def __call__(self, user_id: int) -> "Typed":
            return super().__call__(user_id)

    assert url(make(Typed)(5).get) == "/users/5"


# -- the two forms ------------------------------------------------------------


def form(base, hint: Any = int, *, binds: bool = True, param: Optional[str] = None):
    if base is Service:

        def get(self) -> int: ...
    else:

        async def get(self) -> int: ...

    body = {"get": GET()(get)}
    path = "/users"
    if binds:
        body["__annotations__"] = {"user_id": hint}
        path = "/users/{user_id}"
    owner = type("User", (base,), body, path=path)
    client = Client if base is Service else AsyncClient
    return type("Api", (client,), {"users": service(owner)}), owner


def test_same_api_compares_bound_values():
    for index in (0, 1):
        assert_same_api(form(Service)[index], form(AsyncService)[index])
    with pytest.raises(
        AssertionError, match=r"users\.user_id: int in the sync form, str"
    ):
        assert_same_api(form(Service)[0], form(AsyncService, str)[0])
    with pytest.raises(AssertionError, match=r"user_id: marker"):
        assert_same_api(
            form(Service)[0],
            form(AsyncService, Annotated[int, PathParam(multi=True)])[0],
        )
    with pytest.raises(
        AssertionError, match=r"users\.bound values: 'user_id' in the sync form, ''"
    ):
        assert_same_api(form(Service)[0], form(AsyncService, binds=False)[0])
