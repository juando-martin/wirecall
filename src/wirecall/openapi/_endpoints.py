# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Turning operations into services and endpoints."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Any, Optional
from urllib.parse import parse_qsl, urljoin, urlsplit

from .._async_client import AsyncClient
from .._base import _SERVICE_NAMES
from .._endpoint import check_path, error_model
from ._definition import Definition, Json
from ._errors import GenerateError, Notes
from ._layout import docstring, first_paragraph, literal, sentence, wrap
from ._models import (
    ANY,
    RECEIVED,
    SENT,
    STR,
    Models,
    Type,
    _list,
    _says_something,
    as_text,
)
from ._names import (
    MEMBERS,
    client_name,
    group_from_path,
    method_names,
    pascal,
    singular,
    snake,
    unique,
    words,
)
from ._pagination import Paged, Pagination, Subject
from ._settings import OperationSettings, Settings, server_origin
from ._webhooks import Hook, Hooks

VERBS = ("get", "put", "post", "delete", "patch", "head", "options", "trace", "query")
_DECORATORS = ("get", "put", "post", "delete", "patch", "head", "options")
_WITH_BODY = ("post", "put", "patch")
_IGNORED_HEADERS = ("accept", "content-type", "authorization")
_LINES = ("ndjson", "jsonl", "json-lines", "jsonlines", "json-seq", "stream+json")


@dataclass
class Parameter:
    """A parameter of an endpoint.

    Attributes:
        name: The Python name.
        code: The annotation.
        default: The default value, or an empty text.
        about: A description.
        positional: Whether it can be given by position.
        file: Whether there is always a file in it.
    """

    name: str
    code: str
    default: str = ""
    about: str = ""
    positional: bool = False
    file: bool = False


@dataclass
class Operation:
    """An operation of the definition.

    Attributes:
        verb: The HTTP method, in small letters unless it is an unusual one.
        path: The path in the definition.
        data: The operation object.
        item: The path item that it belongs to.
        settings: What the configuration says about it.
    """

    verb: str
    path: str
    data: Json
    item: Json
    settings: OperationSettings

    @property
    def place(self) -> str:
        """How notes and the configuration name it."""
        return f"{self.verb.upper()} {self.path}"

    @property
    def keys(self) -> list[str]:
        """The names by which the configuration can mean it."""
        return [self.id, self.place] if self.id else [self.place]

    @property
    def tags(self) -> list[str]:
        """The tags."""
        return [tag for tag in _list(self.data, "tags", str) if tag]

    @property
    def id(self) -> str:
        """The ``operationId``."""
        found = self.data.get("operationId")
        return found if isinstance(found, str) else ""


