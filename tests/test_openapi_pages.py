# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
# ruff: noqa: F401, F811
"""Lists in pages and server-sent events in generated clients."""

import json

import pytest
from test_openapi import INT, JSON, STR, body, make, obj, ok, ref, spec

from wirecall import (
    CursorPages,
    Event,
    LinkPages,
    NumberPages,
    OffsetPages,
    build_request,
    endpoint_of,
)
from wirecall.openapi import GenerateError
from wirecall.testing import MockResponse

BOOL = {"type": "boolean"}
EVENTS = "text/event-stream"


def array(items):
    return {"type": "array", "items": items}


def query(*names, **schemas):
    found = {**{name: STR for name in names}, **schemas}
    return [
        {"name": name, "in": "query", "schema": schema}
        for name, schema in found.items()
    ]


def paths(answer, parameters=(), verb="get", path="/items", **more):
    return {
        path: {
            verb: {
                "operationId": "listItems",
                "tags": ["items"],
                "parameters": list(parameters),
                "responses": ok(answer),
                **more,
            }
        }
    }


ITEM = obj(["id"], id=STR)
LIST = obj(["data"], data=array(ref("Item")), has_more=BOOL, next=STR)
SCHEMAS = {"Item": ITEM, "ItemList": LIST}

CURSOR = """
[[pagination]]
operations = ["*"]
cursor = "after"
next = "data[-1].id"
more = "has_more"
items = "data"
"""


def style(api):
    return endpoint_of(api.items.list).options["pagination"]


def note(result, text):
    """Return the places of the only note that has some text."""
    (places,) = [places for what, places in result.notes.items() if text in what]
    return places


# -- pages from the configuration ---------------------------------------------


def test_a_paginated_endpoint(make):
    api = make(spec(paths(ref("ItemList"), query("after")), SCHEMAS), CURSOR)
    assert style(api) == CursorPages(
        "after", next="data[-1].id", more="has_more", items="data"
    )
    make.mock.on("GET", "/items", [
        MockResponse(json={"data": [{"id": "a"}], "has_more": True}),
        MockResponse(json={"data": [{"id": "b"}], "has_more": False}),
    ])  # fmt: skip
    assert [item.id for item in api.items.list()] == ["a", "b"]
    assert make.mock.requests[1].url.endswith("/items?after=a")
    page = next(api.items.list().pages())
    assert page.response.parse(make.models.ItemList).data[0].id == "b"
    assert "``ItemList``" in type(api.items).list.__doc__
    assert "    def list(" in make.result.files["async_client.py"]
    assert "AsyncPaginated[Item]" in make.result.files["async_client.py"]


def test_endpoints_share_a_constant(make):
    both = {
        **paths(ref("ItemList"), query("after")),
        **paths(ref("ItemList"), query("after"), path="/items/old"),
    }
    both["/items/old"]["get"]["operationId"] = "oldItems"
    make(spec(both, SCHEMAS), CURSOR)
    code = make.result.files["client.py"]
    assert code.count("CursorPages(") == 1
    assert code.count("pagination=_PAGES") == 2


