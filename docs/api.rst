Public API
==========

Everything here is imported from ``wirecall``, except where another module is
shown. The library has not reached 1.0, so names may still change; the changelog
lists each change. Modules that start with an underscore are internal.

Clients and services
--------------------

.. autoclass:: wirecall.Client
   :members:

.. autoclass:: wirecall.Service
   :members:

.. autoclass:: wirecall.AsyncClient
   :members:

.. autoclass:: wirecall.AsyncService
   :members:

.. autoclass:: wirecall.service
   :members:

.. autofunction:: wirecall.build_request

Endpoints
---------

.. autofunction:: wirecall.GET

.. autofunction:: wirecall.POST

.. autofunction:: wirecall.PUT

.. autofunction:: wirecall.PATCH

.. autofunction:: wirecall.DELETE

.. autofunction:: wirecall.HEAD

.. autofunction:: wirecall.OPTIONS

.. autofunction:: wirecall.HTTP

.. autofunction:: wirecall.verb

.. autoclass:: wirecall.Verb
   :members:

.. autoclass:: wirecall.EndpointOptions
   :members:

.. autoclass:: wirecall.EndpointDecorator
   :members:
   :special-members: __call__

.. autoclass:: wirecall.Endpoint
   :members:

.. autofunction:: wirecall.endpoint_of

.. autoclass:: wirecall.MockResponse

.. autodata:: wirecall.ErrorModels
   :no-value:

Parameters
----------

.. autodata:: wirecall.Query
   :no-value:

.. autodata:: wirecall.Header
   :no-value:

.. autodata:: wirecall.Body
   :no-value:

.. autodata:: wirecall.Json
   :no-value:

.. autodata:: wirecall.Form
   :no-value:

.. autodata:: wirecall.File
   :no-value:

.. autoclass:: wirecall.QueryParam
   :members:

.. autodata:: wirecall.QueryStyle
   :no-value:

.. autoclass:: wirecall.HeaderParam
   :members:

.. autoclass:: wirecall.PathParam
   :members:

.. autoclass:: wirecall.JsonBody
   :members:

.. autoclass:: wirecall.BodyParam
   :members:

.. autoclass:: wirecall.FormParam
   :members:

.. autoclass:: wirecall.FileParam
   :members:

.. autoclass:: wirecall.FilePart
   :members:

.. autodata:: wirecall.Upload
   :no-value:

.. autodata:: wirecall.INJECTED
   :no-value:

Messages
--------

.. autoclass:: wirecall.Request
   :members:

.. autoclass:: wirecall.BaseResponse
   :members:

.. autoclass:: wirecall.Response
   :members:
   :inherited-members:
   :show-inheritance:

.. autoclass:: wirecall.AsyncResponse
   :members:
   :inherited-members:
   :show-inheritance:

.. autoclass:: wirecall.Headers
   :members:

.. autodata:: wirecall.Timeout
   :no-value:

Results
-------

.. autoclass:: wirecall.WithResponse
   :members:

.. autoclass:: wirecall.JsonObject
   :members:

.. autoclass:: wirecall.Stream
   :members:

.. autoclass:: wirecall.Event

.. autoclass:: wirecall.Lines
   :members:

.. autoclass:: wirecall.AsyncStream
   :members:

.. autoclass:: wirecall.AsyncLines
   :members:

.. autodata:: wirecall.ByteStream
   :no-value:

.. autodata:: wirecall.TextStream
   :no-value:

Pagination
----------

.. autoclass:: wirecall.Paginated
   :members:

.. autoclass:: wirecall.AsyncPaginated
   :members:

.. autoclass:: wirecall.Page
   :members:

.. autoclass:: wirecall.CursorPages

.. autoclass:: wirecall.LinkPages

.. autoclass:: wirecall.OffsetPages

.. autoclass:: wirecall.NumberPages

Conversion
----------

.. autoclass:: wirecall.Converter
   :members:
   :show-inheritance:

.. autoclass:: wirecall.BaseConverter
   :members:
   :show-inheritance:

.. autoclass:: wirecall.ConverterProtocol
   :members:

.. autoclass:: wirecall.StructureError
   :members:

.. autofunction:: wirecall.camel_case

.. autoclass:: wirecall.JsonName
   :members:

.. autoclass:: wirecall.Discriminator
   :members:

.. autoclass:: wirecall.Unset
   :members:

.. autodata:: wirecall.UNSET
   :no-value:

.. autoclass:: wirecall.pydantic.PydanticConverter
   :members:
   :show-inheritance:

.. autoclass:: wirecall.cattrs.CattrsConverter
   :members:
   :show-inheritance:

Authentication
--------------

.. autoclass:: wirecall.Auth
   :members:

.. autoclass:: wirecall.AsyncAuth
   :members:

