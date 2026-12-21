# Pagination

Dec 20, 2026 · implemented in version 0.4.0

Many endpoints return a long list in pages. An endpoint declares how its pages are
linked, and returns an object to loop over:

```python
class Customers(Service, path="/v1/customers"):
    @GET(pagination=CursorPages("starting_after", next="data[-1].id", more="has_more", items="data"))
    def list(self, *, limit: Optional[int] = None) -> Paginated[Customer]:
        """List the customers."""
        ...

for customer in api.customers.list(limit=100):   # sends a request for each page
    ...
```

```python
class AsyncCustomers(AsyncService, path="/v1/customers"):
    @GET(pagination=...)                          # the same
    def list(self, *, limit: Optional[int] = None) -> AsyncPaginated[Customer]: ...

async for customer in api.customers.list(limit=100):
    ...
```

The async form is a plain `def` without `await`, like the one of an
[`AsyncStream`](async.md). It needs no `async with`: each page is read into memory,
so no connection stays open between pages, and leaving the loop early leaks nothing.

## What real APIs do

About 750 GET endpoints in 9 of 11 public definitions have a parameter for pages. Their styles:

| Style | Example | Declared as |
| --- | --- | --- |
| The last item is the cursor | Stripe: `starting_after`, `has_more` | `CursorPages("starting_after", next="data[-1].id", more="has_more", items="data")` |
| A cursor in the body | Asana: `offset` from `next_page.offset` | `CursorPages("offset", next="next_page.offset", items="data")` |
| The same, with a flag | OpenAI: `after` from `last_id`, `has_more` | `CursorPages("after", next="last_id", more="has_more", items="data")` |
| A cursor sent in a JSON body | Plaid: `cursor`, `next_cursor` | `CursorPages("cursor", into="body", …)` |
| A `Link` header | GitHub | `LinkPages()`, or `LinkPages(items="secrets")` |
| A link in the body | Spotify: `next`; Twilio: `next_page_uri`, which is relative | `LinkPages(next="next", items="items")` |
| An offset | Box: `offset`, with `limit` and `total_count` in the answer | `OffsetPages("offset", step="limit", total="total_count", items="entries")` |
| A page number | Many smaller APIs | `NumberPages("page", items="results", pages="total_pages")` |

## Declaring the pages

`pagination=` is an option of the endpoint decorators. It and the result type need each other: one
without the other is an error when the class is created. There is no setting for a whole client. Its
name would be reserved on every service, and a constant in the module does the same:

```python
_PAGES = CursorPages("starting_after", next="data[-1].id", more="has_more", items="data")
```

All four classes are frozen dataclasses, with these arguments in common:

| Argument | Meaning |
| --- | --- |
| `items` | Where the list is in the JSON body. `None`, the default, means that the body is the list |
| `more` | Where a boolean says whether there are more pages. If it is there, it decides |
| `may_omit_items` | `True` if the API leaves the list out when it is empty, as Google does |

**Places** are written as in Python, without quotes: `data`, `meta.next`, `data[-1].id`. A tuple of
steps, such as `("a.b", -1)`, reaches keys with dots. A small parser reads them when the class is
created. It knows names, dots and whole numbers in brackets, and nothing is ever evaluated.

| Class | Next page | It ends when |
| --- | --- | --- |
| `CursorPages(param, next, into="query")` | `param` gets the value at `next` | `more` is false, or the value is missing, `null` or empty |
| `LinkPages(next=None)` | The URL at `next`, or the `Link` header with `rel="next"` | `more` is false, or there is no link |
| `OffsetPages(param, step=None, total=None, start=0)` | `param` grows by the number at `step`, or by the number of items | `more` is false, or `total` is reached. Without `more` and `total`: at an empty page |
| `NumberPages(param, pages=None, start=1)` | `param` grows by one | `more` is false, or as many pages as `pages` says are read, counted from `start`. Without both: at an empty page |

- **The caller can begin anywhere.** An offset or page number that the call gives is the first one;
  `start` is only for calls without it.
- **`start` is where the API begins counting**, 0 or 1, not a place to skip to: `total` and `pages`
  are counted from it. To skip items, give the offset in the call.
- **A page that is not full is not the last one.** Servers limit the page size and filter items, so
  stopping there would lose data. The price is one more request.
- **An empty page** without `step` ends `OffsetPages`, whatever `total` says, because the offset could
  not grow. If `total`, `more` or `pages` are missing from an answer, the rule without them applies.
- **`step` matters** for servers that filter after cutting the page, as Box does. Counting the items
  that arrived would then repeat some.
- With `into="body"`, `param` is a place in the JSON body, such as `options.cursor`.

## The result

```python
class Paginated(Iterable[T]):
    def __iter__(self) -> Iterator[T]: ...
    def pages(self, *, start: Union[str, int, None] = None) -> Iterator[Page[T]]: ...

class AsyncPaginated(AsyncIterable[T]):
    def __aiter__(self) -> AsyncIterator[T]: ...
    def pages(self, *, start: Union[str, int, None] = None) -> AsyncIterator[Page[T]]: ...

class Page(Generic[T]):         # the same in both forms
    items: List[T]
    response: BaseResponse      # its body has been read
    next: Union[str, int, None] # the cursor, offset, number or complete URL to go on with
    last: bool                  # whether the loop ends here
```

- **Nothing is sent before the first item or page is asked for.** Wrong arguments raise at the
  call, and errors of the server in the loop. It cannot be otherwise in async clients, and the two
  forms should agree.
