Generating clients from OpenAPI
===============================

If an API has an OpenAPI definition, wirecall can write its client:

.. code-block:: shell

   pip install "wirecall[openapi]"
   wirecall generate petstore.yaml --output src/pets_api

The definition has to be a file with OpenAPI 3.0, 3.1 or 3.2. JSON needs no extra. The
result is a package with ordinary wirecall code:

===================  ==============================================================
File                 Contents
===================  ==============================================================
``models.py``        Dataclasses, and names for enums and unions
``client.py``        The services and the client
``async_client.py``  The same for :doc:`async`
``webhooks.py``      The :doc:`webhooks <webhooks>` that the API sends, if it has any
``examples.py``      The example responses of the definition, for tests, if it has any
===================  ==============================================================

.. setup
   import json, pathlib, sys, tempfile
   from wirecall import *
   from wirecall.openapi import generate
   folder = pathlib.Path(tempfile.mkdtemp())
   pet = {"$ref": "#/components/schemas/Pet"}
   rex = {"id": 7, "name": "Rex", "status": "available"}
   answer = {"description": "", "content": {"application/json": {"schema": pet, "example": rex}}}
   number = {"name": "petId", "in": "path", "required": True, "schema": {"type": "integer"}}
   (folder / "petstore.json").write_text(json.dumps({
       "openapi": "3.1.0", "info": {"title": "Petstore", "version": "1"},
       "servers": [{"url": "https://petstore.example.com"}],
       "paths": {
           "/pets": {"post": {"operationId": "addPet", "tags": ["pets"], "requestBody": {"required": True, "content": {"application/json": {"schema": pet}}}, "responses": {"200": answer}}},
           "/pets/{petId}": {"get": {"operationId": "getPet", "tags": ["pets"], "parameters": [number], "responses": {"200": answer}}}},
       "components": {"schemas": {"Pet": {"type": "object", "required": ["name"], "properties": {
           "id": {"type": "integer", "readOnly": True}, "name": {"type": "string"},
           "status": {"enum": ["available", "sold"]}, "note": {"type": ["string", "null"]}}}}}}))
   generate(folder / "petstore.json", folder / "pets_api")
   sys.path.insert(0, str(folder))
   import pets_api.client
   sys.path.remove(str(folder))
   mock.on("GET", "/pets/1", json={"id": 1, "name": "Rex", "status": "lost"})

The sync client
---------------

.. code-block:: python

   from pets_api.client import Petstore
   from pets_api.models import Pet

   with Petstore() as api:
       pet = api.pets.get(1)
       assert pet == Pet(id=1, name="Rex", status="lost")

The async client
----------------

The same command writes it. Its classes start with ``Async``, the methods have the same
names and parameters, and both clients share the models:

.. setup
   import asyncio
   from wirecall.testing import AsyncMockTransport
   sys.path.insert(0, str(folder))
   import pets_api.async_client
   sys.path.remove(str(folder))
   mock = AsyncMockTransport()
   mock.on("GET", "/pets/1", json={"id": 1, "name": "Rex"})
   mock.on("GET", "/pets/2", json={"id": 2, "name": "Max"})
   class Offline(pets_api.async_client.AsyncPetstore):
       def __init__(self):
           super().__init__(transport=mock)
   pets_api.async_client.AsyncPetstore = Offline

.. code-block:: python

   from pets_api.async_client import AsyncPetstore

   async def main():
       async with AsyncPetstore() as api:
           return await asyncio.gather(api.pets.get(1), api.pets.get(2))

   first, second = asyncio.run(main())
   assert first.name == "Rex" and second.name == "Max"

Streams are opened with ``async with``; see :doc:`async`. If you need only one of the
clients, write ``forms = ["sync"]`` or ``forms = ["async"]`` in the settings below.

Example responses
-----------------

``examples.py`` has the example responses of the definition, by endpoint and status. A mock
transport answers with them, so a test needs no routes, and ``check_examples()`` finds
those that do not fit the types of the client:

.. code-block:: python

   from pets_api.client import Petstore
   from pets_api.examples import EXAMPLES
   from wirecall.testing import MockTransport, check_examples

   api = Petstore(transport=MockTransport(examples=EXAMPLES))
   assert api.pets.get(7).name == "Rex"
   assert check_examples(Petstore, EXAMPLES) == []