@pytest.mark.parametrize(
    ("answer", "parameters", "entry", "expected"),
    [
        (
            LIST,
            query("after"),
            'cursor = "after"\nnext = "next"\nitems = "*"',
            CursorPages("after", "next", items="data"),
        ),
        (array(ITEM), query(page=INT), 'page = "page"', NumberPages("page")),
        (
            array(ITEM),
            query(page={**INT, "default": 0}),
            'page = "page"',
            NumberPages("page", start=0),
        ),
        (
            array(ITEM),
            query(page={**INT, "default": 0}),
            'page = "page"\nstart = 1',
            NumberPages("page"),
        ),
        (
            obj(["x"], x=array(STR), n=INT, size=INT),
            query(skip=INT),
            'offset = "skip"\ntotal = "n"\nstep = "size"\nitems = "x"',
            OffsetPages("skip", total="n", step="size", items="x"),
        ),
        (
            obj([], x=array(STR), links=obj([], next=STR)),
            [],
            'link = "links.next"\nitems = "x"',
            LinkPages("links.next", items="x", may_omit_items=True),
        ),
        (
            obj([], x=array(STR), links=obj([], next=STR)),
            [],
            'link = "links.next"\nitems = "x"\nmay_omit_items = false',
            LinkPages("links.next", items="x"),
        ),
        (
            obj(["a.b"], **{"a.b": array(STR), "@next": STR}),
            [],
            'link = "@next"\nitems = ["a.b"]',
            LinkPages("@next", items=("a.b",)),
        ),
        (
            {
                "anyOf": [
                    {"type": "null"},
                    {
                        "allOf": [
                            obj(["x"], x={"type": ["array", "null"], "items": STR})
                        ]
                    },
                ]
            },
            query(page=INT),
            'page = "page"\nitems = "x"',
            NumberPages("page", items="x"),
        ),
    ],
)
def test_styles(make, answer, parameters, entry, expected):
    api = make(
        spec(paths(answer, parameters)), f'[[pagination]]\noperations = ["*"]\n{entry}'
    )
    found = style(api)
    if expected.may_omit_items is False and "may_omit" not in entry:
        found = type(found)(**{**vars(found), "may_omit_items": False})
    assert found == expected


def test_a_cursor_in_the_body(make):
    request = {"requestBody": body(obj([], options=obj([], cursor=STR)), required=True)}
    entry = (
        '[[pagination]]\noperations = ["*"]\n'
        'cursor = "options.cursor"\nnext = "next"\nitems = "data"'
    )
    api = make(spec(paths(ref("ItemList"), verb="post", **request), SCHEMAS), entry)
    assert endpoint_of(api.items.list).options["pagination"] == CursorPages(
        "options.cursor", "next", into="body", items="data"
    )


def test_the_header_link_must_be_declared_unless_the_operation_is_named(make):
    both = paths(array(ITEM))
    entry = '[[pagination]]\noperations = ["%s"]\nlink = true'
    with pytest.raises(GenerateError, match="match nothing"):
        make(spec(both), entry % "*")
    assert style(make(spec(both), entry % "listItems")) == LinkPages()
    both["/items"]["get"]["responses"]["200"]["headers"] = {"link": {"schema": STR}}
    assert style(make(spec(both), entry % "list*")) == LinkPages()


def test_an_answer_that_may_be_empty(make):
    both = paths(array(ITEM), query("page"))
    both["/items"]["get"]["responses"]["204"] = {"description": ""}
    api = make(spec(both), '[[pagination]]\noperations = ["*"]\npage = "page"')
    assert style(api) == NumberPages("page", may_omit_items=True)


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ('cursor = "x"\nnext = "next"\nitems = "data"', 'no parameter "x"'),
        ('cursor = "after"\nnext = "x"\nitems = "data"', 'nothing at next = "x"'),
        (
            'cursor = "after"\nnext = "has_more"\nitems = "data"',
            "next = .* is of type boolean",
        ),
        (
            'cursor = "after"\nnext = "next"\nmore = "next"\nitems = "data"',
            "more = .* is of type string",
        ),
        ('cursor = "after"\nnext = "next"', "not a list; say where"),
        ('cursor = "after"\nnext = "next"\nitems = "next"', "no list at items"),
        ('page = "x"\nitems = "data"', 'no query parameter "x"'),
        ('cursor = "after"', "cursor needs next"),
        ('items = "data"', "needs one of cursor"),
        ('cursor = "after"\nnext = "next"\npage = "x"', "needs one of cursor"),
        ("link = false", "needs one of cursor"),
        ('link = true\ntotal = "x"', "total is only for offset"),
        ('link = true\nnext = "x"', "next is only for cursor"),
        ("link = true\nstart = 1", "start is the number"),
        ('page = "x"\nstart = -1', "start is the number"),
        ('link = "a..b"', "not valid"),
        ('link = true\nwrong = "x"', "wrong"),
    ],
)
def test_entries_that_do_not_fit(make, entry, message):
    with pytest.raises(GenerateError, match=message):
        make(
            spec(paths(ref("ItemList"), query("after")), SCHEMAS),
            f'[[pagination]]\noperations = ["listItems"]\n{entry}',
        )


