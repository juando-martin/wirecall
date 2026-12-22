# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Lists that arrive in pages, in both forms of a client."""

import asyncio
import inspect
import itertools
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any, Dict, Iterator, List, Optional
from urllib.parse import parse_qsl, urlsplit

import pytest

from wirecall import (
    GET,
    HEAD,
    POST,
    ApiKeyAuth,
    AsyncClient,
    AsyncPaginated,
    AsyncService,
    BearerAuth,
    BodyNotReplayable,
    BodyParam,
    Client,
    CursorPages,
    DecodeError,
    Json,
    LinkPages,
    NotFound,
    NumberPages,
    OffsetPages,
    PageError,
    Paginated,
    Request,
    Response,
    Retry,
    Service,
    WithResponse,
    build_request,
)
from wirecall._headers import Headers
from wirecall._pages import _steps, next_link
from wirecall.testing import (
    AsyncMockTransport,
    MockResponse,
    MockTransport,
    assert_same_api,
)

HOME = "https://api.test"


@dataclass
class Item:
    id: int


def clients(style, item=Item, method=GET, **options):
    """Return the classes of both forms, with one endpoint."""

    class Sync(Client):
        base_url = HOME

        @method("/items", pagination=style, **options)
        def list(
            self, *, limit: Optional[int] = None, page: Optional[int] = None
        ) -> Paginated[item]: ...

    class Async(AsyncClient):
        base_url = HOME

        @method("/items", pagination=style, **options)
        def list(
            self, *, limit: Optional[int] = None, page: Optional[int] = None
        ) -> AsyncPaginated[item]: ...

    return Sync, Async


async def _collect(iterator, limit):
    found = []
    async for item in iterator:
        found.append(item)
        if len(found) >= limit:
            break
    return found


def take(result, limit=10_000):
    """Return what a loop gives, in either form."""
    if hasattr(result, "__aiter__"):
        return asyncio.run(_collect(result, limit))
    return list(itertools.islice(result, limit))


def again(iterator):
    """Return the next value of an iterator, in either form."""
    if hasattr(iterator, "__anext__"):
        return asyncio.run(anext(iterator))
    return next(iterator)


@pytest.fixture(params=[0, 1], ids=["sync", "async"])
def form(request):
    return request.param


def connect(form, style, answer, *, client=None, **options):
    """Return a client of a form, and its transport."""
    classes = clients(
        style,
        **{k: options.pop(k) for k in ("item", "method") if k in options},
        **options,
    )
    transport = (AsyncMockTransport if form else MockTransport)()
    for method in ("GET", "POST"):
        transport.on(method, "/items", answer)
    return classes[form](transport=transport, **(client or {})), transport


def query(request):
    return dict(parse_qsl(urlsplit(request.url).query))


def page(items, **extra):
    return MockResponse(json={"data": [{"id": i} for i in items], **extra})


# -- every style against a model of a server ----------------------------------