The client does not import the file, so a program that does not test never loads it.
Each status gets the example of the media type that the endpoint reads. Examples over
64 KiB, those in other files, and those of two endpoints with one method and path are
left out, with a note. The examples are copied as they are: check that they hold
nothing that should not be in your repository. See :doc:`testing` for more.

Updating
--------

Do not edit these files. Put your own methods into a subclass, and run the command again
when the definition changes. The same definition always gives the same files, and the
command never overwrites a file that it did not write.

What to expect
--------------

- Each operation is a method of a service. The service is its first tag, and the method
  comes from its ``operationId`` without the name of the service: ``getPet`` becomes
  ``pets.get``.
- Path parameters and a body with a model can be given by position. Everything else needs
  its name, so that new parameters do not break your calls.
- ``None`` leaves an optional parameter out, and the server then uses its default, which
  the docstring mentions.
- Enums that are received accept new values, such as ``"lost"`` above, because servers
  add some. A missing required field is an error.
- In models that are sent, a field that may be left out or be ``null`` has the default
  `UNSET <wirecall.Unset>`: ``None`` sends ``null``.

.. code-block:: python

   assert build_request(api.pets.add, Pet(name="Rex")).content == b'{"name":"Rex"}'
   request = build_request(api.pets.add, Pet(name="Rex", note=None))
   assert request.content == b'{"name":"Rex","note":null}'

- If required fields are marked ``readOnly`` or ``writeOnly``, a model that is sent and
  received becomes two: ``Pet`` and ``PetInput``.
- ``error.body`` has the model that the definition gives for an error; see :doc:`sending`.
- The docstring of the client shows how to pass the credentials.

The command lists everything that it could not express, such as parameters in cookies, XML, and an optional body that cannot be left out because it has required fields. Add ``--verbose`` to see every place.

Lists in pages
--------------

A definition cannot say how the pages of a list are linked. Say it in the settings, and the endpoints
return `wirecall.Paginated`; see :doc:`pagination`:

.. code-block:: toml

   [[pagination]]
   operations = ["*"]           # operationIds or "GET /pets", with * for any text
   skip = ["listOldPets"]       # except these
   cursor = "after"             # the parameter that gets the cursor
   next = "meta.next"           # where the next cursor is in the answer
   more = "meta.has_more"       # where a boolean says whether there are more
   items = "data"               # where the list is

In place of ``cursor`` and ``next``, an entry can have:

- ``link = true`` for the header ``Link``, or ``link = "links.next"`` for a URL in the answer;
- ``offset = "offset"``, with ``total`` and ``step`` if the answer has them;
- ``page = "page"``, with ``pages`` if the answer has the number of pages.

Without ``items``, the answer itself is the list, and ``items = "*"`` means its only list. Names with
dots are written as a list: ``["meta.data"]``.

Each endpoint takes the first entry that fits it. The command checks every place, so an entry for
``"*"`` leaves other endpoints alone, and one that fits nothing is an error. The command also lists the
endpoints that look like lists in pages, each with an entry that would fit; ``--verbose`` shows all.

The extensions ``x-fern-pagination`` and ``x-speakeasy-pagination`` of a definition work without
settings.

Server-sent events
------------------

Events become a stream of `wirecall.Event`; see :doc:`results`. Many operations answer with JSON or with
events, depending on a key ``stream`` of the request. They get two methods, such as ``create`` and
``create_stream``, which set this key by themselves.

Some definitions describe the data of the events, and others the whole events. The command notes when it
takes a schema for a whole event. If it is wrong, set ``events`` as below.

Settings
--------

A TOML file adjusts the result. Pass it with ``--config``. Every entry is optional:

.. code-block:: toml

   client = "PetStore"          # the name of the client class
   forms = ["sync"]             # "sync", "async" or both, which is the default
   lenient = true               # any field of a received model may be missing
   descriptions = false         # only one line of documentation for each method
   examples = false             # no examples.py

   trusted_servers = ["https://upload.example.com"]  # these may get the credentials

   [services]
   pet = "pets"                 # rename a service, by tag

   [models]
   "pet-simple" = "Pet"         # rename a model

   [optional_fields]
   Pet = ["photoUrls"]          # these may be missing, although the definition denies it

   [formats]
   date-time = "str"            # the Python type for a format of strings

   [operations.getPet]          # by operationId, or "GET /pets/{petId}"
   name = "pets.find"
   none_on = 404                # return None instead of raising NotFound
   media = "application/json"   # which body to use, if there are several
   result_media = "text/event-stream"  # which result to use, if there are several
   events = "data"              # what the schema of events describes: "data" or "envelope"
   pagination = false           # not in pages, whatever the other settings say
   multi_segment = ["path"]     # path parameters that may contain slashes

   [only]                       # leave everything else out
   tags = ["pets"]

   [skip]
   operations = ["*Legacy"]