.. autoclass:: wirecall.BearerAuth
   :members:

.. autoclass:: wirecall.ApiKeyAuth
   :members:

.. autoclass:: wirecall.BasicAuth
   :members:

.. autoclass:: wirecall.MultiAuth
   :members:

.. autoclass:: wirecall.RefreshingAuth
   :members:

OAuth2
------

`wirecall.RefreshingAuth` keeps and renews the token that these functions get.

.. autoclass:: wirecall.ClientCredentials
   :members:

.. autoclass:: wirecall.RefreshToken
   :members:

.. autoclass:: wirecall.Token
   :members:

Middleware
----------

.. autoclass:: wirecall.Middleware
   :members:

.. autoclass:: wirecall.Exchange

Retries
-------

.. autoclass:: wirecall.Retry
   :members:

Caching
-------

.. autoclass:: wirecall.Cache

.. autofunction:: wirecall.clear_cache

.. autofunction:: wirecall.cache_info

.. autoclass:: wirecall.CacheInfo

.. autoclass:: wirecall.CacheEntry

Webhooks
--------

.. autofunction:: wirecall.read_webhook

.. autoclass:: wirecall.WebhookSignature
   :members:

.. autoclass:: wirecall.StandardWebhooks
   :members:

.. autoclass:: wirecall.HmacSignature
   :members:

.. autoclass:: wirecall.StripeSignature
   :members:

.. autoclass:: wirecall.SlackSignature
   :members:

.. autoclass:: wirecall.Webhook
   :members:

.. autoclass:: wirecall.WebhookSet
   :members:

Waiting
-------

.. autofunction:: wirecall.wait_until

.. autofunction:: wirecall.async_wait_until

Rate limits
-----------

.. autoclass:: wirecall.RateLimit
   :members:

.. autodata:: wirecall.RateLimits
   :no-value:

Transport
---------

.. autoclass:: wirecall.Transport
   :members:

.. autoclass:: wirecall.AsyncTransport
   :members:

.. autoclass:: wirecall.HttpxTransport
   :members:

.. autoclass:: wirecall.AsyncHttpxTransport
   :members:

Errors
------

.. autoclass:: wirecall.WirecallError
   :members:

.. autoclass:: wirecall.TransportError
   :members:

.. autoclass:: wirecall.ConnectError
   :members:

.. autoclass:: wirecall.RequestTimeout
   :members:

.. autoclass:: wirecall.ConnectTimeout
   :members:

.. autoclass:: wirecall.PoolTimeout
   :members:

.. autoclass:: wirecall.DeadlineExceeded
   :members:

.. autoclass:: wirecall.RateLimitExceeded
   :members:

.. autoclass:: wirecall.TokenError
   :members:

.. autoclass:: wirecall.WaitTimeout
   :members:

.. autoclass:: wirecall.PartialError
   :members:

.. autoclass:: wirecall.SignatureError
   :members:

.. autoclass:: wirecall.HTTPError
   :members:

.. autoclass:: wirecall.Problem
   :members:

.. autoclass:: wirecall.ClientError
   :members:

.. autoclass:: wirecall.BadRequest
   :members:

.. autoclass:: wirecall.Unauthorized
   :members:

.. autoclass:: wirecall.Forbidden
   :members:

.. autoclass:: wirecall.NotFound
   :members:

.. autoclass:: wirecall.Conflict
   :members:

.. autoclass:: wirecall.UnprocessableEntity
   :members:

.. autoclass:: wirecall.TooManyRequests
   :members:

.. autoclass:: wirecall.ServerError
   :members:

.. autoclass:: wirecall.DecodeError
   :members:

.. autoclass:: wirecall.PageError
   :members:

.. autoclass:: wirecall.RedirectError
   :members:

.. autoclass:: wirecall.ResponseTooLarge
   :members:

.. autoclass:: wirecall.BodyNotReplayable
   :members:

XML
---

.. autodata:: wirecall.xml.Xml
   :no-value:

.. autoclass:: wirecall.xml.XmlBody

.. autoclass:: wirecall.xml.XmlElement

.. autoclass:: wirecall.xml.XmlAttribute

.. autoclass:: wirecall.xml.XmlText

.. autoclass:: wirecall.xml.XmlFlag

.. autoclass:: wirecall.xml.XmlRest

.. autofunction:: wirecall.xml.xml_model

.. autofunction:: wirecall.xml.dump_xml

.. autofunction:: wirecall.xml.load_xml

Generating clients
------------------

.. autofunction:: wirecall.openapi.generate

.. autoclass:: wirecall.openapi.Generated
   :members:

.. autoexception:: wirecall.openapi.GenerateError

Describing clients
------------------

.. autofunction:: wirecall.openapi.export