- **Each loop starts again** with the first page, and sends the requests again. Use `list(...)` to
  keep the items.
- **Everything else in a page** is in its response: `page.response.parse(CustomerList).total_count`.
  This also serves endpoints with several lists, such as `/transactions/sync` of Plaid.
- **`next` can be there on the last page.** `/transactions/sync` of Plaid always gives a cursor, and
  wants it for the next visit, days later.
- **`last` can be false although the next page is empty**, if only that shows the end.
- **Each loop has its own state.** The call keeps the finished request, and each loop changes a copy,
  so two loops do not disturb each other.
- **`start` resumes** with a `page.next` that was kept, whatever the style. A web server can hand it
  to its own clients. The other arguments of the call have to be the same.

## Rules for each request

Each page is a normal call through `Client.send`, with authentication, redirects and
[retries](sending.md). So an error in the middle of a list raises in the loop. An
explicit iterator can then be asked again with `next()`, and repeats the request of the page that
failed, because nothing of it was given out. So the iterators are classes: a Python generator would be
finished after the error.

- **The deadline is for each page**, and starts when the page is asked for. The caller works
  between the pages, and that time must not count.
- **An automatic `Idempotency-Key` is new for each page.** With the old one, the server would answer
  with the first page again. A page that failed and is asked for again keeps its key.
- **A link replaces the whole URL** with its query. The parameters of the call are not added again, or
  `page=1` would come back.
- **Links must stay at home.** A link is resolved against the URL that answered. If it leads to
  another origin than the endpoint's, it is an error and nothing is sent: pages elsewhere are
  almost always a mistake or an attack, and a client for a test server must not reach the real one.
  One exception: `http` in place of `https`, for the same host and with the usual ports, is opened with
  `https`, because servers behind a proxy often write it. A link with a user name is an error. The same check applies to `start`.
- **Endless loops are an error.** If the next request would be the same as that of a page already read
  in this loop, `PageError` is raised. Some servers also answer every number after the last one with the
  last page. So it is raised too if `OffsetPages` or `NumberPages` have no `more`, `total` or `pages`,
  and a page has the same body as the one before. This counts only for lists of objects, because
  simple values may repeat. A server that invents new cursors for ever cannot be told from a long list.
- **Contradictions are an error**, not the end: `more` is true, but there is no cursor or link.
- A body that is sent has to be repeatable. JSON is.

`PageError` is a `WirecallError` with the `response`. Something
else in place of the list is always a `DecodeError`. A missing list, or an empty body, is one unless
`may_omit_items` is set. `null` counts as empty, because servers written in Go send it for an empty
list. A `step`, `total` or `pages` has to be a whole number, and `step` more than zero. A cursor is text or a
whole number. Anything else is a `PageError`; `true` is not a number here.

**What nobody can check:** if the place of the cursor is misspelled, and the API has no `more`, the
loop ends after one page, because many APIs leave the cursor out on the last one. The generator
checks places against the definition. For handwritten clients the guide says to test two pages.

## What does not fit

- `none_on`, `stream=True`, `raise_for_status=False`, `WithResponse` and generators cannot be
  combined with `Paginated`. `HEAD` cannot either.
- Going backwards, as with `ending_before` of Stripe: call again with the cursor.
- Fetching pages in advance or at the same time. Most cursors do not allow it.

## Left for later

**Own strategies.** The four classes share an internal interface. It becomes public, like `Reader`, when
somebody needs a fifth style.

## Tests and tools

`MockTransport` already answers a list of responses in turn. `assert_same_api` compares
`Paginated[T]` with `AsyncPaginated[T]`, and the strategies.

## In the generator

OpenAPI cannot describe pagination, so the generator does not guess. It uses, in this order:

1. The settings:

   ```toml
   [[pagination]]
   operations = ["*"]             # or ids, or "GET /v1/customers"
   cursor = "starting_after"      # or page =, offset =, or link = true, or link = "next"
   next = "data[-1].id"
   more = "has_more"
   items = "data"
   ```

   The first entry that fits an endpoint counts. An endpoint fits if it has the parameter, a
   value that is always a list and the other places, with the right types. One that is named without a wildcard has to fit,
   or it is an error. So is a pattern that fits nothing. `skip = ["..."]` excludes some endpoints from
   an entry.
2. The extensions `x-speakeasy-pagination` and `x-fern-pagination`, which are checked in the same way.
   One that cannot be used is noted, and the other one is tried. Fern's `offset` means an offset or
   a page number. With `step` it is an offset, and without it a page number only if the parameter has
   `page` in its name; otherwise it is noted.

`items = "*"` stands for the only list of the answer, whatever its name. GitHub needs it, because
each of its lists has another name. `link = true` with a wildcard fits only answers that declare the
header `Link`.

Two values come from the definition: `may_omit_items`, if the list is not a required field or the
answer may be empty, and the number of the first page, if the parameter has the default 0 or 1.

Endpoints that look paginated and are in neither get a note, with an entry for the settings that would
fit them. `pagination = false` in the settings of an operation turns it off.

- The method keeps all its parameters, also the cursor, so that a call can begin anywhere.
- The model of the page is still written, for `page.response.parse(...)`, and the docstring names it.
- A strategy that several endpoints share becomes a constant at the top of the file.
- All texts from the definition are written as literals, as everywhere.

With one to three entries for each API, 658 endpoints in nine public definitions become paginated:
Stripe 133, Asana 77, Box 53, GitHub 204, OpenAI 87, Plaid 22, Spotify 18, Twilio 60 and Train 4.