class Server:
    """Cuts a list into pages, filters them, and answers in every style."""

    def __init__(self, total, size, hidden, style, flag):
        self.total, self.size, self.hidden = total, size, hidden
        self.style, self.flag = style, flag

    def __call__(self, request):
        given = query(request)
        size = self.size
        if self.style in ("offset", "offset-step"):
            start = int(given.get("offset", 0))
        elif self.style == "number":
            start = (int(given.get("page", 1)) - 1) * size
        elif self.style == "last-id":
            start = int(given.get("after", -1)) + 1
        else:
            start = int(given.get("cursor", 0))
        rows = list(range(start, self.total))
        if self.style in ("last-id", "offset"):
            # These servers filter first, so that the pages are full.
            shown = (
                [i for i in rows if i not in self.hidden]
                if self.style == "last-id"
                else rows
            )
            cut, rest = shown[:size], shown[size:]
        else:
            cut, rest = rows[:size], rows[size:]
            cut = [i for i in cut if i not in self.hidden]
        body = {"data": [{"id": i} for i in cut], "limit": size}
        if self.flag == "more":
            body["more"] = bool(rest)
        if self.flag == "total":
            body["total"], body["pages"] = self.total, -(-self.total // size)
        headers = {}
        if rest and self.style in ("cursor", "link", "header"):
            body["cursor"] = start + size
            url = f"/items?cursor={start + size}"
            body["link"] = url
            headers["Link"] = f'</items?cursor=0>; rel="first", <{url}>; rel="next"'
        return MockResponse(json=body, headers=headers)

    def expected(self):
        hidden = self.hidden if self.style != "offset" else ()
        return [i for i in range(self.total) if i not in hidden]


STYLES = {
    "offset": (OffsetPages, ("offset",), {"total": "total"}),
    "offset-step": (OffsetPages, ("offset",), {"total": "total", "step": "limit"}),
    "number": (NumberPages, ("page",), {"pages": "pages"}),
    "last-id": (CursorPages, ("after", "data[-1].id"), {}),
    "cursor": (CursorPages, ("cursor", "cursor"), {}),
    "link": (LinkPages, ("link",), {}),
    "header": (LinkPages, (), {}),
}


@pytest.mark.parametrize("name", STYLES)
def test_styles_against_a_model(form, name):
    cls, args, extra = STYLES[name]
    for total, size, flag in itertools.product(
        range(7), (1, 2, 3, 10), ("more", "total", "")
    ):
        for hidden in ((), (0,), (1, 2), (total - 1,)):
            server = Server(total, size, hidden, name, flag)
            # A page that the filter empties is the end if nothing says more.
            if not flag and hidden and name in ("number", "offset-step"):
                continue
            api, transport = connect(
                form, cls(*args, items="data", more="more", **extra), server
            )
            case = (total, size, flag, hidden)
            assert [item.id for item in take(api.list())] == server.expected(), case
            assert len(transport.requests) <= total // size + 2, case
            # Each page can be the start of another loop.
            transport.requests.clear()
            pages = take(api.list().pages())
            assert [p.last for p in pages] == [False] * (len(pages) - 1) + [True], case
            for index, one in enumerate(pages[:-1]):
                rest = take(api.list().pages(start=one.next))
                assert [p.items for p in rest] == [
                    p.items for p in pages[index + 1 :]
                ], case


# -- requests -----------------------------------------------------------------


def test_nothing_is_sent_before_the_loop_and_each_loop_starts_again(form):
    api, transport = connect(
        form,
        CursorPages("after", "next", items="data"),
        [page([1], next="x"), page([2])],
    )
    result = api.list(limit=5)
    assert transport.requests == []
    assert "limit=5" in repr(result)
    assert take(result, 1) == [Item(1)]
    assert len(transport.requests) == 1
    take(result)
    assert query(transport.requests[1]) == {"limit": "5"}


def test_the_first_number_of_the_call_counts(form):
    style = NumberPages("page", items="data", pages="pages")
    api, transport = connect(
        form, style, lambda r: page([int(query(r)["page"])], pages=4)
    )
    assert [i.id for i in take(api.list(page=3))] == [3, 4]


def test_two_loops_at_once_do_not_disturb_each_other(form):
    api, _ = connect(
        form,
        NumberPages("page", items="data"),
        lambda r: page([int(query(r).get("page", 1))]),
    )
    result = api.list()
    one, other = result.pages(), result.pages()
    assert [again(i).items[0].id for i in (one, one, other, one, other)] == [
        1,
        2,
        1,
        3,
        2,
    ]


def test_a_cursor_in_the_body(form):
    class Sync(Client):
        base_url = HOME

        @POST(
            "/items",
            pagination=CursorPages(
                "options.cursor", "next", into="body", items="data", more="more"
            ),
        )
        def list(self, body: Dict[str, Any]) -> Paginated[Item]: ...

    class Async(AsyncClient):
        base_url = HOME

        @POST(
            "/items",
            pagination=CursorPages(
                "options.cursor", "next", into="body", items="data", more="more"
            ),
        )
        def list(self, body: Dict[str, Any]) -> AsyncPaginated[Item]: ...

    transport = (AsyncMockTransport if form else MockTransport)()
    transport.on(
        "POST",
        "/items",
        [page([1], next="é", more=True), page([2], next="z", more=False)],
    )
    api = (Sync, Async)[form](transport=transport)
    body = {"x": 1, "options": {"n": 2}}
    pages = take(api.list(body).pages())
    assert [json.loads(r.content) for r in transport.requests] == [
        {"x": 1, "options": {"n": 2}},
        {"x": 1, "options": {"n": 2, "cursor": "é"}},
    ]
    assert body == {"x": 1, "options": {"n": 2}}
    # The cursor of the last page is for the next visit.
    assert (pages[-1].last, pages[-1].next) == (True, "z")
    with pytest.raises(TypeError, match="not a JSON object there"):
        api.list({"options": [1]})


def test_a_cursor_in_a_body_that_the_call_does_not_have(form):
    style = CursorPages("cursor", "next", into="body", items="data")
    api, transport = connect(form, style, [page([1], next=7), page([2])], method=POST)
    take(api.list())
    assert transport.requests[0].content is None
    assert json.loads(transport.requests[1].content) == {"cursor": 7}
    assert transport.requests[1].headers["Content-Type"] == "application/json"


def test_a_body_that_can_be_read_once_is_refused(mock):
    class Api(Client):
        base_url = HOME

        @POST("/items", pagination=LinkPages())
        def list(
            self, data: Annotated[Iterator[bytes], BodyParam()]
        ) -> Paginated[Item]: ...

    with pytest.raises(BodyNotReplayable, match="every page sends it"):
        Api(transport=mock).list(iter([b"x"]))


def test_each_page_has_its_own_deadline(form, clock):
    style = NumberPages("page", items="data", pages="pages")
    api, transport = connect(form, style, page([1], pages=3), deadline=10)
    pages = api.list().pages()
    clock.advance(20) if hasattr(clock, "advance") else clock.sleep(20)
    for _ in range(3):
        again(pages)
        assert transport.requests[-1]._deadline.remaining() == 10
        clock.advance(20) if hasattr(clock, "advance") else clock.sleep(20)


def test_an_automatic_key_is_new_for_each_page_but_not_for_a_retry(form):
    answers = [
        page([1], next="a"),
        MockResponse(503),
        page([2], next="b"),
        MockResponse(404),
        page([3]),
    ]
    style = CursorPages("after", "next", items="data")
    api, transport = connect(
        form,
        style,
        answers,
        method=POST,
        idempotency_key=True,
        retry=Retry(attempts=2, backoff=0),
    )
    pages = api.list().pages()
    again(pages), again(pages)
    with pytest.raises(NotFound):
        again(pages)
    assert again(pages).items == [Item(3)]
    first, failed, second, missing, third = [
        r.headers["Idempotency-Key"] for r in transport.requests
    ]
    assert failed == second and missing == third
    assert len({first, second, third}) == 3


def test_a_key_of_the_caller_is_kept(form):
    style = CursorPages("after", "next", items="data")
    api, transport = connect(
        form,
        style,
        [page([1], next="a"), page([2])],
        method=POST,
        idempotency_key=True,
        headers={"Idempotency-Key": "k"},
    )
    take(api.list())
    assert [r.headers["Idempotency-Key"] for r in transport.requests] == ["k", "k"]


def test_a_failed_page_is_asked_for_again(form):
    answers = [page([1], next="a"), MockResponse(404), page(["bad"]), page([2])]
    api, transport = connect(form, CursorPages("after", "next", items="data"), answers)
    items = iter(api.list()) if not form else aiter(api.list())
    assert again(items) == Item(1)
    with pytest.raises(NotFound):
        again(items)
    with pytest.raises(DecodeError, match=r"data\[0\]\.id"):
        again(items)
    assert again(items) == Item(2)
    with pytest.raises((StopIteration, StopAsyncIteration)):
        again(items)
    assert [query(r) for r in transport.requests[1:]] == [{"after": "a"}] * 3


def test_a_loop_cannot_be_shared_between_tasks():
    class Slow(AsyncMockTransport):
        async def send(self, request):
            await asyncio.sleep(0)
            return await super().send(request)

    api = clients(LinkPages(items="data"))[1](
        transport=Slow().on("GET", "/items", page([1]))
    )

    async def main():
        pages = api.list().pages()
        return await asyncio.gather(anext(pages), anext(pages), return_exceptions=True)

    one, other = asyncio.run(main())
    assert one.items == [Item(1)]
    assert isinstance(other, RuntimeError)


def test_a_cancelled_page_is_asked_for_again():
    class Stuck(AsyncMockTransport):
        async def send(self, request):
            if len(self.requests) == 0:
                self.requests.append(request)
                await asyncio.sleep(60)
            return await super().send(request)

    api = clients(LinkPages(items="data"))[1](
        transport=Stuck().on("GET", "/items", page([1]))
    )

    async def main():
        pages = api.list().pages()
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.01):
                await anext(pages)
        return await anext(pages)

    assert asyncio.run(main()).items == [Item(1)]