An entry that matches nothing in the definition is an error, so you notice when an
operation is renamed.

For a very large API, such as that of Stripe, use ``[only]``. It makes the import faster,
and pyright gives up on a module with thousands of models.

In a CI job, ``--check`` writes nothing and fails if the files are out of date:

.. code-block:: shell

   wirecall generate petstore.yaml --output src/pets_api --check

Definitions from other people
-----------------------------

The definition decides which server your credentials go to. The command always shows the
address that the client uses, so check it. Some definitions name another server for single
endpoints, such as uploads. The command lists them, and those endpoints send neither the
credentials nor the headers of the client until you add the server to ``trusted_servers``.
An endpoint that would leave ``https`` is left out.

A definition is only data. Its texts cannot become code, the command does not run what it
writes, and it opens no connection. References to other files need ``--external-refs``,
and then only reach files in the folder of the definition or below it. Bundle a definition
that refers to URLs into one file first.

Licence of the generated code
-----------------------------

The author of wirecall claims no rights over the code that ``wirecall generate`` writes. You may
use it under any terms, without attribution. It still imports wirecall, which keeps its own
licence, and names and descriptions that come from an API definition may belong to its authors.

From Python
-----------

`wirecall.openapi.generate` does the same as the command, and returns the files and the
notes:

.. code-block:: python

   result = generate(folder / "petstore.json")
   assert result.endpoints == 2 and not result.notes

From a client to a definition
-----------------------------

`wirecall.openapi.export` goes the other way: it writes the OpenAPI 3.1 definition of a client that
you wrote by hand, for an API that has none, or a wrong one. Other tools can then show it as
documentation, make a mock server or a client in another language, or compare it with what the
server publishes.

.. code-block:: console

   $ wirecall export shop.client:Shop -o openapi.json --title "The shop" --api-version 2
   $ wirecall export shop.client:Shop -o openapi.json --title "The shop" --api-version 2 --check

``--check`` writes nothing, and fails if the file is out of date. In Python, the definition is
plain data:

.. code-block:: python

   from dataclasses import dataclass
   from typing import Optional
   from wirecall.openapi import export

   @dataclass
   class Item:
       name: str

   class Shop(Client):
       base_url = "https://shop.example.com"

       @GET("/items/{item_id}", none_on=404)
       def item(self, item_id: int) -> Optional[Item]:
           """Return an item."""
           ...

   notes = []
   definition = export(Shop, version="2", notes=notes,
                       security={"bearer": {"type": "http", "scheme": "bearer"}})
   operation = definition["paths"]["/items/{item_id}"]["get"]
   assert operation["summary"] == "Return an item."
   assert list(operation["responses"]) == ["2XX", "404"]

The definition says only what the client knows, and the command lists what it leaves out:

- **The success status** is ``2XX``, unless the endpoint has ``examples`` for certain ones.
- **Error answers** come from ``error_models``, ``none_on`` and ``examples``.
- **Schemas** follow the default `Converter`. A class with a hook needs one in ``schemas=``, and with
  another converter the schemas stay open. A class has two schemas, such as ``Price`` and
  ``PriceInput``, only if it is written differently from how it is read.
- **Not described:** the bodies of XML, streams and pages, the answers behind generators, and methods
  that OpenAPI does not have, such as ``PROPFIND``.
- **Two endpoints with one method and path** are described as one if they send the same and answer with
  different media types. They may differ in one fixed value, such as ``stream``. Otherwise the second one is
  left out, with a note.
- **Fixed headers** are left out, because they can hold keys; the notes give their names. The same goes for fixed
  values with names such as ``api_key`` or ``token``. Other fixed values, docstrings and examples are included, so look at them before you publish the file.
