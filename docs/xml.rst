XML
===

Some APIs speak XML: WebDAV, storage services in the style of S3 and Azure, and many
older ones. The module ``wirecall.xml`` reads and writes it with the same kind of models as
JSON, and needs nothing but the standard library. ``Xml[...]`` marks a body or a result as
XML:

.. setup
   from dataclasses import dataclass
   from typing import *
   from wirecall import *
   mock.on("GET", "/", content='''<ListAllMyBucketsResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
     <Buckets><Bucket><Name>photos</Name><CreationDate>2026-01-02T03:04:05Z</CreationDate></Bucket></Buckets>
     </ListAllMyBucketsResult>''')
   mock.on("PUT", "/photos", status=409, content="<Error><Code>BucketAlreadyExists</Code></Error>")

.. code-block:: python

   from datetime import datetime
   from wirecall.xml import Xml, XmlElement, xml_model

   S3 = "http://s3.amazonaws.com/doc/2006-03-01/"

   @dataclass
   class Bucket:
       name: Annotated[str, XmlElement("Name")]
       created: Annotated[datetime, XmlElement("CreationDate")]

   @xml_model("ListAllMyBucketsResult", ns=S3)
   @dataclass
   class Buckets:
       buckets: Annotated[List[Bucket], XmlElement("Bucket", inside="Buckets")]

   @xml_model("CreateBucketConfiguration", ns=S3)
   @dataclass
   class Configuration:
       region: Annotated[str, XmlElement("LocationConstraint")]

   @xml_model("Error")
   @dataclass
   class StorageError:
       code: Annotated[str, XmlElement("Code")]

   class Storage(Client):
       base_url = "https://storage.example.com"
       error_models = {"default": Xml[StorageError]}

       @GET("/")
       def buckets(self) -> Xml[Buckets]: ...

       @PUT("/{bucket}")
       def create(self, bucket: str, configuration: Xml[Configuration]) -> None: ...

   api = Storage()
   assert api.buckets().buckets[0].name == "photos"
   try:
       api.create("photos", Configuration("eu-south-2"))
   except Conflict as error:
       assert error.body.code == "BucketAlreadyExists"

`~wirecall.xml.xml_model` gives the name of the element and its namespace, which the fields share. A class
without it is named like the class, and its elements have the namespace of the element around
them. For another media type than ``application/xml``, write
``Annotated[Configuration, XmlBody(content_type="text/xml")]``.

Fields
------

A field is a child element with the name that the converter gives to it. Markers say
something else:

.. list-table::
   :header-rows: 1

   * - Marker
     - The field is
   * - `~wirecall.xml.XmlElement`
     - A child element with another name or namespace. ``inside`` names an element around it,
       or around the items of a list; several fields can share one.
   * - `~wirecall.xml.XmlAttribute`
     - An attribute.
   * - `~wirecall.xml.XmlText`
     - The text of the element.
   * - `~wirecall.xml.XmlFlag`
     - A ``bool``: whether an empty element is there, such as ``<collection/>``. For
       ``<new>false</new>``, use a plain ``bool``.
   * - `~wirecall.xml.XmlRest`
     - A list of ``xml.etree.ElementTree.Element``: every child that no other field takes.

.. code-block:: python

   from wirecall.xml import XmlAttribute, XmlFlag, XmlText, dump_xml, load_xml

   @dataclass
   class Price:
       amount: Annotated[float, XmlText()]
       currency: Annotated[str, XmlAttribute()]

   @xml_model("item")
   @dataclass
   class Item:
       price: Price
       tag: List[str]
       new: Annotated[bool, XmlFlag()] = False

   data = '<item><tag>a</tag><tag>b</tag><price currency="EUR">9.5</price><new/></item>'
   item = load_xml(data, Item)
   assert item == Item(Price(9.5, "EUR"), ["a", "b"], True)
   assert load_xml(dump_xml(item), Item) == item

`~wirecall.xml.dump_xml` and `~wirecall.xml.load_xml` work without a call, for tests and for XML that arrives in another way.

- **A list** without ``inside`` takes every element with its name. A list of a union, such as
  ``List[Union[Set, Remove]]``, keeps the order of elements with different names; each class
  needs an `~wirecall.xml.xml_model`.
- **Absent and empty differ.** Without the element, the field has its default, or else ``None``
  if it is optional and ``[]`` if it is a list. An empty element is ``""`` for a ``str`` and ``None``
  for any other optional value.
- **None is not sent**, and neither is `UNSET`. Only where the default is another value, ``None``
  is sent as ``xsi:nil="true"``. An empty list with ``inside`` sends the element
  around it; use ``Optional[List[...]] = None`` to be able to leave it out.
- **Elements that no field takes** are ignored, or an error with ``Converter(unknown="error")``.
- **Values** are the simple types of JSON, and any class with hooks in the default `Converter`; the
  hook gets the text. Dates can also have the format of HTTP headers. Pydantic models, dictionaries
  and `TypedDict` cannot be XML.

Namespaces are compared by their URI, so the prefixes of the server do not matter. ``ns="*"``
accepts any, for servers that do not agree on one; such a class can only be read.

Safety
------

A document with a document type (``<!DOCTYPE``) is a `DecodeError`: attacks with entities need it,
and APIs do not. The whole body is read into memory, up to ``max_response_size``.

``examples/webdav.py`` in the repository is a longer example: a client for WebDAV.
