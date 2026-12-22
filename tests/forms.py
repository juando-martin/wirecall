# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Runs tests of synchronous clients on asynchronous ones too.

The asynchronous classes are derived from the synchronous ones by the fixed rules
of the design, so one list of cases covers both forms.
"""

import asyncio
import inspect
import types
import typing

from wirecall import (
    HTTP,
    AsyncClient,
    AsyncResponse,
    AsyncService,
    Client,
    Response,
    service,
)
from wirecall._base import BaseService, _services_of
from wirecall._endpoint import Declaration
from wirecall._readers import HeadersReader, NoneReader, build_reader
from wirecall.testing import AsyncMockTransport, MockTransport

_classes = {}


async def _stub(self): ...


def _async_endpoint(declaration):
    """Write a stub again with ``async def``; streams have no such form yet."""
    function, hints = (
        declaration.function,
        typing.get_type_hints(declaration.function, include_extras=True),
    )
    if inspect.isgeneratorfunction(function):
        return None
    result = hints.get("return")
    reader = build_reader(result)
    if reader.stream and not isinstance(reader, (NoneReader, HeadersReader)):
        return None
    if result is Response:
        hints["return"] = AsyncResponse
    stub = types.FunctionType(_stub.__code__, function.__globals__, function.__name__)
    stub.__qualname__, stub.__annotations__ = function.__qualname__, hints
    stub.__signature__ = inspect.signature(function)
    options = {**declaration.options, "idempotent": declaration.idempotent}
    return HTTP(declaration.method, declaration.path, **options)(stub)


def async_form(cls):
    """Return the asynchronous form of a service or client class."""
    if cls in (Client, BaseService) or cls.__module__.startswith("wirecall"):
        return AsyncClient if issubclass(cls, Client) else AsyncService
    if cls not in _classes:
        body = {}
        for name, value in vars(cls).items():
            declaration = getattr(value, "_wirecall", None)
            if isinstance(declaration, Declaration):
                value = _async_endpoint(declaration)
            elif isinstance(value, service):
                value = service(async_form(value.cls))
            elif name.startswith("_"):
                continue
            if value is not None:
                body[name] = value
        options = {"path": cls._path} if cls._path else {}
        base = async_form(cls.__mro__[1])
        _classes[cls] = types.new_class(
            cls.__name__, (base,), options, lambda space: space.update(body)
        )
    return _classes[cls]


class Blocking:
    """Makes an asynchronous client, or a part of it, look synchronous."""

    def __init__(self, target):
        self.__dict__["_target"] = target

    def __getattr__(self, name):
        value = getattr(self._target, name)
        if isinstance(value, BaseService):
            return Blocking(value)
        if not callable(value):
            return value

        def call(*args, **kwargs):
            if kwargs.get("returns") is Response:
                kwargs["returns"] = AsyncResponse
            result = value(*args, **kwargs)
            if inspect.iscoroutine(result):
                result = asyncio.run(result)
            return Blocking(result) if isinstance(result, BaseService) else result

        # What `build_request` needs.
        call.__self__ = getattr(value, "__self__", None)
        call._wirecall = getattr(value, "_wirecall", None)
        return call

    def __setattr__(self, name, value):
        setattr(self._target, name, value)


def blocking_client(cls, url, *, transport, **options):
    """Return the asynchronous form of a client, behind a synchronous face."""
    twin = AsyncMockTransport()
    twin.__dict__ = transport.__dict__  # the same routes and recorded requests
    if type(transport).send is not MockTransport.send:
        # A test class whose `send` always raises.
        async def send(request):
            raise AssertionError(f"unexpected response {transport.send(request)}")

        twin = AsyncMockTransport()
        twin.send = send
    assert set(_services_of(async_form(cls))) == set(_services_of(cls))
    return Blocking(async_form(cls)(url, transport=twin, **options))