def test_entries_that_match_nothing(make):
    definition = spec(paths(ref("ItemList"), query("after")), SCHEMAS)
    with pytest.raises(GenerateError, match=r"pagination\.other"):
        make(definition, CURSOR.replace('"*"', '"*", "other"'))
    with pytest.raises(GenerateError, match=r"pagination\.skip\.other"):
        make(definition, CURSOR + 'skip = ["other"]')
    with pytest.raises(GenerateError, match=r"pagination\.\*"):
        make(definition, CURSOR + 'skip = ["listItems"]')


def test_an_entry_with_both_names_of_an_operation(make):
    entry = CURSOR.replace('"*"', '"listItems", "GET /items", "list*"')
    assert style(make(spec(paths(ref("ItemList"), query("after")), SCHEMAS), entry))


def test_an_answer_that_may_be_no_list(make):
    either = {"oneOf": [array(ITEM), obj([], id=STR)]}
    entry = '[[pagination]]\noperations = ["%s"]\npage = "page"'
    with pytest.raises(GenerateError, match="match nothing"):
        make(spec(paths(either, query("page"))), entry % "*")
    with pytest.raises(GenerateError, match="not a list"):
        make(spec(paths(either, query("page"))), entry % "listItems")
    with pytest.raises(GenerateError, match="no list at items"):
        make(
            spec(paths(obj([], x=either), query("page"))),
            entry % "listItems" + '\nitems = "x"',
        )


def test_the_first_entry_that_fits_counts(make):
    number = '[[pagination]]\noperations = ["*"]\npage = "page"\nitems = "data"\n'
    both = {
        **paths(ref("ItemList"), query("after")),
        **paths(ref("ItemList"), query("page"), path="/b"),
    }
    both["/b"]["get"]["operationId"] = "listOthers"
    both["/b"]["get"]["tags"] = ["others"]
    api = make(spec(both, SCHEMAS), CURSOR + number)
    assert isinstance(style(api), CursorPages)
    assert isinstance(endpoint_of(api.others.list).options["pagination"], NumberPages)


def test_an_operation_can_refuse(make):
    definition = spec(
        paths(ref("ItemList"), query("after"), **{"x-fern-pagination": FERN}), SCHEMAS
    )
    assert "Paginated" in make.run(definition).files["client.py"]
    result = make.run(definition, "[operations.listItems]\npagination = false")
    assert "Paginated" not in result.files["client.py"]
    result = make.run(definition, "[operations.listItems]\nnone_on = 404")
    assert "Paginated" not in result.files["client.py"]


# -- extensions of other generators -------------------------------------------

FERN = {
    "cursor": "$request.after",
    "next_cursor": "$response.next",
    "results": "$response.data",
}


def speakeasy(kind, name=None, where="parameters", what=None, **outputs):
    inputs = [{"name": name, "in": where, "type": what}] if name else []
    return {"type": kind, "inputs": inputs, "outputs": outputs}