@dataclass
class Endpoint:
    """An endpoint, ready to be written.

    Attributes:
        name: The name of the method.
        operation: Where it comes from.
        path: The path with Python names.
        parameters: The parameters.
        result: The code of the result type, for the synchronous form.
        opens: Whether the result is a stream or arrives in pages, so that the
            asynchronous form is not ``async def``.
        options: The options of the decorator, as code.
        errors: The models for error bodies.
        doc: The docstring.
        key: The method and the whole path, as `wirecall.Endpoint.key` gives.
        examples: The example responses by status: JSON data, or a `Text`.
    """

    name: str
    operation: Operation
    path: str
    parameters: list[Parameter]
    result: str
    opens: bool
    options: dict[str, str]
    errors: dict[Any, str]
    doc: str
    key: str = ""
    examples: dict[int, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Text:
    """An example that is not plain JSON: a body with its media type.

    Attributes:
        media: The media type.
        data: JSON data for a JSON media type, or the text of the body.
        json: Whether the data is JSON.
    """

    media: str
    data: Any
    json: bool


@dataclass(frozen=True)
class Variant:
    """One of the methods for an operation that can answer with events or without.

    Attributes:
        events: Whether it reads server-sent events.
        stream: The value of the key ``stream`` that asks for this answer, or ``None``
            if the operation has no such key.
        place: Where this key is: ``"json"``, ``"form"``, ``"query"`` or ``""``.
        paired: Whether the operation has another method.
    """

    events: bool = False
    stream: Optional[bool] = None
    place: str = ""
    paired: bool = False


@dataclass
class ServiceClass:
    """A service.

    Attributes:
        name: The name of the class.
        attribute: The name in the client.
        path: The start of all its paths.
        endpoints: The endpoints.
        about: The description of the tag.
    """

    name: str
    attribute: str
    path: str
    endpoints: list[Endpoint]
    about: str


@dataclass
class Api:
    """Everything that the client files contain.

    Attributes:
        name: The name of the client class.
        title: The title in the definition.
        about: The description in the definition.
        base_url: The address of the first server, or an empty text.
        services: The services.
        errors: The models for error bodies that most endpoints share.
        login: How to pass the credentials, as code.
        pages: The names for ways to link pages that several endpoints share.
        webhooks: The webhooks that the API sends.
        callbacks: The callbacks of its operations.
    """

    name: str
    title: str
    about: str
    base_url: str
    services: list[ServiceClass]
    errors: dict[Any, str] = field(default_factory=dict)
    login: list[str] = field(default_factory=list)
    pages: dict[str, str] = field(default_factory=dict)
    webhooks: list[Hook] = field(default_factory=list)
    callbacks: list[Hook] = field(default_factory=list)


class Endpoints:
    """Works out the services of a client.

    Args:
        definition: The definition.
        settings: The configuration.
        models: Receives the models.
        notes: Receives what cannot be expressed.
    """

    def __init__(
        self, definition: Definition, settings: Settings, models: Models, notes: Notes
    ) -> None:
        self.definition = definition
        self.settings = settings
        self.models = models
        self.notes = notes
        self.pagination = Pagination(definition, settings, models, notes)
        self.hooks = Hooks(definition, models, notes)
        self.callbacks: list[Hook] = []
        # Worked out after all endpoints, so that their models keep their names.
        self._callbacks: list[tuple[str, Json, str]] = []
        info = definition.root.get("info")
        self.info: Json = info if isinstance(info, dict) else {}

    def build(self) -> Api:
        """Return the whole client."""
        title = first_paragraph(self.info.get("title")) or "API"
        groups: dict[str, tuple[str, list[Operation]]] = {}
        for operation in self._operations():
            label = self._group(operation)
            attribute = snake(label)
            groups.setdefault(attribute, (label, []))[1].append(operation)
        if not groups and not self.definition.root.get("webhooks"):
            raise GenerateError("the definition has no operations to generate")
        self.base_url = self._base_url([o for _, g in groups.values() for o in g])
        name = self.settings.client or client_name(title)
        # Service classes end in Service, so a new model never renames them.
        if name in self.models.taken:
            if self.settings.client:
                raise GenerateError(f"the client and a model are both called {name}")
            name = f"{name}Client"
        name = self._reserve(name)
        # The class body calls service() after the first of these names.
        attributes = {*AsyncClient._reserved, "service"}
        services = []
        for attribute, (label, operations) in groups.items():
            class_name = self._reserve(f"{pascal(label)}Service")
            endpoints = self._endpoints(label, operations)
            if not endpoints:
                continue
            prefix = _common_path([e.path for e in endpoints])
            for endpoint in endpoints:
                endpoint.path = endpoint.path[len(prefix) :]
            services.append(
                ServiceClass(
                    class_name,
                    unique([attribute, f"{attribute}_service"], attributes),
                    prefix,
                    endpoints,
                    self._about_tag(label),
                )
            )
        _share_no_examples(services, self.notes)
        # After the endpoints, so that their models keep the names they had.
        for name_data_place in self._callbacks:
            self.callbacks += self.hooks.callbacks(*name_data_place)
        webhooks = self.hooks.webhooks()
        if not groups and not webhooks:
            raise GenerateError("the definition has no operations to generate")
        about = first_paragraph(self.info.get("description"))
        return Api(
            name,
            title,
            about if len(about) < 600 else sentence(about),
            self.base_url,
            services,
            self._share_errors(services),
            self._login(),
            _share_pages(services),
            webhooks,
            self.callbacks,
        )

    def _reserve(self, name: str) -> str:
        """Return a free class name for both forms, which no model gets then."""
        while True:
            name = unique([name], self.models.taken)
            if f"Async{name}" not in self.models.taken:
                self.models.taken.add(f"Async{name}")
                return name

    # -- finding operations --------------------------------------------------

    def _operations(self) -> list[Operation]:
        """Return the operations that the configuration wants."""
        found = []
        paths = self.definition.root.get("paths")
        for path, raw in paths.items() if isinstance(paths, dict) else ():
            if path.startswith("x-"):
                continue
            item, _ = self.definition.follow(raw, path)
            pairs = [(verb, item.get(verb)) for verb in VERBS]
            more = item.get("additionalOperations")
            pairs += list(more.items()) if isinstance(more, dict) else []
            for verb, data in pairs:
                if not isinstance(data, dict):
                    continue
                operation = Operation(verb, path, data, item, OperationSettings())
                keys = operation.keys
                operation.settings = self.settings.operation(keys)
                if not re.fullmatch(r"[A-Za-z][A-Za-z-]*", verb):
                    self.notes.add("method that does not exist", operation.place)
                elif self.settings.wants(keys, operation.tags):
                    found.append(operation)
        return found

    def _group(self, operation: Operation) -> str:
        """Return the name of the service of an operation."""
        name = operation.settings.name
        if name and "." in name:
            return name.partition(".")[0]
        label = operation.tags[0] if operation.tags else ""
        if not words(label):
            label = group_from_path(operation.path)
        if label in self.settings.services:
            self.settings.use("services", label)
            return self.settings.services[label]
        return label

    def _about_tag(self, label: str) -> str:
        """Return the description of a tag."""
        renamed = {new: old for old, new in self.settings.services.items()}
        for tag in _list(self.definition.root, "tags"):
            if isinstance(tag, dict) and tag.get("name") in (label, renamed.get(label)):
                return sentence(tag.get("description"))
        return ""

    # -- servers and credentials ---------------------------------------------

    def _server(self, holder: Json, where: str) -> Optional[str]:
        """Return the first server of an object, if it can be used."""
        servers = _list(holder, "servers")
        if not servers or not isinstance(servers[0], dict):
            return None
        server = servers[0]
        url = str(server.get("url", ""))
        variables = server.get("variables")
        for name, data in variables.items() if isinstance(variables, dict) else ():
            if isinstance(data, dict) and "default" in data:
                url = url.replace(f"{{{name}}}", str(data["default"]))
        base = getattr(self, "base_url", "")
        try:
            relative = bool(url) and not urlsplit(url).scheme
        except ValueError:
            relative = False
        if base and relative:
            # A relative address belongs to the place of the definition, which the
            # command does not know. Mostly it means the server of the client.
            url = urljoin(f"{base}/", url)
            self.notes.add(
                "relative server, joined with the server of the client", where
            )
        try:
            parts = urlsplit(url)
            good = parts.scheme in ("http", "https") and bool(parts.hostname)
            _ = parts.port
        except ValueError:
            good = False
        if not good or re.search(r"[{}?#@\s]", url) or not url.isprintable():
            self.notes.add("server without a complete address", f"{where}: {url}")
            return None
        return urlsplit(url).geturl().rstrip("/")  # the scheme in small letters

    def _base_url(self, operations: list[Operation]) -> str:
        """Return the server of the client."""
        own = self._server(self.definition.root, "the definition")
        if own is None and not _list(self.definition.root, "servers"):
            # Some definitions name the server only next to each path.
            found = Counter(
                url
                for o in operations
                if (url := self._server(o.data, o.place) or self._server(o.item, ""))
            )
            own = found.most_common(1)[0][0] if found else None
        return own or ""

    def _login(self) -> list[str]:
        """Return the ways to log in, as code."""
        components, _ = self.definition.follow(self.definition.root.get("components"))
        schemes = components.get("securitySchemes")
        schemes = schemes if isinstance(schemes, dict) else {}
        needs = _list(self.definition.root, "security") or [{n: []} for n in schemes]
        found: list[str] = []
        for need in needs:
            if len(need) == 1:
                for code in self._oauth2(str(next(iter(need))), schemes):
                    if code not in found:
                        found.append(code)
            parts = [self._auth(str(name), schemes.get(name)) for name in need]
            if not parts or None in parts:
                continue
            names = [part for part in parts if part]
            code = names[0] if len(names) == 1 else f"MultiAuth({', '.join(names)})"
            if code not in found:
                found.append(code)
        return found

    def _oauth2(self, name: str, schemes: dict[str, Any]) -> list[str]:
        """Return the helpers that fit an OAuth2 scheme with a token URL.

        They are only text for the reader: the code never sends a secret to a URL
        of the definition by itself.
        """
        raw = schemes.get(name)
        if raw is None:
            return []
        scheme, _ = self.definition.follow(raw, name)
        flows = scheme.get("flows") if scheme.get("type") == "oauth2" else None
        flows = flows if isinstance(flows, dict) else {}
        found = []
        client = _dict(flows.get("clientCredentials"))
        if url := _https(client.get("tokenUrl")):
            found.append(
                f"RefreshingAuth(ClientCredentials({literal(url)}, "
                f'"client id", "client secret"))'
            )
        code = _dict(flows.get("authorizationCode"))
        if url := _https(code.get("refreshUrl")) or _https(code.get("tokenUrl")):
            found.append(
                f"RefreshingAuth(RefreshToken({literal(url)}, "
                f'"client id", "client secret", refresh_token="refresh token"))'
            )
        return found

    def _auth(self, name: str, raw: Any) -> Optional[str]:
        """Return the code for one security scheme."""
        scheme, _ = self.definition.follow(raw, name)
        kind, how = scheme.get("type"), str(scheme.get("scheme", "")).lower()
        if kind == "http" and how == "basic":
            return 'BasicAuth("user", "password")'
        if kind in ("oauth2", "openIdConnect") or (kind == "http" and how == "bearer"):
            return 'BearerAuth("token")'
        if kind == "apiKey" and scheme.get("in") in ("header", "query"):
            place = ', location="query"' if scheme["in"] == "query" else ""
            return f'ApiKeyAuth({literal(str(scheme.get("name")))}, "key"{place})'
        self.notes.add("credentials that need an Auth class of your own", name)
        return None

    # -- endpoints -----------------------------------------------------------

    def _endpoints(self, label: str, operations: list[Operation]) -> list[Endpoint]:
        """Return the endpoints of one service."""
        taken = {*_SERVICE_NAMES, "stream", *MEMBERS}
        found = []
        chosen = Counter(
            o.settings.name.rpartition(".")[2] for o in operations if o.settings.name
        )
        wished = set(chosen)
        if twice := [name for name, count in chosen.items() if count > 1]:
            raise GenerateError(
                f"the configuration calls several methods of {label!r} {twice[0]!r}"
            )
        if reserved := wished & taken:
            raise GenerateError(f"a method cannot be called {sorted(reserved)[0]!r}")
        taken |= wished
        named = []
        for operation in operations:
            if operation.settings.name:
                name = operation.settings.name.rpartition(".")[2]
            else:
                verb, path = operation.verb.lower(), operation.path
                names = method_names(label, path, verb, operation.id)
                name = unique([n for n in names if n], taken)
            named.append((name, operation))
        for name, operation in named:
            base = pascal(singular(label)) + pascal(name)
            for variant in self._variants(operation):
                own = name
                if variant.events and variant.paired:
                    own = unique([f"{name}_stream", f"stream_{name}"], taken)
                endpoint = self._endpoint(own, base, operation, variant)
                if endpoint is None:
                    break
                found.append(endpoint)
        return found

    def _variants(self, operation: Operation) -> list[Variant]:
        """Return the methods that an operation needs: usually one.

        One that answers with JSON or with server-sent events, usually by a key
        ``stream`` of the request, gets two, because a method has one result type.
        """
        kinds: set[bool] = set()
        found: set[str] = set()
        for _, content, _ in self._answers(operation):
            found |= content.keys()
            kinds |= {_is_events(media) for media in content}
        wish = operation.settings.result_media
        if wish is not None:
            if wish not in found:
                raise GenerateError(f"{operation.place} has no result of type {wish!r}")
            chosen = {_is_events(wish)}
        else:
            chosen = kinds
        if True not in kinds:
            return [Variant()]
        place, allowed = self._stream_key(operation)
        if place and not chosen & allowed:
            # The key cannot ask for this answer, so it stays an ordinary parameter.
            place = ""
        if place and chosen & allowed:
            if wish is None and chosen - allowed == {False}:
                what = "answer without events left out, because stream is always true"
                self.notes.add(what, operation.place)
            chosen &= allowed
        return [
            Variant(events, events if place else None, place, len(chosen) > 1)
            for events in sorted(chosen)
        ]

    def _stream_key(self, operation: Operation) -> tuple[str, set[bool]]:
        """Find the boolean ``stream`` of a request, and the values that it allows."""
        media, schema = self._chosen_body(operation)
        if schema is not None:
            found = self._truths(self.models.shape(schema).flat().properties)
            if found and _is_form(media):
                return "form", found
            if found and _is_json(media) and operation.verb not in ("get", "head"):
                return "json", found
        query = self._given(operation)
        names = {wire: data.get("schema") for (p, wire), (data, _) in query.items()
                 if p == "query"}  # fmt: skip
        found = self._truths(names)
        return ("query", found) if found else ("", set())

    def _truths(self, properties: Json) -> set[bool]:
        """Return the values of a property ``stream``, if it is a boolean."""
        return self._allowed(properties.get("stream")) or set()

    def _allowed(self, raw: Any, depth: int = 0) -> Optional[set[bool]]:
        """Return the booleans that a schema allows, or ``None`` if it does not say.

        Any alternative of anyOf or oneOf may be taken, but every part of allOf
        holds, also inside each other.
        """
        schema, _ = self.definition.follow(raw)
        if depth > 20 or not isinstance(schema, dict):
            return None
        limits = [_booleans(schema)]
        alternatives = [
            self._allowed(part, depth + 1)
            for word in ("anyOf", "oneOf")
            for part in _list(schema, word)
        ]
        if any(found is not None for found in alternatives):
            limits.append(set().union(*(f for f in alternatives if f is not None)))
        limits += [self._allowed(part, depth + 1) for part in _list(schema, "allOf")]
        known = [found for found in limits if found is not None]
        return set.intersection(*known) if known else None

    def _endpoint(
        self, name: str, base: str, operation: Operation, variant: Variant
    ) -> Optional[Endpoint]:
        """Return an endpoint, or ``None`` if its path cannot be used."""
        taken = {"self"}
        options: dict[str, str] = {}
        path, parameters, fixed = self._parameters(operation, base, taken, variant)
        if variant.place == "json":
            options["json"] = f'{{"stream": {variant.stream}}}'
        if fixed:
            text = ", ".join(f"{literal(k)}: {literal(v)}" for k, v in fixed)
            options["query"] = f"{{{text}}}"
        try:
            check_path(path)
        except TypeError:
            self.notes.add("path that cannot be used, left out", operation.place)
            return None
        body, media = self._body(operation, base, taken, variant)
        first = [p for p in parameters if p.positional]
        rest = [p for p in parameters if not p.positional]
        first += [p for p in body if p.positional]
        rest += [p for p in body if not p.positional]
        rest.sort(key=lambda p: bool(p.default))
        if body and media.split(";")[0].strip().lower() == "multipart/form-data":
            if not any(p.file for p in body):
                options["multipart"] = "True"
        result, opens = self._result(operation, base, variant)
        statuses = operation.settings.none_on
        if opens and variant.paired:
            statuses = []
        more = ""
        if variant.paired and variant.events:
            more = "The answer arrives as server-sent events."
        paged = None if opens or statuses else self._pages(operation, base)
        if paged is not None:
            options["pagination"] = paged.style
            if result.kind == "model":
                more = f"Each page is read as a ``{result.code}``."
            result, opens = Type(f"Paginated[{paged.item}]", "raw"), True
        if statuses:
            if opens:
                raise GenerateError(f"{operation.place}: a stream has no none_on")
            text = ", ".join(map(str, statuses))
            options["none_on"] = text if len(statuses) == 1 else f"({text})"
            if result.kind == "any":
                result = Type("Optional[Any]", "none")
            result = replace(result, null=result.kind != "none")
        data = operation.data
        if data.get("security") == []:
            options["auth"] = "None"
        elif isinstance(data.get("security"), list):
            if data["security"] != self.definition.root.get("security", []):
                self._note_login(operation)
        for holder in (operation.data, operation.item):
            server = self._server(holder, operation.place)
            if server is not None:
                if not self._use_server(server, operation, options):
                    return None
                break
        if data.get("callbacks"):
            self._callbacks.append((name, data, operation.place))
        verb = operation.verb
        method = verb.upper() if verb in VERBS else verb
        return Endpoint(
            name,
            operation,
            path,
            [*first, *rest],
            result.optional,
            opens,
            options,
            self._errors(operation, base),
            self._doc(operation, [*first, *rest], more),
            f"{method} {path or '/'}",
            self._examples(operation, variant),
        )

    def _examples(self, operation: Operation, variant: Variant) -> dict[int, Any]:
        """Return the example responses of an operation, by status.

        Each status gets the example of the media type that the endpoint reads,
        chosen as for the result. Ranges such as ``2XX`` and ``default`` have no
        status to answer with.
        """
        if not self.settings.examples:
            return {}
        where = operation.place
        found: dict[int, Any] = {}
        for code, raw in _dict(operation.data.get("responses")).items():
            if not (len(code) == 3 and code.isdigit() and 100 <= int(code) <= 599):
                continue
            status = int(code)
            response, _ = self.definition.follow(raw, where)
            content = {
                k: v
                for k, v in _dict(_dict(response).get("content")).items()
                if "/" in k and isinstance(v, dict)
            }
            if 200 <= status < 300:
                content = {
                    k: v for k, v in content.items() if _is_events(k) == variant.events
                }
                wish = operation.settings.result_media
                if wish in content:
                    content = {wish: content[wish]}
            if not content:
                continue
            media = min(content, key=_media_rank)
            value = self._example_value(content[media], where)
            if value is not _ABSENT:
                entry = self._example_entry(media, value, where)
                if entry is not _ABSENT:
                    found[status] = entry
        return found

    def _example_value(self, media: Json, where: str) -> Any:
        """Return the example of a media type, or ``_ABSENT``."""
        if "example" in media:
            return media["example"]
        examples = _dict(media.get("examples"))
        if not examples:
            return _ABSENT
        first, _ = self.definition.follow(next(iter(examples.values())), where)
        first = _dict(first)
        if "value" in first:
            return first["value"]
        if "externalValue" in first:
            self.notes.add("example in another file (externalValue), left out", where)
        return _ABSENT

    def _example_entry(self, media: str, value: Any, where: str) -> Any:
        """Return an example as it is written, or ``_ABSENT`` with a note."""
        try:
            text = json.dumps(value, default=_iso, allow_nan=False)
        except (TypeError, ValueError, RecursionError):
            self.notes.add("example with no JSON form, left out", where)
            return _ABSENT
        if len(text) > _EXAMPLE_LIMIT:
            self.notes.add("example larger than 64 KiB, left out", where)
            return _ABSENT
        data = json.loads(text)
        if _depth(data) > _EXAMPLE_DEPTH:
            # Each level is a bracket, and Python reads only so many.
            self.notes.add("example nested too deeply, left out", where)
            return _ABSENT
        bare = media.split(";")[0].strip().lower()
        if _is_json(bare):
            if bare == "application/json" or data is None:
                return data
            return Text(media, data, True)
        if isinstance(data, str) and (bare.startswith("text/") or _is_events(bare)):
            return Text(media, data, False)
        self.notes.add(
            "example of a body that is neither JSON nor text, left out", where
        )
        return _ABSENT

    def _pages(self, operation: Operation, base: str) -> Optional[Paged]:
        """Return how the result of an operation is cut into pages, if it is."""
        if operation.verb == "head" or not operation.settings.pagination:
            return None
        answers = self._answers(operation)
        empty = any(not content for _, content, _ in answers)
        wish = operation.settings.result_media
        found = []
        for _, content, response in answers:
            media = min(content, key=_media_rank) if wish is None and content else wish
            if media in content and _is_json(media):
                found.append((content[media].get("schema"), response))
            elif content:
                return None
        if len(found) != 1:
            return None
        schema, response = found[0]
        headers = response.get("headers")
        headers = headers if isinstance(headers, dict) else {}
        query = {wire: data.get("schema", {}) for (place, wire), (data, _) in
                 self._given(operation).items() if place == "query"}  # fmt: skip
        media, body = self._chosen_body(operation)
        subject = Subject(
            operation.place,
            operation.keys,
            query,
            body if _is_json(media) else None,
            schema,
            frozenset(name.lower() for name in headers),
            empty,
            operation.data,
            operation.verb == "get" and not operation.settings.none_on,
        )
        return self.pagination.find(subject, singular(f"{base}Result"))

    def _use_server(
        self, server: str, operation: Operation, options: dict[str, str]
    ) -> bool:
        """Add the options for an endpoint with its own server.

        The definition may come from anyone, so another server gets the credentials
        only if the configuration says so.

        Returns:
            Whether the endpoint can be used.
        """
        where = f"{operation.place}: {server}"
        if server == self.base_url:
            return True
        if not self.base_url:
            self.notes.add("server of an endpoint, not used without a main one", where)
            return True
        if server.startswith("http:") and self.base_url.startswith("https:"):
            self.notes.add("endpoint on a server without encryption, left out", where)
            return False
        options["base_url"] = literal(server)
        if server_origin(server) == server_origin(self.base_url):
            return True
        if self.settings.trusts(server):
            self.notes.add("endpoint on another server, which gets credentials", where)
        else:
            options["auth"] = "None"
            self.notes.add(
                "endpoint on another server, without credentials unless it is in "
                "trusted_servers",
                where,
            )
        return True

    def _note_login(self, operation: Operation) -> None:
        """Note an operation that takes other credentials than the rest."""
        usual = [set(need) for need in _list(self.definition.root, "security")]
        own = [list(need) for need in _list(operation.data, "security")]
        fits = any(set(need) <= login for need in own for login in usual)
        if any(usual) and own and not fits:
            names = " or ".join(" and ".join(need) for need in own)
            self.notes.add(
                "endpoint with other credentials", f"{operation.place}: {names}"
            )

    def _doc(
        self, operation: Operation, parameters: list[Parameter], extra: str
    ) -> str:
        """Write the docstring of an endpoint.

        Args:
            operation: The operation.
            parameters: The parameters.
            extra: A sentence about the result, which the definition does not have.
        """
        data = operation.data
        summary = sentence(data.get("summary"))
        more = first_paragraph(data.get("description"))
        if not summary:
            summary, more = sentence(more), ""
        if more.rstrip(".") == summary.rstrip(".") or len(more) > 600:
            more = ""
        if data.get("deprecated") is True:
            more = f"Deprecated. {more}".strip()
        if extra:
            more = (
                f"{more if more[-1:] in (*'.!?:', '') else more + '.'} {extra}".strip()
            )
        entries = [(p.name, p.about) for p in parameters]
        if not self.settings.descriptions:
            more, entries = "", []
        summary = summary or f"{operation.verb.upper()} {operation.path}"
        return docstring(summary, 8, more, entries)

    # -- parameters ----------------------------------------------------------

    def _given(
        self, operation: Operation
    ) -> dict[tuple[str, str], tuple[Json, Optional[str]]]:
        """Return the parameters in the definition, by place and name."""
        seen: dict[tuple[str, str], tuple[Json, Optional[str]]] = {}
        for holder in (operation.item, operation.data):
            for raw in _list(holder, "parameters"):
                data, ref = self.definition.follow(raw, operation.place)
                if isinstance(data.get("name"), str) and "in" in data:
                    seen[str(data["in"]), data["name"]] = data, ref
        return seen

    def _parameters(
        self, operation: Operation, base: str, taken: set[str], variant: Variant
    ) -> tuple[str, list[Parameter], list[tuple[str, str]]]:
        """Return the path with Python names, the parameters and the fixed query."""
        seen = self._given(operation)
        # Some definitions tell operations on one path apart with a fragment, which
        # is never sent.
        path, _, query = operation.path.partition("#")[0].partition("?")
        found = []
        used: dict[str, tuple[Json, Optional[str]]] = {}
        names = {}
        wires = list(dict.fromkeys(re.findall(r"\{([^{}]*)\}", path)))
        for wire in wires:
            data, ref = used[wire] = seen.pop(("path", wire), ({}, None))
            if not data:
                self.notes.add(
                    "part of a path that is not described, now str",
                    f"{operation.place} {wire}",
                )
            found.append(self._path_parameter(operation, wire, data, ref, taken))
            names[wire] = found[-1].name
        path = re.sub(r"\{([^{}]*)\}", lambda match: f"{{{names[match[1]]}}}", path)
        # The names that each query parameter sends, and whether it is an object.
        sent: list[tuple[set[str], bool, Parameter, str]] = []
        fixed = self._fixed_query(query, operation, seen, used)
        if variant.place == "query":
            seen.pop(("query", "stream"), None)
            fixed.append(("stream", "true" if variant.stream else "false"))
        for wire in operation.settings.multi_segment:
            if wire not in wires:
                raise GenerateError(f"{operation.place}: no path parameter {wire!r}")
        for (place, wire), (data, ref) in seen.items():
            where = f"{operation.place} {wire}"
            if place not in ("query", "header"):
                what = {"path": "path parameter that the path does not have"}.get(
                    place, f"parameter in a {place}, left out"
                )
                self.notes.add(what, where)
                continue
            if place == "header" and wire.lower() in _IGNORED_HEADERS:
                continue
            wishes = [self._parameter_name(wire), f"{place}_{snake(wire)}"]
            hint = pascal(ref.rpartition("/")[2]) if ref else base + pascal(wire)
            made = self._query_or_header(place, wire, data, hint, where)
            if made is None:
                continue
            tp, marker, options = made
            name = unique(wishes, taken)
            needed = data.get("required") is True
            inner = tp.optional if needed else tp.maybe()
            found.append(
                Parameter(
                    name,
                    self._mark(inner, tp, marker, name, wire, options),
                    "" if needed else "None",
                    self._about(data),
                )
            )
            if place == "query" and options.get("style") != "deep":
                flat = options.get("style") == "flat"
                keys = {wire}
                if flat:
                    schema, source = self.definition.follow(data.get("schema"))
                    fields = self.models.shape(schema).flat().properties
                    parts = {
                        key: self.definition.follow(item)[0]
                        for key, item in fields.items()
                    }
                    whole = not self.models.only_sent(source)
                    keys = {
                        key
                        for key, part in parts.items()
                        if whole
                        or part.get("readOnly") is not True
                        or part.get("writeOnly") is True
                    }
                sent.append((keys, flat, found[-1], where))
        # The library sends each name once, so the object keeps it, whose field
        # can still be given.
        claimed: set[str] = set()
        for keys, flat, parameter, where in sorted(sent, key=lambda item: not item[1]):
            if keys & claimed:
                what = "query parameter with a name that another one sends, left out"
                self.notes.add(what, where)
                found = [item for item in found if item is not parameter]
            elif flat:
                claimed |= keys
        return path, found, fixed

    def _fixed_query(
        self,
        query: str,
        operation: Operation,
        seen: dict[tuple[str, str], tuple[Json, Optional[str]]],
        used: dict[str, tuple[Json, Optional[str]]],
    ) -> list[tuple[str, str]]:
        """Return the pairs of a query in the path, which is common but not allowed.

        A pair such as ``q={text}`` becomes a parameter instead.
        """
        fixed = []
        for key, value in parse_qsl(query, keep_blank_values=True):
            if not re.search(r"[{}]", value):
                fixed.append((key, value))
                continue
            whole = re.fullmatch(r"\{([^{}]*)\}", value)
            where = f"{operation.place} {key}"
            if not whole:
                self.notes.add("query in a path that is not clear, left out", where)
                continue
            name = whole[1]
            if ("query", name) in seen:
                data, ref = seen.pop(("query", name))
            else:
                data, ref = seen.pop(("path", name), used.get(name, ({}, None)))
                if not data:
                    what = "part of a path that is not described, now str"
                    self.notes.add(what, where)
                data = {**data, "required": True}
            seen.setdefault(("query", key), (data, ref))
        return fixed

    @staticmethod
    def _parameter_name(wire: str) -> str:
        """Return the Python name of a parameter."""
        name = snake(wire)
        return f"{name}_" if name == "self" else name

    def _about(self, data: Json) -> str:
        """Describe a parameter, with what the server does without it."""
        schema, _ = self.definition.follow(data.get("schema"))
        return self.models.describe({**schema, **data}, str(data.get("name")))

    def _path_parameter(
        self,
        operation: Operation,
        wire: str,
        data: Json,
        ref: Optional[str],
        taken: set[str],
    ) -> Parameter:
        """Return a parameter of the path."""
        where = f"{operation.place} {wire}"
        hint = pascal(ref.rpartition("/")[2] if ref else wire)
        tp = as_text(self.models.type(data.get("schema"), hint, SENT, where=where))
        if data.get("style", "simple") != "simple":
            self.notes.add("path parameter in a special style, now plain", where)
        if not tp.simple:
            if data and tp.kind != "any":
                self.notes.add("path parameter that is not a single value", where)
            tp = STR
        name = unique([self._parameter_name(wire)], taken)
        code = tp.code
        if wire in operation.settings.multi_segment or data.get("x-multi-segment"):
            code = f"Annotated[{code}, PathParam(multi=True)]"
        return Parameter(name, code, "", self._about(data), True)

    def _query_or_header(
        self, place: str, wire: str, data: Json, hint: str, where: str
    ) -> Optional[tuple[Type, str, dict[str, str]]]:
        """Return the type, the marker and the options of a parameter."""
        content = data.get("content")
        if isinstance(content, dict) and content:
            media, inner = next(iter(content.items()))
            schema = inner.get("schema") if isinstance(inner, dict) else None
            tp = self.models.type(schema, hint, SENT, where=where)
            if place == "query" and "json" in media:
                return tp, "Query", {"style": "json"}
            if tp.simple:
                return as_text(tp), place.capitalize(), {}
            self.notes.add(f"{place} parameter that is an object, left out", where)
            return None
        tp = as_text(self.models.type(data.get("schema"), hint, SENT, where=where))
        style, explode = data.get("style"), data.get("explode")
        if place == "header":
            if not tp.flat and tp.kind != "any":
                self.notes.add("header that is an object, left out", where)
                return None
            return (tp if tp.kind != "any" else STR), "Header", {}
        options: dict[str, str] = {}
        if tp.kind == "any":
            tp = Type("str", null=tp.null) if style != "deepObject" else tp
        if style == "deepObject":
            return tp, "Query", {"style": "deep"}
        if tp.flat or (tp.kind == "union" and all(m.flat for m in tp.members)):
            if not tp.simple:
                joined = {"spaceDelimited": "space", "pipeDelimited": "pipe"}
                if style in joined and explode is not True:
                    options["style"] = joined[style]
                elif explode is False:
                    options["style"] = "csv"
            return tp, "Query", options
        if tp.kind in ("model", "dict") and explode is not False:
            return tp, "Query", {"style": "flat"}
        self.notes.add(
            "query parameter without a known way to send it, left out", where
        )
        return None

    def _mark(
        self,
        code: str,
        tp: Type,
        marker: str,
        name: str,
        wire: str,
        options: dict[str, str],
    ) -> str:
        """Add a marker to a type, in its short form if that is enough."""
        if marker == "Header":
            fits = name.replace("_", "-").lower() == wire.lower()
        else:
            fits = self.models.wire(name) == wire
        arguments = [] if fits else [literal(wire)]
        arguments += [f"{key}={literal(value)}" for key, value in options.items()]
        if arguments:
            return f"Annotated[{code}, {marker}Param({', '.join(arguments)})]"
        if marker == "Query" and tp.flat:
            return code
        return f"{marker}[{code}]"

    # -- bodies --------------------------------------------------------------

    def _chosen_body(self, operation: Operation) -> tuple[str, Any]:
        """Return the media type and the schema of the body that will be used."""
        request, _ = self.definition.follow(operation.data.get("requestBody"))
        content = request.get("content")
        content = content if isinstance(content, dict) else {}
        usable = [k for k, v in content.items() if "/" in k and isinstance(v, dict)]
        if not usable:
            return "", None
        media = operation.settings.media or min(usable, key=_media_rank)
        if media not in usable:
            return "", None
        return media.lower(), content[media].get("schema")

    def _body(
        self, operation: Operation, base: str, taken: set[str], variant: Variant
    ) -> tuple[list[Parameter], str]:
        """Return the parameters of the body, and its media type."""
        request, ref = self.definition.follow(
            operation.data.get("requestBody"), operation.place
        )
        content = request.get("content")
        wish = operation.settings.media
        content = (
            {k: v for k, v in content.items() if "/" in k and isinstance(v, dict)}
            if isinstance(content, dict)
            else {}
        )
        if wish is not None and wish not in content:
            raise GenerateError(f"{operation.place} has no body of type {wish!r}")
        if not content:
            return [], ""
        media = wish or min(content, key=_media_rank)
        others = [m for m in content if m != media]
        if others and wish is None:
            self.notes.add(
                "body with several media types, one used",
                f"{operation.place}: {media}, not {', '.join(others)}",
            )
        base = pascal(ref.rpartition("/")[2]) if ref else f"{base}Body"
        schema = content[media].get("schema", content[media].get("itemSchema"))
        needed = request.get("required") is True
        about = self.models.describe(request)
        bare = media.split(";")[0].strip().lower()
        if bare in ("multipart/form-data", "application/x-www-form-urlencoded"):
            encoding = content[media].get("encoding")
            encoding = encoding if isinstance(encoding, dict) else {}
            files = bare.startswith("multipart")
            shape = self.models.shape(schema)
            self.models.note_unknown(shape, operation.place)
            self.models.note_extra(shape, operation.place)
            if not needed and shape.required:
                what = "optional body, which its fields make necessary"
                self.notes.add(what, operation.place)
            shape = shape.flat()
            if variant.place == "form":
                # A form has no fixed fields, but this one has only one value.
                only = {"type": "boolean", "enum": [variant.stream]}
                shape.properties["stream"] = only
                shape.required["stream"] = None
            found = [
                self._field(wire, prop, wire in shape.required, files, encoding, base,
                            operation, taken)
                for wire, prop in shape.properties.items()
                if self.models._one_way(prop) != RECEIVED
            ]  # fmt: skip
            named = isinstance(schema, dict) and "properties" in schema
            if not found and not named and _says_something(schema):
                self.notes.add("form without fields", operation.place)
            return [p for p in found if p is not None], media
        if _is_json(bare) and not any(word in bare for word in _LINES):
            return self._json_body(
                schema, media, needed, base, about, operation, taken, variant
            ), media
        target, _ = self.definition.follow(schema, operation.place)
        if bare in ("*/*", "application/*") and _says_something(target):
            if target.get("type") != "string":
                media = "application/json"
                return self._json_body(
                    schema, media, needed, base, about, operation, taken, variant
                ), media
        if "xml" in bare:
            self.notes.add("body in XML, now bytes", operation.place)
        elif target.keys() & {"properties", "allOf", "oneOf", "anyOf"}:
            self.notes.add("body in an unknown format, now bytes", operation.place)
        name = unique(["body", "content"], taken)
        if bare.startswith("text/") and bare != "text/xml":
            code = "str" if needed else "Optional[str]"
        else:
            code = "Union[bytes, Path]" if needed else "Union[bytes, Path, None]"
        code = (
            f"Body[{code}]"
            if bare == "application/octet-stream" or "*" in bare
            else f"Annotated[{code}, BodyParam(content_type={literal(media)})]"
        )
        default = "" if needed else "None"
        return [Parameter(name, code, default, about, True)], media

    def _json_body(
        self,
        schema: Any,
        media: str,
        needed: bool,
        base: str,
        about: str,
        operation: Operation,
        taken: set[str],
        variant: Variant,
    ) -> list[Parameter]:
        """Return the parameters for a JSON body."""
        options = {}
        if media.split(";")[0].strip().lower() != "application/json":
            options["content_type"] = literal(media)
        if isinstance(schema, dict) and not options and _is_inline(schema):
            shape = self.models.shape(schema)
            self.models.note_unknown(shape, operation.place)
            self.models.note_extra(shape, operation.place)
            if not needed and shape.required:
                what = "optional body, which its fields make necessary"
                self.notes.add(what, operation.place)
            found = [
                self._key(wire, prop, wire in shape.required, base, taken)
                for wire, prop in shape.properties.items()
                if self.models._one_way(prop) != RECEIVED
                and not (variant.place == "json" and wire == "stream")
            ]
            if not found and variant.place == "json":
                return []
            if len(found) == 1:
                only, wire = found[0]
                arguments = [] if self.models.wire(only.name) == wire else [
                    literal(wire)
                ]  # fmt: skip
                arguments.append("embed=True")
                only.code = f"Annotated[{only.code}, BodyParam({', '.join(arguments)})]"
                return [only]
            for parameter, wire in found:
                fits = self.models.wire(parameter.name) == wire
                parameter.code = (
                    f"Body[{parameter.code}]"
                    if fits
                    else f"Annotated[{parameter.code}, BodyParam({literal(wire)})]"
                )
            if found:
                return [parameter for parameter, _ in found]
        tp = self.models.type(schema, base, SENT, where=operation.place)
        # A name that comes from the model, so that it says what to pass.
        inner = tp if tp.kind == "model" or tp.named else None
        wish = snake(inner.code) if inner else "body"
        name = unique([wish, f"{wish}_body"], taken)
        code = tp.optional if needed else tp.maybe()
        # Wirecall takes these for a raw body, if nothing says that they are JSON.
        kinds = {m.code if m.kind == "scalar" else m.kind for m in tp.members or (tp,)}
        if options:
            raw = kinds & {"str", "bytes", "literal", "any"}
            marker = "JsonBody" if raw else "BodyParam"
            code = (
                f"Annotated[{code}, {marker}(content_type={options['content_type']})]"
            )
        elif "bytes" in kinds:
            code = f"Json[{code}]"
        elif tp.kind != "model" or operation.verb not in _WITH_BODY:
            code = f"Body[{code}]"
        return [Parameter(name, code, "" if needed else "None", about, True)]

    def _key(
        self, wire: str, schema: Any, needed: bool, base: str, taken: set[str]
    ) -> tuple[Parameter, str]:
        """Return the parameter for one key of an inline JSON body."""
        name = unique([self._parameter_name(wire), f"body_{snake(wire)}"], taken)
        hint = base.removesuffix("Body") + pascal(wire)
        tp = self.models.type(schema, hint, SENT, where=f"{base}.{wire}")
        about = self.models.describe(schema, name)
        code, default = tp.optional, ""
        if not needed:
            if tp.null:
                code = tp.unsettable
                default = "UNSET"
            else:
                code, default = tp.maybe(), "None"
        elif len(tp.values) == 1 and not tp.null:
            default = literal(tp.values[0])
        return Parameter(name, code, default, about), wire

    def _field(
        self,
        wire: str,
        schema: Any,
        needed: bool,
        multipart: bool,
        encoding: Json,
        base: str,
        operation: Operation,
        taken: set[str],
    ) -> Optional[Parameter]:
        """Return the parameter for one field of a form."""
        name = unique([self._parameter_name(wire), f"form_{snake(wire)}"], taken)
        where = f"{operation.place} {wire}"
        hint = base.removesuffix("Body") + pascal(wire)
        tp = self.models.type(schema, hint, SENT, files=multipart, where=where)
        options: dict[str, str] = {}
        marker = "Form"
        members = tp.members or (tp,)
        kinds = {(m.item or m).kind if m.kind == "list" else m.kind for m in members}
        how = encoding.get(wire)
        how = how if isinstance(how, dict) else {}
        media = str(how.get("contentType", "")).strip()
        if not re.fullmatch(r"[\w.+-]+/[\w.+-]+", media) or media == "text/plain":
            media = ""
        if kinds == {"file"}:
            marker = "File"
        elif "file" in kinds:
            # The text form of such a field is usually the name of a known file.
            self.notes.add("form field that is a file or a value, now a file", where)
            files = [
                m for m in members if "file" in (m.kind, m.item.kind if m.item else "")
            ]
            tp = files[0] if len(files) == 1 else self.models.join_results(files, hint)
            marker = "File"
        elif how.get("style") == "deepObject":
            options["style"] = "deep"
        elif tp.kind == "any" or not all(m.flat for m in members):
            # An object is sent as JSON, but a text has to arrive without quotes.
            whole = tp.kind != "any" and not any(m.flat for m in members)
            options["style"] = "json" if whole else "mixed"
            if multipart and whole:
                if media and not _is_json(media):
                    what = "form field in an unknown format, now JSON"
                    self.notes.add(what, f"{where}: {media}")
                    media = ""
                media = media or "application/json"
        elif not tp.simple and how.get("explode") is False:
            joined = {"spaceDelimited": "space", "pipeDelimited": "pipe"}
            options["style"] = joined.get(str(how.get("style")), "csv")
        if marker == "Form":
            tp = as_text(tp) if "style" not in options else tp
            if multipart and media:
                options["content_type"] = media
        default = "" if needed else "None"
        code = tp.optional if needed else tp.maybe()
        if needed and len(tp.values) == 1:
            default = literal(tp.values[0])
        return Parameter(
            name,
            self._mark(code, tp, marker, name, wire, options),
            default,
            self.models.describe(schema, name),
            file=marker == "File" and needed and tp.kind == "file" and not tp.null,
        )

    # -- results -------------------------------------------------------------

    def _answers(self, operation: Operation) -> list[tuple[str, Json, Json]]:
        """Return the good answers: a name for the model, the content and the rest."""
        responses = operation.data.get("responses")
        responses = responses if isinstance(responses, dict) else {}
        good = [s for s in responses if s.startswith("2")]
        moved = any(s.startswith("3") and s != "304" for s in responses)
        if not good and not moved and "default" in responses:
            good = ["default"]
        found = []
        for status in good:
            response, ref = self.definition.follow(responses[status], operation.place)
            content = response.get("content")
            content = (
                {k: v for k, v in content.items() if "/" in k and isinstance(v, dict)}
                if isinstance(content, dict)
                else {}
            )
            name = pascal(ref.rpartition("/")[2]) if ref else ""
            found.append((name, content, response))
        return found

    def _result(
        self, operation: Operation, base: str, variant: Variant
    ) -> tuple[Type, bool]:
        """Return the result type, and whether it is a stream."""
        nothing = Type("None", "none")
        if operation.verb == "head":
            return Type("Headers", "other"), False
        responses = operation.data.get("responses")
        responses = responses if isinstance(responses, dict) else {}
        moved = [s for s in responses if s.startswith("3") and s != "304"]
        wish = operation.settings.result_media
        found: list[Type] = []
        sure = True
        raw: list[tuple[Type, bool]] = []
        empty = False
        for name, whole, _ in self._answers(operation):
            if not whole:
                empty = True
                continue
            content = {
                k: v for k, v in whole.items() if _is_events(k) == variant.events
            }
            if wish in content:
                content = {wish: content[wish]}
            if not content:
                continue
            hint = name or f"{base}Result"
            tp, opens, media = self._content(content, hint, operation)
            others = [m for m in content if m != media and "xml" not in m]
            if others:
                self.notes.add(
                    "result with several media types, one used",
                    f"{operation.place}: {media}, not {', '.join(others)}",
                )
            if opens or tp.kind == "raw":
                raw.append((tp, opens))
            else:
                found.append(tp)
                # With */* the body may as well be the bytes themselves.
                sure = sure and _is_json(media.lower())
        if raw:
            if found or len({tp.code for tp, _ in raw}) > 1:
                self.notes.add("results that do not fit together", operation.place)
            if not found:
                tp, opens = raw[0]
                return replace(tp, null=empty and not opens), opens
        if found:
            joined = self.models.join_results(found, f"{base}Result")
            joined = replace(joined, null=joined.null or empty)
            if not sure:
                return joined, False
            if joined.code == "bytes" or (joined.code == "str" and joined.null):
                joined = replace(joined, code=f"Json[{joined.code}]")
            return joined, False
        if moved and not empty:
            return Type("bytes", "raw"), False
        return nothing, False

    def _content(
        self, content: Json, hint: str, operation: Operation
    ) -> tuple[Type, bool, str]:
        """Return the type of a body, whether it is a stream, and the media type."""
        media = min(content, key=_media_rank)
        bare = media.split(";")[0].strip().lower()
        item = content[media].get("itemSchema")
        schema = content[media].get("schema")
        where = operation.place
        if _is_events(media):
            data = self._event_data(content[media], f"{hint}Event", operation)
            self.models.library.add("Event")
            return Type(f"Stream[Event[{data}]]", "raw"), True, media
        if any(word in bare for word in _LINES):
            tp = self.models.type(
                schema if item is None else item, f"{hint}Item", RECEIVED, where=where
            )
            code = tp.optional
            if tp.code in ("str", "bytes"):
                code = f"Json[{code}]"
            return Type(f"Stream[{code}]", "raw"), True, media
        if _is_json(bare) or ("*" in bare and _says_something(schema)):
            target, _ = self.definition.follow(schema, where)
            if target.get("format") != "binary":
                tp = self.models.type(schema, hint, RECEIVED, where=where)
                return tp, False, media
        if "xml" in bare:
            self.notes.add("result in XML, now bytes", where)
        elif bare.startswith("text/"):
            return Type("str", "raw"), False, media
        return Type("bytes", "raw"), False, media

    def _event_data(self, content: Json, hint: str, operation: Operation) -> str:
        """Return the code for the data of server-sent events.

        Some definitions describe the data, and others an object with ``event`` and
        ``data``. The data ``[DONE]`` only ends the stream, so it is not in the type.
        """
        where = operation.place
        item = content.get("itemSchema")
        schema = content.get("schema") if item is None else item
        if not _says_something(schema):
            return "str"
        variants = self._alternatives(schema)
        entire = operation.settings.events != "data"
        open_variants = [v for v in variants if not _is_done(v[1], entire)]
        envelope = operation.settings.events == "envelope" or item is not None
        if operation.settings.events is None and item is None:
            envelope = bool(open_variants) and all(
                self._is_envelope(data) for _, data in open_variants
            )
            if envelope:
                what = "events described as a whole, of which only the data is read"
                self.notes.add(what, where)
        elif operation.settings.events == "data":
            envelope = False
        found: list[Any] = []
        texts: set[bool] = set()
        for raw, _ in open_variants:
            data = raw
            if envelope:
                data = self.models.shape(raw).flat().properties.get("data", {})
            target, _ = self.definition.follow(data)
            if _is_done(target, False):
                continue
            if "json" in str(target.get("contentMediaType", "")):
                data = target.get("contentSchema", {})
                texts.add(False)
            else:
                texts.add(_is_text(target))
            if data not in found:
                found.append(data)
        if not found or True in texts:
            if False in texts:
                self.notes.add("events with text and with JSON, now text", where)
            return "str"
        if len(found) == 1:
            whole = found[0]
        elif [raw for raw, _ in variants] == found:
            whole = schema
        else:
            whole = {"oneOf": found}
        tp = self.models.type(whole, hint, RECEIVED, where=where)
        if tp.code in ("str", "bytes"):
            return f"Json[{tp.optional}]"
        return tp.optional

    def _alternatives(
        self, schema: Any, seen: tuple[str, ...] = ()
    ) -> list[tuple[Any, Json]]:
        """Return the members of a union and of the unions in it, with their targets."""
        target, ref = self.definition.follow(schema)
        if ref in seen or target.keys() & {"properties", "allOf"}:
            return [(schema, target)]
        parts = [p for w in ("oneOf", "anyOf") for p in _list(target, w)]
        if not parts:
            return [(schema, target)]
        seen = (*seen, ref) if ref else seen
        return [found for part in parts for found in self._alternatives(part, seen)]

    def _is_envelope(self, schema: Json) -> bool:
        """Tell whether a schema describes an event, and not only its data."""
        properties = self.models.shape(schema).flat().properties
        if "data" not in properties or not properties.keys() & {"event", "id"}:
            return False
        if properties.keys() <= {"event", "data", "id", "retry", "comment"}:
            return True
        kind, _ = self.definition.follow(properties.get("event"))
        return "const" in kind or len(_list(kind, "enum", str)) == 1

    # -- errors --------------------------------------------------------------

    def _errors(self, operation: Operation, base: str) -> dict[Any, str]:
        """Return the models for the bodies of error statuses."""
        found: dict[Any, str] = {}
        responses = operation.data.get("responses")
        responses = responses if isinstance(responses, dict) else {}
        normal = any(status[0] in "23" for status in responses if status)
        for status, raw in responses.items():
            key: Any = status.upper() if status != "default" else status
            if re.fullmatch(r"[45]\d\d", status):
                key = int(status)
            elif key not in ("4XX", "5XX") and not (status == "default" and normal):
                continue
            response, ref = self.definition.follow(raw, operation.place)
            content = response.get("content")
            content = content if isinstance(content, dict) else {}
            medias = [media.split(";")[0].strip().lower() for media in content]
            if medias and not any(map(_is_json, medias)):
                if any(not m.startswith("text/") or "xml" in m for m in medias):
                    # Plain text needs no model. Anything else has no type.
                    self.notes.add(
                        "error body that is not JSON, only in error.response",
                        f"{operation.place} {status}",
                    )
            for media, body in content.items():
                if not _is_json(media.lower()) or not isinstance(body, dict):
                    continue
                hint = pascal(ref.rpartition("/")[2]) if ref else (
                    f"{base}Error{str(status).capitalize()}"
                )  # fmt: skip
                tp = self.models.type(body.get("schema"), hint, RECEIVED)
                if tp != ANY:
                    found[key] = tp.optional
                break
        return found

    def _share_errors(self, services: list[ServiceClass]) -> dict[Any, str]:
        """Move the most common model of each status to the client."""
        counts: dict[Any, Counter[str]] = {}
        endpoints = [e for s in services for e in s.endpoints]
        for endpoint in endpoints:
            for key, code in endpoint.errors.items():
                counts.setdefault(key, Counter())[code] += 1
        shared = {}
        for key in sorted(counts, key=str):
            code, number = counts[key].most_common(1)[0]
            if number > 1:
                shared[key] = code
        shared = _shorten_errors(shared)
        for endpoint in endpoints:
            own = endpoint.errors
            probes = {k if isinstance(k, int) else {"4XX": 499, "5XX": 599}.get(k, 399)
                      for k in {*own, *shared}}  # fmt: skip
            wrong = {
                key
                for key in own
                for status in probes
                if error_model(own, status) == own[key]
                and error_model(shared, status) != own[key]
            }
            if wrong & {"default", "4XX", "5XX"}:
                # It would hide what the client says about single statuses.
                wrong = set(own)
            kept = {key: own[key] for key in own if key in wrong}
            # A "default" would also hide what the client says about other statuses.
            alone = len(kept) == len(own) and shared.keys() <= own.keys()
            endpoint.errors = _shorten_errors(kept) if alone else kept
        return shared


def _shorten_errors(models: dict[Any, str]) -> dict[Any, str]:
    """Use ``"default"`` if all the statuses have the same model.

    The statuses that a definition leaves out look the same in practice, and a body
    that does not fit gives ``None``.
    """
    if len(models) > 1 and len(set(models.values())) == 1:
        return {"default": next(iter(models.values()))}
    return models


def _media_rank(media: str) -> tuple[int, int]:
    """Return a number that is lower for media types that are easier to use."""
    bare = media.split(";")[0].strip().lower()
    if any(word in bare for word in _LINES):
        rank = 4
    elif bare == "application/json":
        rank = 0
    elif _is_json(bare):
        rank = 1
    elif bare == "multipart/form-data":
        rank = 2
    elif bare == "application/x-www-form-urlencoded":
        rank = 3
    elif bare == "text/event-stream":
        rank = 5
    elif "xml" in bare:
        rank = 9
    elif bare.startswith("text/"):
        rank = 6
    else:
        rank = 7
    return rank, 0


def _is_events(media: str) -> bool:
    """Tell whether a media type is the one of server-sent events."""
    return media.split(";")[0].strip().lower() == "text/event-stream"


def _is_form(media: str) -> bool:
    """Tell whether a media type is the one of a form."""
    bare = media.split(";")[0].strip()
    return bare in ("multipart/form-data", "application/x-www-form-urlencoded")


def _is_done(schema: Any, whole: bool = True) -> bool:
    """Tell whether a schema only describes the end of a stream.

    Args:
        schema: The schema of the data, or of a whole event.
        whole: Whether it may describe a whole event, whose ``data`` counts.
    """
    if not isinstance(schema, dict):
        return False
    fields = schema.get("properties")
    if (
        whole
        and isinstance(fields, dict)
        and isinstance(fields.get("data"), dict)
        and fields.keys() <= {"event", "data", "id", "retry"}
    ):
        schema = fields["data"]
    return bool(schema.get("const") == "[DONE]" or schema.get("enum") == ["[DONE]"])


def _is_text(schema: Json) -> bool:
    """Tell whether the data of an event is a plain text."""
    kind = schema.get("type")
    kinds = [k for k in kind if k != "null"] if isinstance(kind, list) else [kind]
    return kinds == ["string"] and "json" not in str(schema.get("contentMediaType", ""))


def _share_pages(services: list[ServiceClass]) -> dict[str, str]:
    """Give a name to each way to link pages that several endpoints have."""
    options = [e.options for s in services for e in s.endpoints]
    counts = Counter(o["pagination"] for o in options if "pagination" in o)
    shared = [code for code, count in counts.most_common() if count > 1]
    names = {
        code: "_PAGES" if not number else f"_PAGES_{number + 1}"
        for number, code in enumerate(shared)
    }
    for found in options:
        if found.get("pagination") in names:
            found["pagination"] = names[found["pagination"]]
    return {name: code for code, name in names.items()}


def _booleans(schema: Any) -> Optional[set[bool]]:
    """Return the booleans that a schema allows, or ``None`` if it does not say."""
    if not isinstance(schema, dict):
        return None
    kind = schema.get("type")
    values = schema.get("enum", [schema["const"]] if "const" in schema else None)
    if isinstance(values, list):
        return {value for value in values if isinstance(value, bool)}
    if kind == "boolean" or (isinstance(kind, list) and "boolean" in kind):
        return {True, False}
    return None


def _is_json(media: str) -> bool:
    """Tell whether a media type is JSON."""
    bare = media.split(";")[0].strip()
    return bare.endswith(("/json", "+json")) or bare == "text/json"


def _is_inline(schema: Json) -> bool:
    """Tell whether a body is a plain object that has no name."""
    if not isinstance(schema.get("properties"), dict) or not schema["properties"]:
        return False
    if isinstance(schema.get("additionalProperties"), dict):
        if schema["additionalProperties"]:
            return False
    if schema.get("nullable") is True or "$ref" in schema or "allOf" in schema:
        return False
    return not any(
        _says_something(part) and part.keys() & {"properties", "$ref"}
        for word in ("oneOf", "anyOf")
        for part in _list(schema, word)
    )


def _common_path(paths: list[str]) -> str:
    """Return the start that all the paths of a service share."""
    fixed = [re.split(r"/(?=[^/]*\{)", path)[0].split("/") for path in paths]
    common: list[str] = []
    for column in zip(*fixed, strict=False):
        if len(set(column)) > 1:
            break
        common.append(column[0])
    prefix = "/".join(common)
    return "" if prefix == "/" else prefix.rstrip("/")


# -- output -------------------------------------------------------------------


def _models_code(errors: dict[Any, str]) -> str:
    """Write a dictionary of error models."""
    return "{" + ", ".join(f"{literal(k)}: {v}" for k, v in errors.items()) + "}"


def _async_result(code: str) -> str:
    """Return the result type for the asynchronous form."""
    return f"Async{code}"


def _render_endpoint(endpoint: Endpoint, is_async: bool) -> str:
    """Write one endpoint."""
    verb = endpoint.operation.verb
    arguments = [literal(endpoint.path)] if endpoint.path else []
    if verb in _DECORATORS:
        decorator = verb.upper()
    else:
        decorator = "HTTP"
        arguments = [
            literal(verb.upper() if verb in VERBS else verb),
            literal(endpoint.path),
        ]
    arguments += [f"{key}={code}" for key, code in endpoint.options.items()]
    if endpoint.errors:
        arguments.append(f"error_models={_models_code(endpoint.errors)}")
    names = ["self"]
    star = False
    for parameter in endpoint.parameters:
        if not parameter.positional and not star:
            names.append("*")
            star = True
        default = f" = {parameter.default}" if parameter.default else ""
        names.append(f"{parameter.name}: {parameter.code}{default}")
    word, result = "def", endpoint.result
    if is_async:
        word = "def" if endpoint.opens else "async def"
        result = _async_result(result) if endpoint.opens else result
    lines = [
        wrap(f"@{decorator}({', '.join(arguments)})", 4),
        wrap(f"{word} {endpoint.name}({', '.join(names)}) -> {result}:", 4),
    ]
    return "\n".join(lines) + "\n" + endpoint.doc + "        ...\n"


def render_client(api: Api, camel: bool, best: bool, is_async: bool) -> str:
    """Write the services and the client of one form.

    Args:
        api: The client.
        camel: Whether names in JSON are written like ``photoUrls``.
        best: Whether the converter needs ``unions="best"``.
        is_async: Whether to write the asynchronous form.
    """
    prefix = "Async" if is_async else ""
    parts = []
    if api.pages:
        lines = [wrap(f"{name} = {code}") for name, code in api.pages.items()]
        parts.append("\n".join(lines) + "\n")
    for service in api.services:
        path = f", path={literal(service.path)}" if service.path else ""
        head = wrap(f"class {prefix}{service.name}({prefix}Service{path}):")
        doc = docstring(service.about or f"The service ``{service.attribute}``.", 4)
        body = "\n".join(_render_endpoint(e, is_async) for e in service.endpoints)
        parts.append(f"{head}\n{doc}\n{body}")
    name = f"{prefix}{api.name}"
    login = ""
    if api.login:
        address = "" if api.base_url else '"https://...", '
        login = "Credentials::\n\n" + "\n".join(
            f"    {name}({address}auth={code})" for code in api.login
        )
    lines = []
    if api.base_url:
        lines.append(f"base_url = {literal(api.base_url)}")
    converter = ["field_name=camel_case"] if camel else []
    converter += ['unions="best"'] if best else []
    if converter:
        lines.append(f"converter = Converter({', '.join(converter)})")
    if api.errors:
        lines.append(f"error_models = {_models_code(api.errors)}")
    lines += [f"{s.attribute} = service({prefix}{s.name})" for s in api.services]
    title = api.title if len(api.title) < 70 else name
    about = "" if api.about.rstrip(".") == title.rstrip(".") else api.about
    doc = docstring(sentence(title), 4, about, code=login)
    body = "\n".join(wrap(line, 4) for line in lines)
    parts.append(f"class {name}({prefix}Client):\n{doc}\n{body}\n")
    return "\n\n".join(parts)


def _share_no_examples(services: list[ServiceClass], notes: Notes) -> None:
    """Drop the examples of endpoints that have one key with another one.

    Two methods for one operation, or two operations whose paths differ only by
    a fixed query, cannot tell a mock which of their examples to give.
    """
    keys = Counter(e.key for s in services for e in s.endpoints)
    for service in services:
        for endpoint in service.endpoints:
            if keys[endpoint.key] > 1 and endpoint.examples:
                endpoint.examples = {}
                what = "examples of endpoints with the same method and path, left out"
                notes.add(what, endpoint.key)


_ABSENT = object()
_EXAMPLE_LIMIT = 64 * 1024
_EXAMPLE_DEPTH = 50


def _depth(data: Any) -> int:
    """Return how deeply JSON data is nested, without recursion."""
    deepest = 0
    stack = [(data, 1)]
    while stack:
        value, level = stack.pop()
        if isinstance(value, dict):
            value = list(value.values())
        if isinstance(value, list):
            deepest = max(deepest, level)
            stack += [(item, level + 1) for item in value]
    return deepest


def _iso(value: Any) -> str:
    """Write a date or a time that YAML made into an object as text."""
    if hasattr(value, "isoformat"):
        return str(value.isoformat())
    raise TypeError(f"{type(value).__name__} has no JSON form")


def render_examples(api: Api) -> str:
    """Write the example responses of all endpoints, or nothing if there are none."""
    entries = []
    for service in api.services:
        for endpoint in service.endpoints:
            if endpoint.examples:
                statuses = [
                    f"        {status}: {_example_code(value, 8, status)},"
                    for status, value in endpoint.examples.items()
                ]
                body = "\n".join(statuses)
                entries.append(f"    {literal(endpoint.key)}: {{\n{body}\n    }},")
    if not entries:
        return ""
    return "EXAMPLES: Dict[str, Dict[int, Any]] = {\n" + "\n".join(entries) + "\n}\n"


def _example_code(value: Any, indent: int, status: int) -> str:
    """Write an example as Python code, one item on each line."""
    if isinstance(value, Text):
        pad = " " * (indent + 4)
        body = "json" if value.json else "content"
        lines = [
            *([f"{pad}{status},"] if status != 200 else []),
            f"{pad}{body}={_data_code(value.data, indent + 4)},",
            f"{pad}headers={{{literal('Content-Type')}: {literal(value.media)}}},",
        ]
        return "MockResponse(\n" + "\n".join(lines) + "\n" + " " * indent + ")"
    return _data_code(value, indent)


def _data_code(value: Any, indent: int) -> str:
    """Write JSON data as Python code, with a trailing comma after each item."""
    pad = " " * (indent + 4)
    end = " " * indent
    if isinstance(value, dict):
        if not value:
            return "{}"
        items = [
            f"{pad}{literal(k)}: {_data_code(v, indent + 4)}," for k, v in value.items()
        ]
        return "{\n" + "\n".join(items) + f"\n{end}}}"
    if isinstance(value, list):
        if not value:
            return "[]"
        items = [f"{pad}{_data_code(v, indent + 4)}," for v in value]
        return "[\n" + "\n".join(items) + f"\n{end}]"
    return literal(value)


def _dict(value: Any) -> dict[str, Any]:
    """Return a value if it is a JSON object, or an empty one."""
    return value if isinstance(value, dict) else {}


def _https(value: Any) -> Optional[str]:
    """Return a complete https URL, or ``None``."""
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or not parts.hostname or "@" in parts.netloc:
        return None
    # The helper refuses a fragment, so the line would not work.
    return None if parts.fragment or port == 0 else value
