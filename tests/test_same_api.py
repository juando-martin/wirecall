# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""The comparison of the two forms of a client."""

import sys
from pathlib import Path
from typing import (
    Annotated,
    Any,
    AsyncIterable,
    AsyncIterator,
    Dict,
    Generator,
    Generic,
    Iterable,
    Iterator,
    List,
    Optional,
    TypeVar,
    Union,
)

import pytest

from wirecall import (
    DELETE,
    GET,
    INJECTED,
    POST,
    AsyncClient,
    AsyncLines,
    AsyncResponse,
    AsyncService,
    AsyncStream,
    Body,
    ByteStream,
    Client,
    Converter,
    Header,
    Headers,
    Lines,
    Middleware,
    NotFound,
    ParamMarker,
    Query,
    QueryParam,
    Request,
    Response,
    Retry,
    Service,
    Stream,
    TextStream,
    WithResponse,
    camel_case,
    service,
)
from wirecall.testing import assert_same_api

sys.path.insert(0, str(Path(__file__).parent.parent / "examples"))

T = TypeVar("T")


class Cookie(ParamMarker):
    """A marker without an equality of its own."""

    def __init__(self, name):
        self.name = name

    def apply(self, request, value):
        request.set_header("Cookie", f"{self.name}={value}")


class Crud(Service, Generic[T]):
    @GET("/{item_id}", none_on=404)
    def get(self, item_id: int) -> Optional[T]: ...


class AsyncCrud(AsyncService, Generic[T]):
    @GET("/{item_id}", none_on=404)
    async def get(self, item_id: int) -> Optional[T]: ...


class Files(Service, path="/{owner}/files"):
    headers = {"X-Kind": "files"}

    @GET()
    def names(self, owner: str, page_size: int = 10) -> List[str]: ...


class AsyncFiles(AsyncService, path="/{owner}/files"):
    headers = {"X-Kind": "files"}

    @GET()
    async def names(self, owner: str, page_size: int = 10) -> list[str]: ...


class Numbers(Crud[int], path="/numbers"):
    files = service(Files)


class AsyncNumbers(AsyncCrud[int], path="/numbers"):
    files = service(AsyncFiles)


class Api(Client):
    converter = Converter(field_name=camel_case)
    retry = Retry(attempts=2)
    errors = {404: NotFound}
    numbers = service(Numbers)

    @GET("/a", headers={"X-A": "1"}, timeout=3)
    def stub(
        self,
        names: Annotated[List[str], QueryParam(name="names[]")],
        *,
        x_id: Header[str] = "",
    ) -> Dict[str, int]: ...

    @GET("/a")
    def cookie(self, sid: Annotated[str, Cookie("sid")]) -> Optional[str]: ...

    @GET("/b")
    def lines(self) -> Lines: ...

    @GET("/b", chunk_size=5)
    def chunks(self) -> Stream[bytes]: ...

    @GET("/b", none_on=404)
    def maybe(self) -> Optional[Stream[int]]: ...

    @GET("/b")
    def wrapped(self) -> WithResponse[Lines]: ...

    @GET("/b")
    def file(self) -> ByteStream: ...

    @GET("/b")
    def text(self) -> TextStream: ...

    @GET("/b")
    def raw(self) -> Response: ...

    @GET("/b", none_on=404)
    def raw_maybe(self) -> Optional[Response]: ...

    @GET("/b", stream=True)
    def opened(self) -> Response: ...

    @DELETE("/b")
    def nothing(self) -> None: ...

    @GET("/b")
    def unknown(self): ...

    @POST("/b")
    def upload(self, data: Body[Union[bytes, Iterable[bytes]]]) -> Headers: ...

    @POST("/b")
    def upload_once(self, data: Body[Iterator[bytes]]) -> Headers: ...

    @GET("/c/{n}")
    def steps(
        self, n: int, names: Query[List[str]] = (), *, request: Request = INJECTED
    ) -> Generator[Request, Response, Lines]:
        return (yield request).parse(Lines)

    @GET("/c")
    def poll(self, *, request: Request = INJECTED) -> Generator[Request, Response, str]:
        return (yield request).parse(str)

    def helper(self) -> None:
        """A method of one form only does not matter."""