def test_what_else_a_page_has(form):
    @dataclass
    class Whole:
        total: int

    api, _ = connect(form, LinkPages(items="data"), page([1], total=9))
    (one,) = take(api.list().pages())
    assert one.response.parse(Whole) == Whole(9)
    assert one.response.status_code == 200


def test_decimals_keep_their_digits(form):
    @dataclass
    class Price:
        amount: Decimal

    answer = MockResponse(content=b'{"data": [{"amount": 0.1000000000000000000001}]}')
    api, _ = connect(form, LinkPages(items="data"), answer, item=Price)
    assert take(api.list()) == [Price(Decimal("0.1000000000000000000001"))]


# -- links --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("link", "url"),
    [
        ("/items?page=2", HOME + "/items?page=2"),
        ("?page=2", HOME + "/items?page=2"),
        (HOME + ":443/items?page=2", HOME + "/items?page=2"),
        ("HTTPS://API.test/items?page=2", HOME + "/items?page=2"),
        ("http://api.test/items?page=2", HOME + "/items?page=2"),
        ("http://api.test:80/items?page=2", HOME + "/items?page=2"),
    ],
)
def test_links_at_home(form, link, url):
    answer = [page([1], next=link), page([2])]
    api, transport = connect(
        form, LinkPages("next", items="data"), answer, client={"auth": BearerAuth("s3")}
    )
    assert take(api.list(limit=1)) == [Item(1), Item(2)]
    sent = transport.requests[1]
    assert sent.url.replace(":443", "") == url
    assert sent.headers["Authorization"] == "Bearer s3"