@pytest.mark.parametrize(
    ("name", "data", "expected"),
    [
        ("fern", FERN, CursorPages("after", "next", items="data")),
        ("fern", True, CursorPages("after", "next", items="data")),
        (
            "fern",
            {
                "offset": "$request.page",
                "results": "$response.data",
                "has-next-page": "$response.has_more",
            },
            NumberPages("page", items="data", more="has_more"),
        ),
        (
            "fern",
            {
                "offset": "$request.page",
                "results": "$response.data",
                "step": "$request.limit",
            },
            OffsetPages("page", items="data"),
        ),
        (
            "fern",
            {"next_uri": "$response.next", "results": "$response.data"},
            LinkPages("next", items="data"),
        ),
        (
            "speakeasy",
            speakeasy(
                "cursor",
                "after",
                what="cursor",
                results="$.data",
                nextCursor="$.data[-1].id",
            ),
            CursorPages("after", "data[-1].id", items="data"),
        ),
        (
            "speakeasy",
            speakeasy(
                "cursor",
                "after",
                what="cursor",
                nextCursor="$.data[(@.length-1)]['id']",
            ),
            CursorPages("after", "data[-1].id", items="data"),
        ),
        (
            "speakeasy",
            speakeasy("url", nextUrl="$.next", results="$.data[*]"),
            LinkPages("next", items="data"),
        ),
        (
            "speakeasy",
            speakeasy("offsetLimit", "page", what="page", results="$.data"),
            NumberPages("page", items="data"),
        ),
        (
            "speakeasy",
            speakeasy("offsetLimit", "page", what="offset", results="$.data"),
            OffsetPages("page", items="data"),
        ),
    ],
)
def test_extensions(make, name, data, expected):
    more = {"x-fern-pagination": FERN}
    operation = {f"x-{name}-pagination": data}
    definition = spec(
        paths(ref("ItemList"), query("after", "page"), **operation), SCHEMAS, **more
    )
    assert style(make(definition)) == expected


@pytest.mark.parametrize(
    ("name", "data", "message"),
    [
        (
            "fern",
            {"type": "custom", "results": "$response.data"},
            "no cursor, link or offset",
        ),
        (
            "fern",
            {"offset": "$request.after", "results": "$response.data"},
            "may be an offset or a page",
        ),
        ("fern", {**FERN, "cursor": "$request.other"}, 'no parameter "other"'),
        ("fern", {**FERN, "results": "$request.data"}, "does not begin with"),
        (
            "fern",
            {**FERN, "results": '$response.data"); import os; ("'},
            "is not known|no list",
        ),
        ("fern", {**FERN, "next_cursor": None}, "does not begin with"),
        ("fern", 3, "does not begin with"),
        ("speakeasy", {"type": "new"}, "type 'new' is not known"),
        ("speakeasy", "x", "type None is not known"),
        (
            "speakeasy",
            speakeasy("cursor", nextCursor="$.next"),
            "the cursor is not given",
        ),
        (
            "speakeasy",
            speakeasy("cursor", "after", what="cursor", nextCursor="$.data[?(@.x)]"),
            "is not known",
        ),
        ("speakeasy", speakeasy("url", nextUrl="$"), "needs one of|not"),
    ],
)
def test_extensions_that_cannot_be_used(make, name, data, message):
    definition = spec(
        paths(ref("ItemList"), query("after"), **{f"x-{name}-pagination": data}),
        SCHEMAS,
    )
    api = make(definition)
    assert "pagination" not in endpoint_of(api.items.list).options
    (place,) = note(make.result, f"x-{name}-pagination")
    assert place.startswith("GET /items: ")
    import re

    assert re.search(message, place)


def test_texts_of_extensions_stay_texts(make):
    evil = "x\"'); import os; ('\\"
    schemas = {"L": obj([evil, "data"], data=array(ITEM), **{evil: STR})}
    data = {"type": "url", "outputs": {"results": "$.data", "nextUrl": "$.y"}}
    definition = spec(
        paths(ref("L"), query(evil), **{"x-speakeasy-pagination": data}), schemas
    )
    make(definition)
    entry = (
        '[[pagination]]\noperations = ["*"]\n'
        f'cursor = {json.dumps(evil)}\nnext = {json.dumps([evil])}\nitems = "data"'
    )
    assert style(make(definition, entry)) == CursorPages(evil, next=evil, items="data")


def test_the_second_extension_is_tried(make):
    both = {"x-speakeasy-pagination": {"type": "new"}, "x-fern-pagination": FERN}
    api = make(spec(paths(ref("ItemList"), query("after"), **both), SCHEMAS))
    assert style(api) == CursorPages("after", "next", items="data")
    assert note(make.result, "x-speakeasy-pagination")


