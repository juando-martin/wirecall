Parameters
==========

Each parameter goes to one place in the request. The first rule that fits wins:

1. A marker says where: ``Query``, ``Header``, ``Body``, ``Form`` or ``File``,
   or ``Xml`` for :doc:`a body in XML <xml>`.
2. A name that appears as ``{name}`` in the path goes into the path.
3. A simple type goes into the query string. Simple types are text, numbers,
   ``bool``, ``Decimal``, ``UUID``, enums, literals, dates and times, and lists
   of them.
4. Anything else is the JSON body.

The HTTP method plays no part, so a ``POST`` with only simple parameters sends a
query string.

.. setup
   from dataclasses import dataclass, field
   from typing import Annotated, List, Optional, Union
   from pathlib import Path
   from wirecall import *

.. code-block:: python

   class Pets(Client):
       @GET("/pets")
       def find(self, status: List[str], limit: int = 20, page: Optional[int] = None) -> bytes: ...

       @POST("/pets/{pet_id}")
       def rename(self, pet_id: int, name: Form[str]) -> None: ...

       @POST("/pets/{pet_id}/photo")
       def add_photo(self, pet_id: int, photo: File[Path], x_trace_id: Header[str] = "0") -> None: ...

       @POST("/pets/{pet_id}/move")
       def move(self, pet_id: int, store_id: Body[int], reason: Body[Optional[str]] = None) -> None: ...

   api = Pets("https://api.example.com")
   request = build_request(api.find, ["sold", "new"])
   assert request.url == "https://api.example.com/pets?status=sold&status=new&limit=20"
   assert build_request(api.move, 1, store_id=7).content == b'{"store_id":7}'

Use `wirecall.build_request` as above to see what a call would send.

Options
-------

The long form of a marker takes a name and options:

.. code-block:: python

   class Search(Client):
       @GET("/search")
       def find(
           self,
           ids: Annotated[List[int], QueryParam("id", style="csv")],
           key: Annotated[str, HeaderParam("X-Key", secret=True)],
       ) -> bytes: ...

       @GET("/files/{path}")
       def file(self, path: Annotated[str, PathParam(multi=True)]) -> bytes: ...

   api = Search("https://api.example.com")
   assert build_request(api.find, [1, 2], "k").url.endswith("/search?id=1%2C2")
   assert build_request(api.file, "docs/a b.txt").url.endswith("/files/docs/a%20b.txt")

A value marked ``secret=True`` is hidden in logs and error messages. A path value
that is empty or contains a ``..`` segment raises a `ValueError`, because it could
reach another endpoint.

Values in service paths
-----------------------

A placeholder in the path of a service is a parameter of each of its endpoints. To give
the value only once, annotate the placeholder in the service, and call the service with
the value:

.. code-block:: python

   class Orders(Service, path="/orders"):
       @GET()
       def list_all(self) -> bytes: ...

       @GET("/{order_id}")
       def get(self, order_id: int) -> bytes: ...

   class User(Service, path="/users/{user_id}"):
       user_id: int
       orders = service(Orders)

       @GET()
       def get(self) -> bytes: ...

   class Accounts(Client):
       users = service(User)

   api = Accounts("https://api.example.com")
   user = api.users(5)
   assert build_request(user.get).url.endswith("/users/5")
   assert build_request(user.orders.get, 12).url.endswith("/users/5/orders/12")
   assert user.user_id == 5

Each call gives a new service, and runs its ``__init__``, so two users never share state
such as a cache. Settings of ``api.users``, such as a timeout, also apply to it.

The value is checked at once, so ``api.users("")`` raises a `ValueError`. An endpoint
called without it, as in ``api.users.get()``, raises a `TypeError`; type checkers do not
notice this mistake. They do not check the values either, unless the service declares
their types:

.. code-block:: python

   from typing import Self

   class Customer(User):
       def __call__(self, user_id: int) -> Self:
           return super().__call__(user_id)

Query models
------------