@pytest.mark.parametrize(
    "link",
    [
        "https://evil.test/items",
        "//evil.test/items",
        "https://api.test.evil.test/items",
        "https://api.test:8443/items",
        "http://api.test:8080/items",
        "https://api.test@evil.test/items",
        "https://user:pw@api.test/items",
        "https://api.test\\@evil.test/items",
        "ftp://api.test/items",
        "javascript:alert(1)",
        "https://[bad/items",
        "https://api.test:x/items",
        5,
        ["x"],
        True,
    ],
)
def test_links_elsewhere_send_nothing(form, link):
    api, transport = connect(
        form, LinkPages("next", items="data"), page([1], next=link)
    )
    pages = api.list().pages()
    with pytest.raises(PageError) as info:
        again(pages)
    assert info.value.response.status_code == 200
    assert "pw" not in str(info.value)
    if isinstance(link, str):
        with pytest.raises(PageError):
            api.list().pages(start=link)
    assert len(transport.requests) == 1


def test_an_http_client_is_not_moved_to_https(form):
    style = LinkPages("next", items="data")
    api, _ = connect(
        form,
        style,
        page([1], next="https://api.test/items?p=2"),
        client={"base_url": "http://api.test"},
    )
    with pytest.raises(PageError, match="another server"):
        take(api.list())


def test_a_link_does_not_show_secrets(form):
    style = LinkPages("next", items="data")
    api, _ = connect(
        form,
        style,
        page([1], next="https://evil.test/items?mykey=hush"),
        client={"auth": ApiKeyAuth("mykey", "hush", "query")},
    )
    with pytest.raises(PageError) as info:
        take(api.list())
    assert "hush" not in str(info.value)