@pytest.mark.parametrize("name", ["page[after]", "a.b", "$cursor", "x y"])
def test_a_query_parameter_can_have_any_name(make, name):
    entry = (
        '[[pagination]]\noperations = ["*"]\n'
        f'cursor = {json.dumps(name)}\nnext = "next"\nitems = "data"'
    )
    api = make(spec(paths(ref("ItemList"), query(name)), SCHEMAS), entry)
    assert style(api) == CursorPages(name, "next", items="data")
    data = speakeasy(
        "cursor", name, what="cursor", nextCursor="$.next", results="$.data"
    )
    operation = {"x-speakeasy-pagination": data}
    api = make(spec(paths(ref("ItemList"), query(name), **operation), SCHEMAS))
    assert style(api) == CursorPages(name, "next", items="data")
    with pytest.raises(GenerateError, match="no parameter"):
        make(
            spec(paths(ref("ItemList"), query("other")), SCHEMAS),
            entry.replace('"*"', '"listItems"'),
        )


# -- suggestions --------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "parameters", "text"),
    [
        (
            obj(["data"], data=array(ITEM), has_more=BOOL),
            query("after"),
            'cursor = "after", next = "data[-1].id", more = "has_more", items = "data"',
        ),
        (
            LIST,
            query("cursor"),
            'cursor = "cursor", next = "next", more = "has_more", items = "data"',
        ),
        (
            obj([], data=array(ITEM), next={**STR, "format": "uri"}),
            query("cursor"),
            'link = "next", items = "data"',
        ),
        (
            obj([], data=array(ITEM), total=INT),
            query(offset=INT),
            'offset = "offset", items = "data", total = "total"',
        ),
        (array(ITEM), query(page=INT), 'page = "page"'),
        (
            obj([], data=array(ITEM), next_page=INT),
            query(page=INT),
            'page = "page", items = "data"',
        ),
        (array(ITEM), query("after"), 'cursor = "after", next = "[-1].id"'),
        (array(STR), query("after"), None),
    ],
)
def test_suggestions(make, answer, parameters, text):
    definition = spec(paths(answer, parameters), SCHEMAS)
    (place,) = note(make.run(definition), "list in pages")
    assert place == ("GET /items" if text is None else f"GET /items: {text}")
    if text is not None:
        # What it suggests works.
        entry = '[[pagination]]\noperations = ["*"]\n' + text.replace(", ", "\n")
        make(definition, entry)
        assert make.result.notes == {}


def test_no_suggestion_without_a_list(make):
    assert make.run(spec(paths(ITEM, query("page")))).notes == {}
    assert make.run(spec(paths(LIST, query("filter")), SCHEMAS)).notes == {}


# -- events -------------------------------------------------------------------


def streaming(schema=None, request=None, answer=ITEM, key="schema", **more):
    content = {EVENTS: {} if schema is None else {key: schema}}
    if answer is not None:
        content = {JSON: {"schema": answer}, **content}
    operation = {
        "operationId": "createItem",
        "tags": ["items"],
        "responses": {"200": {"description": "", "content": content}},
        **more,
    }
    if request is not None:
        operation["requestBody"] = request
    return {"/items": {"post": operation}}


def result_of(api, name="create"):
    import inspect

    return str(inspect.signature(getattr(type(api.items), name)).return_annotation)


CHUNK = obj(["text"], text=STR)


def test_two_methods_for_json_and_events(make):
    request = body(
        obj(["model"], model=STR, stream={"type": ["boolean", "null"]}), required=True
    )
    api = make(spec(streaming(ref("Chunk"), request), {"Chunk": CHUNK}))
    assert endpoint_of(api.items.create).options["json"] == {"stream": False}
    answer = b'data: {"text": "a"}\n\ndata: [DONE]\n\n'
    make.mock.on("POST", "/items", content=answer, headers={"Content-Type": EVENTS})
    with api.items.create_stream(model="m") as events:
        assert list(events) == [Event(make.models.Chunk(text="a"))]
    assert json.loads(make.mock.requests[0].content) == {"model": "m", "stream": True}
    make.mock.on("POST", "/items", json={"id": "x"})
    assert api.items.create(model="m").id == "x"
    assert json.loads(make.mock.requests[1].content) == {"model": "m", "stream": False}
    code = make.result.files["async_client.py"]
    assert "async def create(" in code
    assert "    def create_stream(" in code
    assert "AsyncStream[Event[Chunk]]" in code