class AsyncApi(AsyncClient):
    converter = Converter(field_name=camel_case)
    retry = Retry(attempts=2)
    errors = {404: NotFound}
    numbers = service(AsyncNumbers)

    @GET("/a", headers={"X-A": "1"}, timeout=3.0)
    async def stub(
        self,
        names: Annotated[List[str], QueryParam(name="names[]")],
        *,
        x_id: Header[str] = "",
    ) -> Dict[str, int]: ...

    @GET("/a")
    async def cookie(self, sid: Annotated[str, Cookie("sid")]) -> str | None: ...

    @GET("/b")
    def lines(self) -> AsyncLines: ...

    @GET("/b", chunk_size=5)
    def chunks(self) -> AsyncStream[bytes]: ...

    @GET("/b")
    def maybe(self) -> AsyncStream[int]: ...

    @GET("/b")
    def wrapped(self) -> AsyncLines: ...

    @GET("/b")
    def file(self) -> AsyncStream[bytes]: ...

    @GET("/b")
    def text(self) -> AsyncStream[str]: ...

    @GET("/b")
    async def raw(self) -> AsyncResponse: ...

    @GET("/b", none_on=404)
    async def raw_maybe(self) -> Optional[AsyncResponse]: ...

    @GET("/b", stream=True)
    def opened(self) -> AsyncResponse: ...

    @DELETE("/b")
    async def nothing(self) -> None: ...

    @GET("/b")
    async def unknown(self): ...

    @POST("/b")
    async def upload(
        self, data: Body[Union[bytes, AsyncIterable[bytes]]]
    ) -> Headers: ...

    @POST("/b")
    async def upload_once(self, data: Body[AsyncIterator[bytes]]) -> Headers: ...

    async def steps(self, n: int, names: List[str] = ()) -> List[str]:
        return []

    @GET("/c")
    async def poll(self) -> str: ...


def test_allowed_differences():
    assert_same_api(Api, AsyncApi)
    assert_same_api(Numbers, AsyncNumbers)
    assert_same_api(Files, AsyncFiles)


def test_examples():
    import async_petstore
    import petstore

    assert_same_api(petstore.PetStore, async_petstore.AsyncPetStore)


# -- what it finds ------------------------------------------------------------


def differences(one, other, bases=(Service, AsyncService), **settings):
    """Compare two endpoints called `call`, and return the message."""
    pair = [
        type(name, (base,), {"call": call})
        for name, base, call in zip(("S", "A"), bases, (one, other), strict=True)
    ]
    for name, value in settings.items():
        setattr(pair[1], name, value)
    with pytest.raises(AssertionError) as caught:
        assert_same_api(*pair)
    first, *lines = str(caught.value).split("\n")
    assert first == "S and A differ:"
    return [line.strip() for line in lines]


def base(self, a: int, b: str = "x") -> List[int]: ...


async def same(self, a: int, b: str = "x") -> List[int]: ...
async def other_type(self, a: str, b: str = "x") -> List[int]: ...
async def other_default(self, a: int, b: str = "y") -> List[int]: ...
async def no_default(self, a: int, b: str) -> List[int]: ...
async def other_marker(self, a: int, b: Header[str] = "x") -> List[int]: ...
async def other_kind(self, a: int, *, b: str = "x") -> List[int]: ...
async def other_order(self, b: str, a: int) -> List[int]: ...
async def missing_one(self, a: int) -> List[int]: ...
async def other_result(self, a: int, b: str = "x") -> List[str]: ...
async def optional_result(self, a: int, b: str = "x") -> Optional[List[int]]: ...
async def no_result(self, a: int, b: str = "x"): ...