@pytest.mark.parametrize(
    ("header", "url"),
    [
        ('<a>; rel="next"', "a"),
        ("<a>; rel=next", "a"),
        ('<a>; REL="prev NEXT"', "a"),
        ('<a,b;c>; title="x, <y>; rel=\\"next\\""; rel="next"', "a,b;c"),
        ('<p>; rel="prev", <a>; rel="next", <z>; rel="last"', "a"),
        ('<a>; rel="nextish"', None),
        ('<a>; rel="prev"; rel="next"', None),
        ('<a>; rel="next"; anchor="#x"', None),
        ('<p>; title="<q>; rel=next"; rel=prev', None),
        ("<a> ; rel = next", "a"),
        ("<a>", None),
        ("", None),
        ("<" * 5000 + '>; rel="next"', ""),
        ("<a>" + "; x" * 20000, None),
        ("<a>" + " " * 20000, None),
    ],
)
def test_the_link_header(header, url):
    assert next_link(Headers({"Link": header})) == url
    assert next_link(Headers([("Link", "<o>; rel=first"), ("link", header)])) == url


# -- endless and contradictory answers ----------------------------------------


@pytest.mark.parametrize(
    ("style", "answer", "pages"),
    [
        (CursorPages("after", "next", items="data"), page([1], next="same"), 1),
        (LinkPages("next", items="data"), page([1], next="/items"), 0),
        # A request has no fragment, so it does not make another page.
        (LinkPages("next", items="data"), page([1], next="/items#more"), 0),
        (NumberPages("page", items="data"), page([1]), 1),
        (OffsetPages("offset", items="data"), page([1]), 1),
        (OffsetPages("offset", items="data", total="no", more="no"), page([1]), 1),
    ],
)
def test_endless_loops_are_errors(form, style, answer, pages):
    api, _ = connect(form, style, answer)
    found = api.list().pages()
    for _ in range(pages):
        again(found)
    with pytest.raises(PageError, match="never end"):
        again(found)


def test_a_longer_circle_is_an_error(form):
    def answer(request):
        return page(
            [1], next={"a": "b", "b": "c", "c": "a"}[query(request).get("after", "c")]
        )

    api, _ = connect(form, CursorPages("after", "next", items="data"), answer)
    found = api.list().pages()
    again(found), again(found), again(found)
    with pytest.raises(PageError, match="never end"):
        again(found)


def test_equal_pages_can_be_right(form):
    # Plain values may repeat, and a total says when it ends.
    answers = [
        MockResponse(json=["x"]),
        MockResponse(json=["x"]),
        MockResponse(json=[]),
    ]
    api, _ = connect(form, OffsetPages("offset"), answers, item=str)
    assert take(api.list()) == ["x", "x"]
    api, _ = connect(
        form, NumberPages("page", items="data", pages="pages"), page([1], pages=3)
    )
    assert len(take(api.list())) == 3


NEXT = CursorPages("after", "next", items="data", more="more")


