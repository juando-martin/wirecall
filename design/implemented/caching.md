# Caching

Dec 22, 2026 · implemented

A client can keep the answers of `GET` requests and use them again instead of asking the server. It
is off by default.

```python
class Shop(Client):
    cache = Cache()                               # follow what the server says

    @GET("/countries", cache=Cache(ttl=3600))     # or keep it for an hour
    def countries(self) -> List[Country]: ...

    @GET("/stock/{item_id}", cache=None)          # never
    def stock(self, item_id: int) -> Stock: ...
```

It is the same in async clients. The answers are in memory, belong to one client, and are gone when
the client is.

## Goals

1. **Never give one account the answer of another.** In doubt, wirecall asks the server or raises.
2. **Never keep an answer after the same client has changed what is at its path.** Other paths are
   the author's concern; see [below](#after-a-change).
3. Few settings. A wrong choice in doubt costs a request, not a wrong result.

## Declaring it

`Cache(ttl=None, *, key=None)`

| Argument | Meaning |
| --- | --- |
| `ttl` | Seconds for which an answer is used without asking, finite and not negative. `None` follows the headers of the server. `0` always asks, but may get a 304 |
| `key` | A function of the request that names whose answer it is, for credentials that change; see [below](#whose-answer-it-is) |

`cache` is a setting like `retry`: the endpoint wins over the service, and the service over the
client; `with_options(cache=...)` wins over all, except that `cache=None` on an endpoint always
holds. **A `Cache` without `key` takes the `key` of the next level**: the endpoint, the service, the
client. So it is written once, and `with_options(cache=Cache(ttl=0))` on a client keeps accounts
apart. To ask again now, use `api.with_options(cache=Cache(ttl=0))`; the new answer replaces the
kept one for everyone who shares the store.

`clear_cache(client, path=None)` forgets the answers of one path, or everything:

```python
api.pets.update(1, pet)       # forgets /pets/1 by itself
clear_cache(api, "/pets")     # the list too, on all its pages
clear_cache(api)              # everything
```

- The path is written as in `client.request()`: after `base_url`, with the path of the service, and
  with real values, as in `"/users/5/orders"`. An absolute URL works too, for an endpoint with
  another server.
- It forgets the path with any query and for every account, as a change does, but not the paths
  below it: `"/pets"` leaves `/pets/1`.
- A path with a query, a fragment or a placeholder such as `{pet_id}` is a `ValueError`, because it
  would never match.
- Letters and spaces may be written plainly: `"/pets/a b"` finds `/pets/a%20b`. Both sides are
  brought to one encoded form before they are compared. Only a slash inside a value has to be
  written as `%2F`.
- A path without a kept answer is no error. The function returns how many answers it forgot, so that
  a test can notice a path that never matches.
- It works in the same way for an async client, without `await`, and for a copy made by
  `with_options()`, which shares the store.

`cache_info(client)` tells what is kept, to find out why an answer is old and whether the cache
helps:

```python
info = cache_info(api)
info.hits, info.revalidated, info.misses    # 120, 8, 15
info.size, info.limit                       # bytes used, and cache_size
for item in info.entries:
    print(item.url, item.age, item.size)    # https://api.example.com/pets?page=2 42.0 1830
```

- `hits` are calls answered without a request, `revalidated` those answered after a 304, and
  `misses` all others that took part, also those that failed. Calls that do not take part, as with
  `cache=None`, are not counted. The numbers count from when the client was made, for all its
  copies, and `clear_cache()` does not reset them.
- `entries` has the answers, the one unused for longest first. `url` hides secrets as `describe()`
  does. `age` is in seconds, as in the `Age` header, and `size` in bytes, with the key.
- **It has no bodies, headers or accounts**, because its output ends up in logs. Two accounts with
  the same URL give two entries that do not say whose they are.
- It does not say whether an answer is still fresh. That depends on the `ttl` of the endpoint that
  asks, and two endpoints can have the same URL.
- It is a copy, taken in one step under the lock: frozen dataclasses, `CacheInfo` and `CacheEntry`.
  Taking it does not count as use. Without a cache, everything is zero and empty.

Both are functions and not methods, so that only two names become reserved on clients: `cache` and
`cache_size`, the limit in bytes (16 MiB).

## What is kept

A request takes part if all of this holds:

- Its method is `GET`, it has no body, and its result is not a stream.
- It has none of the headers with which a caller handles this alone: `Cache-Control`, `Pragma`,
  `Range`, `If-*`.

An answer is kept if all of this holds:

- Its status is 200, and no redirect led to it.
- It has no `Cache-Control: no-store`, no `Set-Cookie` and no `Vary: *`.
- There is a `ttl`, or its headers make it fresh for some time, or it has an `ETag` or
  `Last-Modified`.
- It is not larger than a quarter of `cache_size`. The size counts the key too.
- No later request for the same key has ended already, so a slow request never replaces a newer
  answer, nor a newer decision not to keep one.

What is kept is the body and the headers, not the object made of them. Each call converts them
again, so a caller that changes its result changes nothing for others.

**Some endpoints do not inherit `cache`** from the client or the service, but take it from their own
decorator:

- `Paginated` results: pages of different ages could repeat or miss items.
- Generators: many of them ask again until something is ready, and would get the same answer for
  ever.

`cache=Cache(...)` on a stream, on a generator or on another method than `GET` is an error when the
class is created.

## How long

With `ttl`, its seconds count from when the request was sent, whatever the server says about
freshness, except `no-store`. Without it, the rules of a private cache in RFC 9111 apply:

- `max-age`, or else `Expires` minus `Date`. An invalid value, a date without a time zone, or
  `max-age` twice, means that it is old. `s-maxage` is only for shared caches, so it is ignored.
  `no-cache` means that it is always old.
- The age includes the `Age` header and the time of the request. Time counts on the monotonic and on the wall clock, whichever has gone further, because the first can stand still while a computer sleeps.
- There is no guessed freshness (section 4.2.2) for an answer without these headers.

An old answer with an `ETag` or `Last-Modified` is asked for with `If-None-Match` and
`If-Modified-Since`. After a 304, the kept body is the result, and its headers are updated (section
3.2), except those that describe the bytes, such as `Content-Type`. The old `Age` and `Date` do not
stay. The rules above are applied again, because a 304 can bring `no-store`. If the 304 has an `ETag` that the kept answer does not have, apart from the `W/` of a weak one, or came after a redirect, the request is sent again
without conditions.

A kept answer has an `Age` header with its age now. A call whose deadline has passed raises
`DeadlineExceeded`, even if there is a kept answer.

If the server cannot be reached or answers 5xx, the call fails as without a cache. An old answer is
not used in its place.

**`wait_until()` always asks**, as with `ttl=0`. Otherwise it would poll its own cache.

## Whose answer it is

The key of an answer has:

- the URL with its query;
- **all headers of the request before authentication**, except `traceparent`, `tracestate`,
  `baggage`, `X-Request-Id` and `X-Correlation-Id`. The order of values of one name counts. `Accept`
  is one of them, so two endpoints with one URL share an answer only if they accept the same media
  type. So `Vary` is satisfied always, and a header such as `X-Tenant` keeps answers apart even if
  the server forgot `Vary`. An answer whose `Vary` names one of the five is not kept;
- **the `Auth` object**, compared by identity. A copy of the client with another `auth` shares the
  memory, but not the answers.

This works for objects that stand for one account: `BasicAuth`, `ApiKeyAuth`, `BearerAuth` with a
text, `RefreshingAuth`, which holds one token for all calls, and `MultiAuth` of these, but not
subclasses. It does not for `BearerAuth` with a function, which may return the token of the current
user, nor for an `Auth` class of the author. These raise a `TypeError` at the first call, which asks
for `key`:

```python
cache = Cache(ttl=60, key=lambda request: str(current_user.get().id))
```

It returns a `str`, which must differ whenever the answers may: for each account, and also for each
tenant or set of permissions, if one account has tokens with different ones. The key has the `Auth`
object also if there is a `key`.

Cookies are kept in the transport, below the cache. So a transport with the attribute
`keeps_cookies` needs `key` too: `HttpxTransport(cookies=True)` has it, and a transport of the
author that identifies the user must set it.

## After a change

Any request with another method than `GET`, `HEAD`, `OPTIONS`, `TRACE` or `PROPFIND` forgets the
answers of its path, with any query and for every account. This happens when the call has ended,
also with an error, because the request may have arrived. It counts for **every request that is
really sent**: after a 307, the path to which it led is forgotten too, and so is the path before an `Auth` object changed it. If the result is a stream, it happens once more when the stream ends. A 404 or 410 to any request
does the same, also from an endpoint with `cache=None`.

So `POST /pets` forgets `GET /pets?page=2`, but `PUT /pets/1` does not forget `GET /pets`, because
wirecall does not know how paths belong together. `clear_cache(api, "/pets")` after the change, a
short `ttl` or `cache=None` on the list help there.

A `GET` may be under way while the change is made and bring back the state before it. Therefore the
store knows the paths of the requests under way. A change marks those of its path, and so does
`clear_cache()` with a path; without one it marks all; the answer of a marked one is given to its
caller but not kept.

**Decided:** this limit is documented and not solved in the first version. The page in the docs has
to show it near its start, with this example and the three ways around it, and so does the docstring
of `Cache`.

Changes by others are seen only when an answer gets old. That is the meaning of `ttl`.

## With the rest

It stands between the middleware and the retries:

```
Middleware.call → cache → retries → redirects → rate limits and auth → transport
```

- **Rate limits, retries and tokens** are not used for a kept answer. A 304 needs them like any
  request.
- **Middleware** sees each call. `response.from_cache` is true for a kept body, after a 304 too.
  `Middleware.exchange()` hears only of real requests.
- **Errors** are never kept, nor is `None` from `none_on`. An answer that cannot be read as the result type is forgotten, because it may be the page of a proxy.
- **Concurrent equal calls** all ask. Joining them would have to decide whose deadline counts.
- **Logs** say `answered from the cache`, with the URL as `describe()` gives it. The `repr` of the
  store has only counts.
- **The mock** is below the cache, so a test counts only real requests.

## Implementation

`_cache.py`: `Cache`, the store, the rules of RFC 9111, `clear_cache()`, `cache_info()`. The store
is an `OrderedDict` with a lock that is held only for its own changes, never during a request.
Looking at the mark and storing the answer are one step under the lock, and so are marking and
forgetting. The longest unused answers go first. `Sender` gets one step, `_cached()`, and notes the
URL of each change where it sends. `Operations` gets `answer()`, which makes a response of the right
kind. `wait_until()` and `async_wait_until()` set a context variable around each call.

The path of an answer is compared by its origin and its segments, each decoded and encoded again.

## Why not another way

- **hishel or httpx-cache below wirecall.** This works today, with `HttpxTransport(client=...)`, and
  suits those who need answers on disk; the docs will say so. But there each kept answer uses up the
  rate limit, needs a token first, and signatures that change make each request different.
- **A middleware.** It cannot answer a call without sending it.
- **Keeping the converted objects.** Faster, but callers could change them for each other.

## Tests

- Every rule above, in sync and async clients, with the fake clock.
- Two accounts in one store: each kind of `Auth`, `MultiAuth`, header parameters, cookies.
- A change before, during and after a `GET`; a change that fails; two threads.
- 304 with new headers, `no-store`, another `ETag`, after a redirect, after a retry.
- `clear_cache()` with a path: any query, every account, not the paths below, an answer under way, a
  `base_url` with a path, a service, an absolute URL, encoded and plain characters, and the refused
  forms.
- `cache_info()`: each of the three counts, a call that fails, copies of the client, the order, a
  secret in the query, and that taking it changes nothing.
- `key` from the next level, for a `Cache` of an endpoint, a service and `with_options()`.
- Two requests for one key that end in the other order; a change by way of a redirect; no path left
  in the store after a failed call.
- The size limit, one answer that is too large, and that the count of bytes returns to zero.

## Left out

Reading a kept answer, or putting one in by hand. It would tie users to how the store works, and
tests have `MockTransport`.

## Left for later

Answers on disk or in Redis; old answers while the server fails (`stale-if-error`); joining equal
calls; statuses other than 200; naming on an endpoint other paths that a change makes old; patterns
such as `"/pets/*"` in `clear_cache()`.