@pytest.mark.parametrize(
    "other, expected",
    [
        (GET("/y")(same), "call: path: '/x' in the sync form, '/y' in the async one"),
        (
            DELETE("/x")(same),
            "call: method: 'GET' in the sync form, 'DELETE' in the async one",
        ),
        (
            GET("/x", idempotent=False)(same),
            "call: idempotent: True in the sync form, False in the async one",
        ),
        (
            GET("/x", timeout=3)(same),
            "call: timeout: nothing in the sync form, 3 in the async one",
        ),
        (
            GET("/x", retry=None)(same),
            "call: retry: nothing in the sync form, None in the async one",
        ),
        (
            GET("/x")(other_type),
            "call: parameter 'a': int in the sync form, str in the async one",
        ),
        (
            GET("/x")(other_default),
            "call: parameter 'b': default: 'x' in the sync form, 'y' in the async one",
        ),
        (
            GET("/x")(no_default),
            "call: parameter 'b': default: 'x' in the sync form, "
            "nothing in the async one",
        ),
        (GET("/x")(other_marker), "call: parameter 'b': marker: "),
        (GET("/x")(other_kind), "call: parameter 'b': kind: "),
        (
            GET("/x")(other_order),
            "call: parameters: 'a, b' in the sync form, 'b, a' in the async one",
        ),
        (
            GET("/x")(missing_one),
            "call: parameters: 'a, b' in the sync form, 'a' in the async one",
        ),
        (
            GET("/x")(other_result),
            "call: result: List[int] needs List[int], not List[str]",
        ),
        (GET("/x")(optional_result), "call: result: "),
        (GET("/x")(no_result), "call: result: List[int] needs List[int], not nothing"),
        (same, "call: this endpoint is missing in A"),
    ],
    ids=lambda value: value[:40] if isinstance(value, str) else "",
)
def test_different_endpoints(other, expected):
    (found,) = differences(GET("/x")(base), other)
    assert found.startswith(expected)


def test_different_streams():
    def lines(self) -> Lines: ...
    def stream(self) -> AsyncStream[str]: ...
    async def whole(self) -> str: ...
    def number(self) -> Stream[int]: ...
    def number_text(self) -> AsyncStream[str]: ...
    def raw(self) -> Response: ...
    def raw_open(self) -> AsyncResponse: ...

    get = GET("/x")
    assert differences(get(lines), get(stream)) == [
        "call: result: Lines needs AsyncLines, not AsyncStream[str]"
    ]
    assert differences(get(lines), get(whole)) == [
        "call: result: Lines needs AsyncLines, not str"
    ]
    assert (
        "needs AsyncStream[int], not AsyncStream[str]"
        in differences(get(number), get(number_text))[0]
    )
    assert (
        "stream: nothing" in differences(get(raw), GET("/x", stream=True)(raw_open))[0]
    )


def test_different_bodies_and_markers():
    def up(self, data: Body[Union[bytes, Iterable[bytes]]]) -> None: ...
    async def once(self, data: Body[Union[bytes, AsyncIterator[bytes]]]) -> None: ...
    async def only(self, data: Body[AsyncIterable[bytes]]) -> None: ...
    def sid(self, s: Annotated[str, Cookie("a")]) -> None: ...
    async def other(self, s: Annotated[str, Cookie("b")]) -> None: ...
    def flag(self, s: int = 1) -> None: ...
    async def true(self, s: int = True) -> None: ...

    for one, two, part in [
        (up, once, "parameter"),
        (up, only, "parameter"),
        (sid, other, "marker"),
        (flag, true, "default"),
    ]:
        (found,) = differences(POST("/x")(one), POST("/x")(two))
        assert part in found


def test_none_on_and_raw_results():
    def get(self) -> Optional[int]: ...
    async def same(self) -> Optional[int]: ...

    (found,) = differences(
        GET("/x", none_on=404)(get), GET("/x", none_on=(404, 410))(same)
    )
    assert found == "call: none_on: [404] in the sync form, [404, 410] in the async one"


def test_generator_replaced_by_a_method():
    @GET("/x")
    def steps(
        self, n: int, size: Query[int] = 5, *, request: Request = INJECTED
    ) -> Generator[Request, Response, int]:
        return (yield request).parse(int)

    async def typed(self, n: str, size: int = 5) -> int: ...
    async def default(self, n: int, size: int = 6) -> int: ...
    async def kind(self, n: int, *, size: int = 5) -> int: ...
    async def fewer(self, n: int) -> int: ...

    for method, part in [
        (typed, "parameter 'n'"),
        (default, "default"),
        (kind, "kind"),
        (fewer, "parameters"),
    ]:
        (found,) = differences(steps, method)
        assert part in found
    assert "missing in A" in differences(steps, None)[0]


def test_different_settings_and_services():
    assert differences(None, None, headers={"X": "1"}) == [
        "headers: {} in the sync form, {'X': '1'} in the async one"
    ]
    for name, value in [("timeout", 5), ("deadline", 5), ("retry", Retry())]:
        (found,) = differences(None, None, **{name: value})
        assert found.startswith(name)
    for name, value in [
        ("base_url", "https://x.example"),
        ("errors", {404: NotFound}),
        ("max_response_size", 5),
        ("max_line_length", 5),
        ("error_body_chars", 5),
        ("resend_body_to", {"https://x.example"}),
    ]:
        (found,) = differences(None, None, (Client, AsyncClient), **{name: value})
        assert found.startswith(name)
    assert differences(service(Numbers), None) == ["call: this service is missing in A"]
    assert differences(None, service(AsyncNumbers)) == [
        "call: this service is missing in S"
    ]