@pytest.mark.parametrize(
    ("style", "answer", "error", "message"),
    [
        (
            NEXT,
            page([1], more=True),
            PageError,
            "more is true, but there is no cursor at next",
        ),
        (NEXT, page([1], more=True, next=""), PageError, "no cursor"),
        (NEXT, page([1], more="yes"), PageError, "more should be true or false"),
        (NEXT, page([1], next=True), PageError, "next should be a string"),
        (NEXT, page([1], next=1.5), PageError, "next should be a string"),
        (NEXT, page([1], next={"a": 1}), PageError, "next should be a string"),
        (
            CursorPages("after", "next.x", items="data"),
            page([1], next="a"),
            PageError,
            "no object around 'x'",
        ),
        (
            CursorPages("after", "next[0]", items="data"),
            page([1], next="a"),
            PageError,
            "no list around",
        ),
        (
            LinkPages(items="data", more="more"),
            page([1], more=True),
            PageError,
            "no link",
        ),
        (
            OffsetPages("o", items="data", more="more"),
            page([], more=True),
            PageError,
            "page is empty",
        ),
        (
            OffsetPages("o", items="data", total="t"),
            page([1], t="3"),
            PageError,
            "t should be a whole",
        ),
        (
            OffsetPages("o", items="data", total="t"),
            page([1], t=True),
            PageError,
            "t should be a whole",
        ),
        (OffsetPages("o", items="data", step="s"), page([1], s=0), PageError, "from 1"),
        (
            NumberPages("p", items="data", pages="n"),
            page([1], n=-1),
            PageError,
            "whole number",
        ),
        (LinkPages(items="x"), page([1]), DecodeError, "no list at x.*may_omit_items"),
        (
            LinkPages(items="x", may_omit_items=True),
            MockResponse(json={"x": {}}),
            DecodeError,
            "x should be a list",
        ),
        (LinkPages(), page([1]), DecodeError, "the body should be a list"),
        (
            LinkPages(items="data"),
            MockResponse(json=[1]),
            DecodeError,
            "no object around",
        ),
        (LinkPages(items="data"), MockResponse(204), DecodeError, "no list at data"),
        (
            LinkPages(items="data"),
            MockResponse(content=b"<p>"),
            DecodeError,
            "not JSON",
        ),
        (
            LinkPages(),
            MockResponse(json=[{"id": 1}, {"id": "x"}]),
            DecodeError,
            r"the body\[1\]\.id",
        ),
    ],
)
def test_wrong_answers(form, style, answer, error, message):
    api, _ = connect(form, style, answer)
    with pytest.raises(error, match=message) as info:
        take(api.list())
    assert info.value.response is not None


@pytest.mark.parametrize(
    "answer",
    [MockResponse(json={}), MockResponse(204), MockResponse(json={"data": None})],
)
def test_lists_that_are_left_out(form, answer):
    api, _ = connect(form, LinkPages(items="data", may_omit_items=True), answer)
    assert take(api.list()) == []


def test_null_is_an_empty_list(form):
    api, _ = connect(form, LinkPages(items="data"), MockResponse(json={"data": None}))
    assert take(api.list()) == []


def test_a_start_that_does_not_fit(form):
    api, transport = connect(
        form, NumberPages("page", items="data", pages="n"), page([1], n=3)
    )
    assert len(take(api.list().pages(start="2"))) == 2
    assert query(transport.requests[0]) == {"page": "2"}
    for wrong in ("x", "", "-1", "²", True, 1.5, "9" * 5000):
        with pytest.raises(TypeError, match="whole number"):
            api.list().pages(start=wrong)
    with pytest.raises(ValueError, match="from 0"):
        api.list().pages(start=-1)
    api, _ = connect(form, LinkPages(items="data"), page([1]))
    with pytest.raises(TypeError, match="is a URL"):
        api.list().pages(start=2)
    api, _ = connect(form, NEXT, page([1]))
    with pytest.raises(TypeError, match="a cursor is"):
        api.list().pages(start=[1])


# -- declarations -------------------------------------------------------------


def test_places():
    assert _steps("data") == ("data",)
    assert _steps("a.b-c.$d") == ("a", "b-c", "$d")
    assert _steps("data[-1].id") == ("data", -1, "id")
    assert _steps("[-1].id") == (-1, "id")
    assert _steps("a[0][1]") == ("a", 0, 1)
    assert _steps(("a.b", -1)) == ("a.b", -1)
    for wrong in (
        "",
        ".a",
        "a.",
        "a..b",
        "a[",
        "a[]",
        "a[x]",
        "a]b",
        "a[1]b",
        "[1",
        "a[1.2]",
        (),
        ("a", 1.5),
        ("a", True),
        3,
        ["a"],
    ):
        with pytest.raises(TypeError):
            _steps(wrong) if not isinstance(wrong, list) else LinkPages(items=wrong)


