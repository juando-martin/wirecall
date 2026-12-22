# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""`HttpxTransport` on real connections, with a server that can misbehave."""

import gzip
import io
import logging
import ssl
import threading
from typing import Iterator

import httpx2
import pytest
import trustme

from wirecall import (
    GET,
    HTTP,
    POST,
    ApiKeyAuth,
    Body,
    ByteStream,
    Client,
    ConnectError,
    DeadlineExceeded,
    DecodeError,
    File,
    Form,
    HttpxTransport,
    Lines,
    PoolTimeout,
    Request,
    RequestTimeout,
    Retry,
    Stream,
    TextStream,
    TransportError,
)
from wirecall.testing import ScriptServer, reply


class Api(Client):
    timeout = (2, 2)

    @GET("/tail")
    def tail(self) -> Lines: ...

    @GET("/chunks", chunk_size=4)
    def chunks(self) -> Stream[bytes]: ...

    @GET("/text", chunk_size=1)
    def text_chunks(self) -> Stream[str]: ...

    @GET("/file")
    def file(self) -> ByteStream: ...

    @GET("/text-file")
    def text_file(self) -> TextStream: ...

    @GET("/bytes")
    def get(self) -> bytes: ...

    @POST("/up")
    def up(self, data: Body[Iterator[bytes]]) -> None: ...

    @POST("/file")
    def send_file(self, title: Form[str], file: File[io.BytesIO]) -> None: ...

    @HTTP("purge", "/x")
    def purge(self) -> None: ...


HEAD = b"HTTP/1.1 200 OK\r\n"


def chunked(conn, *pieces):
    for piece in pieces:
        conn.sendall(b"%x\r\n%s\r\n" % (len(piece), piece))


def test_lines_arrive_promptly():
    got_first = threading.Event()

    def stalls(conn):
        conn.sendall(HEAD + b"Content-Length: 8\r\n\r\none\n")
        got_first.wait(3)
        conn.sendall(b"two\n")

    with ScriptServer(stalls) as server, Api(server.url) as api, api.tail() as lines:
        assert next(lines) == "one"
        got_first.set()
        assert next(lines) == "two"
        assert list(lines) == []


def test_bytes_arrive_promptly_and_in_small_pieces():
    got_first = threading.Event()

    def handler(conn):
        conn.sendall(HEAD + b"Transfer-Encoding: chunked\r\n\r\n")
        chunked(conn, b"abcdef")
        got_first.wait(3)
        chunked(conn, b"gh", b"")

    with (
        ScriptServer(handler) as server,
        Api(server.url) as api,
        api.chunks() as pieces,
    ):
        assert next(pieces) == b"abcd"
        assert next(pieces) == b"ef"
        got_first.set()
        assert list(pieces) == [b"gh"]


def test_broken_stream_raises_after_the_complete_lines():
    def handler(conn):
        conn.sendall(HEAD + b"Content-Length: 100\r\n\r\none\npart")

    with ScriptServer(handler) as server, Api(server.url) as api:
        lines = api.tail()
        assert next(lines) == "one"
        with pytest.raises(TransportError):
            next(lines)


def test_broken_chunked_body():
    def handler(conn):
        conn.sendall(HEAD + b"Transfer-Encoding: chunked\r\n\r\n")
        chunked(conn, b"abc")

    with (
        ScriptServer(handler) as server,
        Api(server.url) as api,
        pytest.raises(TransportError),
    ):
        api.get()


def test_characters_are_not_split():
    with ScriptServer(reply("añ€😀".encode())) as server, Api(server.url) as api:
        with api.text_chunks() as pieces:
            assert list(pieces) == ["a", "ñ", "€", "😀"]


def test_gzip_is_decoded_in_streams():
    def handler(conn):
        body = gzip.compress(b"one\ntwo\n" * 100)
        conn.sendall(
            HEAD
            + (
                b"Connection: close\r\nContent-Encoding: gzip\r\n"
                b"Content-Length: %d\r\n\r\n"
            )
            % len(body)
            + body
        )

    with ScriptServer(handler) as server, Api(server.url) as api:
        with api.tail() as lines:
            assert sum(1 for _ in lines) == 200
        with api.file() as file:
            assert file.readline() == b"one\n"
            assert len(file.read()) == 796
        assert b"accept-encoding: gzip" in server.requests[0].lower()


def test_bad_gzip_is_a_decode_error():
    with (
        ScriptServer(reply(b"not gzip", headers=["Content-Encoding: gzip"])) as server,
        Api(server.url) as api,
    ):
        with pytest.raises(DecodeError):
            api.get()


def test_text_file_keeps_endings():
    body = "uno\r\nd\ros\u2028x\n".encode("latin-1", "replace")
    with ScriptServer(
        reply(body, headers=["Content-Type: text/plain; charset=latin-1"])
    ) as server:
        with Api(server.url) as api, api.text_file() as file:
            assert list(file) == ["uno\r\n", "d\ros?x\n"]


def test_read_timeout():
    release = threading.Event()
    with (
        ScriptServer(lambda conn: release.wait(3)) as server,
        Api(server.url, timeout=0.1) as api,
    ):
        with pytest.raises(RequestTimeout) as caught:
            api.get()
        release.set()
    assert not isinstance(caught.value, ConnectError)


def test_deadline_stops_a_server_that_drips():
    stop = threading.Event()

    def drips(conn):
        conn.sendall(HEAD + b"Content-Length: 1000\r\n\r\n")
        while not stop.wait(0.02):
            conn.sendall(b"x")

    with ScriptServer(drips) as server, Api(server.url, deadline=0.3) as api:
        with pytest.raises(DeadlineExceeded):
            api.get()
        stop.set()


