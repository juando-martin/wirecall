# XML bodies

Dec 22, 2026 · implemented, for 0.7.0; reviewed

Typed XML for requests, results and errors, with the standard library only. WebDAV is the main
case, and storage APIs in the style of S3 and Azure the check that nothing is special to it. SOAP
is not a goal. In four large OpenAPI definitions XML is almost absent, so this is an add-on in a
module of its own, `wirecall.xml`, that the core loads only for endpoints that use it.

## The API

```python
from wirecall.xml import Xml, XmlAttribute, XmlElement, XmlFlag, XmlRest, XmlText, xml_model

S3 = "http://s3.amazonaws.com/doc/2006-03-01/"

@dataclass
class Bucket:
    name: Annotated[str, XmlElement("Name")]
    created: Annotated[datetime, XmlElement("CreationDate")]

@xml_model("ListAllMyBucketsResult", ns=S3)
@dataclass
class Buckets:
    buckets: Annotated[List[Bucket], XmlElement("Bucket", inside="Buckets")]

@xml_model("Error")
@dataclass
class S3Error:
    code: Annotated[str, XmlElement("Code")]

class Storage(Client):
    error_models = {"default": Xml[S3Error]}

    @GET("/")
    def buckets(self) -> Xml[Buckets]: ...

    @PUT("/{bucket}")
    def configure(self, bucket: str, config: Xml[Configuration]) -> None: ...
```

- `Xml[T]` is `Annotated[T, XmlBody()]`, as `Json[T]` is for JSON. It works as a parameter, a
  result, the argument of `WithResponse`, an error model and in `response.parse()`.
  `XmlBody(content_type="text/xml")` sends another media type; the default is `application/xml`.
- `xml_model(name, ns=None)` decorates a class with the name and namespace of its element. Without
  it, the name is that of the class and there is no namespace.
- Markers on fields, in `Annotated`:

| Marker | The field is |
| --- | --- |
| none | A child element with the wire name of the field; `JsonName` does not count |
| `XmlElement(name, ns=None, inside=None)` | A child element with this name; `inside` names an element around it, or around the items of a list, with the namespace of the class |
| `XmlAttribute(name, ns="")` | An attribute |
| `XmlText()` | The text of the element |
| `XmlFlag(name, ns=None)` | A `bool`: whether an empty element is there, as `<allprop/>` |
| `XmlRest()` | A `List[Element]` of `xml.etree`: every child element that no other field took |

- `dump_xml(value)` and `load_xml(data, tp)` do the same outside a call, for tests and webhooks.
- A field, a list item or a whole result can be an `xml.etree.ElementTree.Element`, untyped.

## Rules

### Names and namespaces

- Names are compared with their namespace URI, never with a prefix.
- A child element has the namespace of its marker, or else that of the class that declares the
  field, or else that of the element around it. `ns=""` means none. Attributes have none unless
  their marker gives one.
- `ns="*"` accepts any namespace when reading, for servers that imitate another and leave it out.
  Such a model cannot be sent, which is an error when the client class is created.
- The root element must have the name of the model. Another one, such as `<html>`, is a
  `DecodeError` that names both. The name of a child element comes from the field, not from its
  class.
- Two fields that could take the same element or attribute are an error when the client class is
  created, also when only one of them has `ns="*"`.
- A field, or the items of a list, can be a union of models that `xml_model` names. Then the names
  come from the classes, and a list keeps the order: `List[Union[Set, Remove]]` holds the
  instructions of a `PROPPATCH`.
- An untyped `Element` keeps its own name. As the whole body and in `XmlRest`, any will do; in another
  field it must be the name of the field, or it could not be read again.

### Values

- Text is read as `str`, `int`, `float`, `bool`, `Decimal`, `UUID`, `date`, `time`, `datetime`,
  enums, literals, or `bytes` in base64. `bool` takes `true`, `false`, `1` and `0`. `datetime` takes
  ISO 8601 and the date of HTTP headers, which WebDAV mixes in one answer.
- White space around everything but `str` is ignored; that of a `str` is kept.
- An element that holds a simple value cannot have others inside.
- A class with hooks in the converter counts as text: the hook gets the text.
- Models are dataclasses and classes with annotated attributes, also generic ones. Pydantic
  models, `TypedDict`, mappings, `Any`, other unions than those above, and lists of lists are errors
  when the client class is created.
- Absent and empty are different. An element that is absent gives the default of the field; without
  one, `[]` for a list, `None` for an optional field and an error for the rest. An empty element
  is `""` for a `str`, `None` for another optional value or `xsi:nil="true"`, and an error for the
  rest. A model is read from an empty element, so all its fields are absent.
- A list takes every element with its name, in order. A second element for a field that is not a
  list is an error, because one would be lost.
- `None` and `UNSET` are not sent. A single element with another default than `None` is sent as
  `xsi:nil="true"`, because leaving it out would be read as that default. An empty list with `inside` sends the empty outer element.
- Several fields can share one `inside`, such as `<Blob>` and `<BlobPrefix>` in the `<Blobs>` of
  Azure. The outer element is sent once, where the first of them stands.
- Elements and attributes that no field takes are ignored, or an error with
  `Converter(unknown="error")`.

### Sending

- Fields are sent in the order of the class, which many schemas need. The document is UTF-8, with a
  declaration.
- The namespace of the root is the default one, and others get prefixes on the root, because some
  servers trip over prefixes that they do not expect. An element without a namespace resets it with
  `xmlns=""`.
- Characters that XML cannot hold, such as `\x00`, are a `ValueError`, not a broken document.
  `\r` is escaped, so it survives.
- A subclass is sent with its own fields, and as the whole body with its own name.

### Reading

- **A document type is refused.** Entities are how XML attacks work, and no API needs them. The
  parser of Python loads nothing from outside, and with this nothing can grow inside either.
- A byte order mark decides the charset, then the header, then the declaration (RFC 7303).
- The whole body is read into memory, up to `max_response_size`. Streams of XML are left out.
- `Accept` is `application/xml, text/xml;q=0.9, */*;q=0.1`.

### With the rest

- `Xml` parameters count as a body: only one, not embedded, not with a form, and not with the
  option `json`.
- The body is built once, so a request can be sent again.
- `assert_same_api()` compares the markers. `check_examples()` skips XML examples.
- The generator still notes XML and writes no models for it.

## Implementation

- `_xml.py` has the markers, the mapping and the writer; `xml.py` exports the public names. The core
  imports neither.
- `XmlBody` derives from `BodyParam` and says with `_wirecall_whole` that no key of JSON can join it,
  so the checks of the core apply without knowing XML. It brings its own reader, which
  `build_reader()` and the check of `error_models` ask for.
- `mapper_of()` keeps one `Mapper` per converter. It works out each class once per surrounding
  namespace, because an unnamed class takes that of the element around it.
- `make_instance()` in `_converter.py` builds the object for JSON and for XML.
- The writer is our own, because the one of `xml.etree` puts a prefix on every element.

## Proof

`examples/webdav.py` is a small client for WebDAV (`PROPFIND`, `PROPPATCH`, `LOCK`, `MOVE`), tested with
documents of RFC 4918. The tests of `_xml.py` have those of S3 and Azure. No real WebDAV server
took part.

## Left out

Streams of XML; pydantic models; hooks of other converters than the default one; mixed content;
prefixes inside values, as in `xsi:type`; schemas; canonical XML and signatures;
`application/problem+xml`; other formats, which markers and readers from outside can add.