A model in ``Query[...]`` sends each of its fields as a query parameter. It suits
searches with many options. A field may carry a `wirecall.QueryParam` of its own, with
the name that the API uses, a style for lists and ``secret=True``; ``None`` fields are
left out:

.. code-block:: python

   @dataclass
   class Filters:
       status: Optional[str] = None
       tags: Annotated[List[str], QueryParam(style="csv")] = field(default_factory=list)
       token: Annotated[Optional[str], QueryParam("apiToken", secret=True)] = None

   class Shop(Client):
       @GET("/pets")
       def pets(self, filters: Query[Filters]) -> bytes: ...

   url = build_request(Shop("https://api.example.com").pets, Filters(tags=["a", "b"])).url
   assert url.endswith("/pets?tags=a%2Cb")  # tags=a,b

Dataclasses, attrs classes, pydantic models and ``TypedDict`` all work. Two parameters
that would send one name are an error when the class is created.

Nested values
-------------

There is no standard way to put a nested object into a query string or a form, so the
marker has to name the ``style`` of the API:

.. code-block:: python

   @dataclass
   class Range:
       gte: Optional[int] = None
       lt: Optional[int] = None

   class Orders(Client):
       @GET("/orders")
       def find(
           self,
           total: Annotated[Optional[Range], QueryParam(style="deep")] = None,
           page: Annotated[Optional[Range], QueryParam(style="json")] = None,
       ) -> bytes: ...

   api = Orders("https://api.example.com")
   url = build_request(api.find, Range(5, 9)).url
   assert url.endswith("/orders?total%5Bgte%5D=5&total%5Blt%5D=9")  # total[gte]=5&total[lt]=9

`wirecall.QueryParam` lists all the styles. `wirecall.FormParam` has the same ones.

Fixed values
------------

``query`` and ``json`` are options of an endpoint for what every call sends: parameters of the query,
and keys of a JSON body. The caller cannot change them.

.. code-block:: python

   class Reports(Client):
       @GET("/reports", query={"format": "short"})
       def all(self, page: int) -> bytes: ...

       @POST("/reports", json={"draft": True})
       def create(self, title: Body[str], author: Body[str]) -> None: ...

   api = Reports("https://api.example.com")
   assert build_request(api.all, 2).url.endswith("/reports?page=2&format=short")
   body = build_request(api.create, "June", "Eva").content
   assert body == b'{"title":"June","author":"Eva","draft":true}'

None and absent values
----------------------

``None`` leaves out a query parameter, a header or a form field. In a model, a
field that is ``None`` is left out only if that is its default; otherwise it is
sent as ``null``. To tell "leave it alone" from "set it to null", as in a
``PATCH``, add `wirecall.Unset` to the type:

.. code-block:: python

   @dataclass
   class PetPatch:
       name: Union[str, Unset] = UNSET
       status: Union[str, None, Unset] = UNSET

   class Patches(Client):
       @PATCH("/pets/{pet_id}")
       def update(self, pet_id: int, patch: PetPatch) -> None: ...

   api = Patches("https://api.example.com")
   assert build_request(api.update, 1, PetPatch(status=None)).content == b'{"status":null}'

Models
------

Dataclasses need nothing else. `wirecall.Converter` also reads classes with
annotated attributes, ``TypedDict``, also a generic one, and pydantic models. Every public annotated
attribute is sent, including one such as ``password``. Register a hook for a type
that is a single value in JSON:

.. code-block:: python

   class Money:
       def __init__(self, text: str) -> None:
           self.text = text

   converter = Converter(field_name=camel_case)
   converter.register_structure_hook(Money, lambda data, tp: Money(data))
   converter.register_unstructure_hook(Money, lambda money: money.text)
   assert converter.unstructure([Money("10 EUR")]) == ["10 EUR"]

For clients built entirely on pydantic or cattrs, see
`wirecall.pydantic.PydanticConverter` and `wirecall.cattrs.CattrsConverter`.