def test_differences_inside_services_are_all_listed():
    class Inner(Service, path="/in"):
        @GET("/x")
        def call(self, a: int) -> int: ...

    class AsyncInner(AsyncService, path="/inn"):
        @GET("/x")
        async def call(self, a: str) -> int: ...

    found = differences(service(Inner), service(AsyncInner))
    assert len(found) == 2 and all(line.startswith("call.call: ") for line in found)
    assert "'/in/x' in the sync form, '/inn/x'" in found[0]


def test_different_converters():
    class Snake(Client):
        @GET("/x")
        def get(self, page_size: int) -> int: ...

    class Camel(AsyncClient):
        converter = Converter(field_name=camel_case)

        @GET("/x")
        async def get(self, page_size: int) -> int: ...

    class Own(Converter):
        pass

    class Other(AsyncClient):
        converter = Own()

        @GET("/x")
        async def get(self, page_size: int) -> int: ...

    with pytest.raises(
        AssertionError, match="'page_size' in the sync form, 'pageSize'"
    ):
        assert_same_api(Snake, Camel)
    with pytest.raises(AssertionError, match="converter"):
        assert_same_api(Snake, Other)


def test_reserved_name_is_explained():
    class Player(Client):
        @GET("/stream")
        def stream(self) -> Any: ...

    class AsyncPlayer(AsyncClient):
        pass

    with pytest.raises(AssertionError, match="where the library uses this name"):
        assert_same_api(Player, AsyncPlayer)


def test_wrong_arguments():
    for pair, message in [
        ((AsyncApi, Api), "synchronous class first"),
        ((Api, Api), "synchronous class first"),
        ((Api, AsyncNumbers), "client cannot be compared"),
        ((Api("https://x.example"), AsyncApi), "not the class"),
        ((int, AsyncApi), "not the class"),
    ]:
        with pytest.raises(TypeError, match=message):
            assert_same_api(*pair)


def test_responses_inside_with_response():
    def get(self) -> WithResponse[Response]: ...
    async def same(self) -> WithResponse[AsyncResponse]: ...
    async def bare(self) -> AsyncResponse: ...

    one = type("S", (Service,), {"call": GET("/x")(get)})
    assert_same_api(one, type("A", (AsyncService,), {"call": GET("/x")(same)}))
    assert (
        "needs WithResponse[AsyncResponse]"
        in differences(GET("/x")(get), GET("/x")(bare))[0]
    )


def test_annotations_that_exist_only_for_type_checkers():
    @GET("/x")
    def steps(
        self, n: int, *, request: Request = INJECTED
    ) -> Generator[Request, Response, int]:
        return (yield request).parse(int)

    async def result(self, n: int) -> "Missing": ...  # noqa: F821
    async def parameter(self, n: "Missing") -> int: ...  # noqa: F821

    one = type("S", (Service,), {"call": steps})
    assert_same_api(one, type("A", (AsyncService,), {"call": result}))
    with pytest.raises(TypeError, match="parameter.*Missing"):
        assert_same_api(one, type("A", (AsyncService,), {"call": parameter}))


@pytest.mark.skipif(
    sys.version_info < (3, 14), reason="annotations are evaluated at once"
)
def test_unquoted_annotations_that_exist_only_for_type_checkers():
    async def result(self, n: int) -> Missing: ...  # noqa: F821
    async def parameter(self, n: Missing) -> int: ...  # noqa: F821

    from wirecall._same_api import _parameter_hints

    assert _parameter_hints(result) == {"n": int}
    with pytest.raises(TypeError, match="parameter.*Missing"):
        _parameter_hints(parameter)


def test_middleware_is_compared_by_its_classes():
    class Trace(Middleware): ...

    class Sync(Client):
        middleware = (Trace(),)

    class Good(AsyncClient):
        middleware = (Trace(),)

    class Bad(AsyncClient): ...

    assert_same_api(Sync, Good)
    with pytest.raises(AssertionError, match="middleware"):
        assert_same_api(Sync, Bad)