def test_a_body_that_only_has_the_key(make):
    api = make(spec(streaming(CHUNK, body(obj([], stream=BOOL)))))
    assert json.loads(build_request(api.items.create_stream).content) == {
        "stream": True
    }


def test_the_key_in_a_model_stays_but_the_fixed_one_wins(make):
    schemas = {"Order": obj(["n"], n=INT, stream=BOOL)}
    api = make(spec(streaming(CHUNK, body(ref("Order"), required=True)), schemas))
    request = build_request(
        api.items.create_stream, make.models.Order(n=1, stream=False)
    )
    assert json.loads(request.content) == {"n": 1, "stream": True}


def test_the_key_in_the_query(make):
    api = make(spec(streaming(CHUNK, parameters=query("a", stream=BOOL))))
    assert build_request(api.items.create_stream, a="x").url.endswith(
        "/items?a=x&stream=true"
    )
    assert build_request(api.items.create).url.endswith("/items?stream=false")


def test_the_key_in_a_form(make):
    form = body(
        obj(["a"], a=STR, stream=BOOL),
        "application/x-www-form-urlencoded",
        required=True,
    )
    api = make(spec(streaming(CHUNK, form)))
    assert build_request(api.items.create_stream, a="x").content == b"a=x&stream=true"
    assert build_request(api.items.create, a="x").content == b"a=x&stream=false"


def test_without_a_key_the_accept_header_decides(make):
    api = make(spec(streaming(CHUNK)))
    assert build_request(api.items.create_stream).headers["Accept"] == EVENTS
    assert build_request(api.items.create).headers["Accept"].startswith(JSON)


def test_a_key_that_can_only_be_true(make):
    api = make(spec(streaming(CHUNK, body(obj([], n=INT, stream={"const": True})))))
    assert "Stream[" in result_of(api)
    assert not hasattr(api.items, "create_stream")
    assert json.loads(build_request(api.items.create, n=1).content) == {
        "n": 1,
        "stream": True,
    }
    assert note(make.result, "stream is always true") == ["POST /items"]


def test_choosing_one_of_the_two(make):
    definition = spec(streaming(CHUNK, body(obj([], n=INT, stream=BOOL))))
    entry = '[operations.createItem]\nresult_media = "{}"'
    api = make(definition, entry.format(EVENTS))
    assert "Stream[" in result_of(api)
    assert endpoint_of(api.items.create).options["json"] == {"stream": True}
    api = make(definition, entry.format(JSON))
    assert "Stream[" not in result_of(api)
    assert endpoint_of(api.items.create).options["json"] == {"stream": False}
    assert not hasattr(api.items, "create_stream")
    with pytest.raises(GenerateError, match="no result of type"):
        make(definition, entry.format("text/html"))


def test_choosing_another_media_type(make):
    definition = spec(paths(ITEM))
    definition["paths"]["/items"]["get"]["responses"]["200"]["content"]["text/csv"] = {
        "schema": STR
    }
    api = make(definition, '[operations.listItems]\nresult_media = "text/csv"')
    assert result_of(api, "list") == "<class 'str'>"


def test_none_on_is_for_the_method_without_events(make):
    api = make(spec(streaming(CHUNK)), "[operations.createItem]\nnone_on = 404")
    assert endpoint_of(api.items.create).options["none_on"] == 404
    assert "none_on" not in endpoint_of(api.items.create_stream).options


def test_the_name_of_the_second_method_is_free(make):
    both = streaming(CHUNK)
    both["/other"] = {
        "post": {
            "operationId": "createStreamItem",
            "tags": ["items"],
            "responses": ok(),
        }
    }
    both["/more"] = {
        "post": {"operationId": "create_stream", "tags": ["items"], "responses": ok()}
    }
    api = make(spec(both))
    assert endpoint_of(api.items.create_stream).path == "/more"
    assert make.result.endpoints == 4