def test_stream_outlives_the_deadline():
    go = threading.Event()

    def handler(conn):
        conn.sendall(HEAD + b"Content-Length: 8\r\n\r\none\n")
        go.wait(3)
        conn.sendall(b"two\n")

    with (
        ScriptServer(handler) as server,
        Api(server.url, deadline=0.3) as api,
        api.tail() as lines,
    ):
        assert next(lines) == "one"
        threading.Timer(0.5, go.set).start()
        assert next(lines) == "two"


def test_connection_refused():
    server = ScriptServer(reply())
    url = server.url
    server._socket.close()
    with Api(url) as api, pytest.raises(ConnectError):
        api.get()


def test_iterator_is_sent_in_chunks():
    with ScriptServer(reply()) as server, Api(server.url) as api:
        api.up(piece for piece in [b"abc", b"de"])
        head, _, body = server.requests[0].partition(b"\r\n\r\n")
        assert b"transfer-encoding: chunked" in head.lower()
        assert body == b"3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n"


def test_multipart_has_a_length_and_starts_at_the_offset():
    file = io.BytesIO(b"skipped|content")
    file.seek(8)
    with ScriptServer(reply()) as server, Api(server.url) as api:
        api.send_file("a title", file)
        head, _, body = server.requests[0].partition(b"\r\n\r\n")
        assert b"Content-Length: %d" % len(body) in head
        assert (
            b"a title" in body
            and b"\r\n\r\ncontent\r\n" in body
            and b"skipped" not in body
        )
    assert not file.closed


def test_method_is_sent_as_written():
    with ScriptServer(reply()) as server, Api(server.url) as api:
        api.purge()
        assert server.requests[0].startswith(b"purge /x HTTP/1.1")


def test_backend_logs_hold_no_secrets(caplog):
    caplog.set_level(logging.DEBUG)
    auth = ApiKeyAuth("api_key", "S3CRET", location="query")
    with (
        ScriptServer(reply(b"ok", headers=["Set-Cookie: sid=S3CRET"])) as server,
        Api(server.url, auth=auth) as api,
    ):
        api.get()
        with api.tail() as lines:
            list(lines)
        assert b"api_key=S3CRET" in server.requests[0]
        assert "S3CRET" not in caplog.text
        assert "wirecall" in {r.name for r in caplog.records}
        # Other users of httpx2 in the same program keep their logs.
        httpx2.get(server.url, trust_env=False)
    assert "httpx2" in {r.name for r in caplog.records}


def test_cookies_are_off_by_default():
    with ScriptServer(reply(headers=["Set-Cookie: sid=1"])) as server:
        with Api(server.url) as api:
            api.get(), api.get()
        with HttpxTransport(cookies=True) as transport:
            api = Api(server.url, transport=transport)
            api.get(), api.get()
        sent = [b"cookie: sid=1" in request.lower() for request in server.requests]
    assert sent == [False, False, False, True]


def test_pool_timeout_is_not_retried():
    limits = httpx2.Limits(max_connections=1)
    hold = threading.Event()

    def handler(conn):
        conn.sendall(HEAD + b"Content-Length: 4\r\n\r\none\n")
        hold.wait(3)

    with ScriptServer(handler) as server, HttpxTransport(limits=limits) as transport:
        api = Api(
            server.url, transport=transport, timeout=(0.1, 2), retry=Retry(3, backoff=0)
        )
        lines = api.tail()
        with pytest.raises(PoolTimeout, match="streams left open"):
            api.get()
        lines.close()
        hold.set()
        assert len(server.requests) == 1


def test_connection_is_reused_after_a_short_body():
    """Two requests on one connection: the second is answered by the same handler."""

    def handler(conn):
        conn.sendall(HEAD + b"Content-Length: 2\r\n\r\nok")
        conn.recv(65536)
        conn.sendall(HEAD + b"Content-Length: 3\r\n\r\nyes")

    def fail(conn):
        raise AssertionError("a second connection was opened")

    with ScriptServer(handler, fail) as server, Api(server.url) as api:
        assert api.get() == b"ok"
        assert api.get() == b"yes"


def test_tls_and_client_certificate():
    ca = trustme.CA()
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ca.issue_cert("localhost").configure_cert(server_context)
    ca.configure_trust(server_context)
    server_context.verify_mode = ssl.CERT_REQUIRED
    trusting = ssl.create_default_context()
    ca.configure_trust(trusting)
    complete = ssl.create_default_context()
    ca.configure_trust(complete)
    ca.issue_cert("client@example.com").configure_cert(complete)
    with ScriptServer(reply(b"ok"), ssl_context=server_context) as server:
        with HttpxTransport(verify=complete) as transport:
            assert Api(server.url, transport=transport).get() == b"ok"
        with (
            HttpxTransport(verify=trusting) as transport,
            pytest.raises(TransportError),
        ):
            Api(server.url, transport=transport).get()
        with Api(server.url) as api, pytest.raises(ConnectError):
            api.get()


def test_transport_returns_before_the_body():
    release = threading.Event()

    def handler(conn):
        conn.sendall(HEAD + b"Content-Length: 2\r\n\r\n")
        release.wait(3)
        conn.sendall(b"ok")

    with ScriptServer(handler) as server, HttpxTransport() as transport:
        response = transport.send(Request("GET", server.url, timeout=2))
        assert response.status_code == 200
        release.set()
        assert response.content == b"ok"


def test_own_httpx_client_stays_open():
    with (
        httpx2.Client(auth=("user", "pw"), trust_env=False) as client,
        ScriptServer(reply(b"ok")) as server,
    ):
        with HttpxTransport(client=client) as transport:
            Api(server.url, transport=transport).get()
        assert not client.is_closed
        assert b"authorization" not in server.requests[0].lower()
    with pytest.raises(TypeError):
        HttpxTransport(client=client, http2=True)
