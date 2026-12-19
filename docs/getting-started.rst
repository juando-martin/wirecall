Getting started
===============

Install the library from PyPI. It needs Python 3.11 or later:

.. code-block:: shell

   pip install wirecall

.. setup
   mock.on("GET", "/v2/pet/1", json={"id": 1, "name": "Rex", "photoUrls": []})
   mock.on("GET", "/v2/pet/2", status=404)
   mock.on("GET", "/v2/pet/findByStatus", json=[])
   mock.on("POST", "/v2/pet", json={"id": 2, "name": "Max", "photoUrls": ["u"]})

A first client
--------------

Write a class for each kind of data, a service for each group of endpoints, and
a client that holds the services:

.. code-block:: python

   from dataclasses import dataclass
   from typing import List, Optional

   from wirecall import GET, POST, Client, Converter, Service, camel_case, service


   @dataclass
   class Pet:
       id: int
       name: str
       photo_urls: List[str]
       status: Optional[str] = None


   class Pets(Service, path="/pet"):
       @GET("/{pet_id}")
       def get(self, pet_id: int) -> Pet:
           """Return a pet."""
           ...

       @GET("/findByStatus")
       def find_by_status(self, status: List[str]) -> List[Pet]:
           """Return the pets that have one of the statuses."""
           ...

       @POST()
       def add(self, pet: Pet) -> Pet:
           """Add a pet and return it."""
           ...


   class PetStore(Client):
       converter = Converter(field_name=camel_case)  # photo_urls <-> photoUrls
       pets = service(Pets)

Then use it:

.. code-block:: python

   with PetStore("https://petstore.example.com/v2", timeout=10) as api:
       rex = api.pets.get(1)
       api.pets.add(Pet(id=2, name="Max", photo_urls=["u"]))
       assert rex.name == "Rex"

The body of an endpoint is ``...``, with a docstring before it if you like. Any other
body is an error when the class is created, except for :doc:`generators <generators>`.

To write the endpoints with ``async def``, see :doc:`async`.

Mistakes show up early
----------------------

Declarations are checked when the classes are created, so importing the module is
enough to find a placeholder without a parameter, or a type that cannot be
converted:

.. code-block:: python

   try:
       class Broken(Service, path="/pet"):
           @GET("/{pet_id}")
           def get(self) -> Pet: ...
   except TypeError as error:
       assert "{pet_id}" in str(error)

Errors
------

An error status raises an exception. Every exception of the library derives from
`wirecall.WirecallError`.

.. code-block:: python

   from wirecall import NotFound

   api = PetStore("https://petstore.example.com/v2")
   try:
       api.pets.get(2)
   except NotFound as error:
       assert error.status_code == 404

Type checkers
-------------

Callers get the exact types of your signatures. mypy reports the empty bodies of
methods that return something, so turn that off for the modules with clients:

.. code-block:: ini

   [mypy-myapi.client]
   disable_error_code = empty-body

Pyright accepts empty bodies, but only if they contain the ``...``. After a docstring
alone it reports that the method does not return its result.

Declare ``client: "PetStore"`` in a service to give ``self.client`` its type.