@pytest.mark.parametrize(
    "make",
    [
        lambda: CursorPages("", "next"),
        lambda: CursorPages("a", "next", into="header"),
        lambda: CursorPages(("a", "b"), "next"),
        lambda: CursorPages("a[0]", "next", into="body"),
        lambda: CursorPages("a", "next."),
        lambda: NumberPages("page", start=-1),
        lambda: NumberPages("page", start=True),
        lambda: OffsetPages("offset", step="a..b"),
        lambda: LinkPages(more="x["),
    ],
)
def test_wrong_styles(make):
    with pytest.raises(TypeError):
        make()


def declare(result, base=Service, method=GET, coroutine=False, **options):
    def sync(self): ...

    async def waits(self): ...

    function = waits if coroutine else sync
    function.__name__ = "list"
    function.__annotations__["return"] = result
    api = Client if base is Service else AsyncClient
    return type(
        "Api", (api,), {"list": method("/x", **options)(function), "base_url": HOME}
    )


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"result": Paginated[Item]}, "needs the option pagination"),
        (
            {"result": List[Item], "pagination": LinkPages()},
            "needs the result type Paginated",
        ),
        (
            {"result": Optional[Paginated[Item]], "pagination": LinkPages()},
            "needs the result type",
        ),
        (
            {"result": WithResponse[Paginated[Item]], "pagination": LinkPages()},
            "needs the result type",
        ),
        ({"result": WithResponse[Paginated[Item]]}, "whole result"),
        ({"result": Response, "pagination": LinkPages()}, "needs the result type"),
        (
            {"result": AsyncPaginated[Item], "pagination": LinkPages()},
            "a synchronous client needs Paginated",
        ),
        ({"result": Paginated[Item], "pagination": LinkPages}, "with its arguments"),
        (
            {"result": Paginated[Item], "pagination": LinkPages(), "none_on": 404},
            "none_on",
        ),
        (
            {"result": Paginated[Item], "pagination": LinkPages(), "stream": True},
            "stream",
        ),
        (
            {
                "result": Paginated[Item],
                "pagination": LinkPages(),
                "raise_for_status": False,
            },
            "raise_for_status",
        ),
        (
            {"result": Paginated[Item], "pagination": LinkPages(), "method": HEAD},
            "HEAD",
        ),
        (
            {
                "result": Paginated[Item],
                "pagination": LinkPages(),
                "base": AsyncService,
            },
            "an asynchronous client needs",
        ),
        (
            {
                "result": AsyncPaginated[Item],
                "pagination": LinkPages(),
                "base": AsyncService,
                "coroutine": True,
            },
            "plain `def`",
        ),
        ({"result": Paginated[object()], "pagination": LinkPages()}, "Api"),
    ],
)
def test_wrong_declarations(arguments, message):
    with pytest.raises(TypeError, match=message):
        declare(**arguments)


def test_generators_have_no_pagination():
    with pytest.raises(TypeError, match="generator"):

        class Api(Client):
            base_url = HOME

            @GET("/x", pagination=LinkPages())
            def list(self, *, request: Request) -> Paginated[Item]:
                yield request


def test_paginated_is_only_for_endpoints(mock):
    api = Client(HOME, transport=mock)
    with pytest.raises(TypeError, match="whole result"):
        api.request("GET", "/x", returns=Paginated[Item])
    assert mock.requests == []


def test_the_request_can_be_built_and_the_signature_seen(mock):
    api = clients(NumberPages("page"))[0](transport=mock)
    assert build_request(api.list, limit=3).url == HOME + "/items?limit=3"
    assert inspect.signature(api.list).return_annotation == Paginated[Item]


def test_json_strings_as_items(form):
    api, _ = connect(form, LinkPages(), MockResponse(json=["a"]), item=Json[str])
    assert take(api.list()) == ["a"]


def test_the_forms_are_compared():
    sync, other = clients(LinkPages())
    assert_same_api(sync, other)
    with pytest.raises(AssertionError, match="pagination"):
        assert_same_api(sync, clients(LinkPages(items="x"))[1])
    with pytest.raises(AssertionError, match="result"):
        assert_same_api(sync, clients(LinkPages(), item=str)[1])