def envelope(data, event="x", **more):
    return obj(
        ["event", "data"], event={"type": "string", "const": event}, data=data, **more
    )


DONE = obj([], event={"const": "done"}, data={"type": "string", "enum": ["[DONE]"]})
A, B = obj(["kind"], kind={"const": "a"}), obj(["kind"], kind={"const": "b"})


@pytest.mark.parametrize(
    ("schema", "key", "expected"),
    [
        (None, "schema", "str"),
        (STR, "schema", "str"),
        (ref("A"), "schema", "A"),
        ({"type": "integer"}, "schema", "int"),
        ({"oneOf": [ref("A"), {"const": "[DONE]"}]}, "schema", "A"),
        (
            {"oneOf": [ref("A"), {"oneOf": [ref("B"), {"const": "[DONE]"}]}]},
            "schema",
            "Union[A, B]",
        ),
        (
            {
                "anyOf": [
                    envelope(ref("A")),
                    envelope(ref("B"), "y", enabled=BOOL),
                    DONE,
                ]
            },
            "schema",
            "Union[A, B]",
        ),
        ({"anyOf": [envelope(ref("A")), envelope(ref("A"), "y")]}, "schema", "A"),
        (obj([], id=STR, data=ref("A")), "schema", "A"),
        (obj([], id=STR, data=STR), "schema", "str"),
        (
            envelope(
                {"type": "string", "contentMediaType": JSON, "contentSchema": ref("A")}
            ),
            "schema",
            "A",
        ),
        (
            envelope(
                {"type": "string", "contentMediaType": JSON, "contentSchema": STR}
            ),
            "schema",
            "Json[str]",
        ),
        ({"oneOf": [envelope(STR), envelope(ref("A"))]}, "schema", "str"),
        (obj([], data=ref("A")), "itemSchema", "A"),
        (obj([], data={"type": "string"}), "itemSchema", "str"),
        (obj([], event=STR), "itemSchema", "Any"),
    ],
)
def test_the_data_of_events(make, schema, key, expected):
    make(spec(streaming(schema, answer=None, key=key), {"A": A, "B": B}))
    assert f"-> Stream[Event[{expected}]]:" in make.result.files["client.py"]


def test_an_envelope_is_a_guess_that_can_be_changed(make):
    definition = spec(streaming(envelope(ref("A")), answer=None), {"A": A})
    assert note(make.run(definition), "events described as a whole") == ["POST /items"]
    make(definition, '[operations.createItem]\nevents = "envelope"')
    assert make.result.notes == {}
    make(definition, '[operations.createItem]\nevents = "data"')
    assert "Stream[Event[ItemCreateResultEvent]]" in make.result.files["client.py"]
    wrapped = spec(streaming(obj([], data=ref("A")), answer=None), {"A": A})
    make(wrapped, '[operations.createItem]\nevents = "envelope"')
    assert "Stream[Event[A]]" in make.result.files["client.py"]


def test_models_can_have_the_names_of_the_library(make):
    names = {"Event": obj(["x"], x=INT), "Paginated": obj([], event=ref("Event"))}
    make(spec(paths(ref("Paginated")), names))
    assert {"class Event:", "class Paginated:"} <= set(
        make.result.files["models.py"].splitlines()
    )
    # If the client needs the one of wirecall, the model gets another name.
    api = make(spec(streaming(ref("Event")), names))
    make.mock.on(
        "POST",
        "/items",
        content=b'data: {"x": 1}\n\n',
        headers={"Content-Type": EVENTS},
    )
    (event,) = list(api.items.create_stream())
    assert isinstance(event, Event)
    assert event.data.x == 1


def test_a_union_that_contains_itself(make):
    schemas = {"U": {"oneOf": [ref("A"), ref("U")]}, "A": A}
    make.run(spec(streaming(ref("U"), answer=None), schemas))
