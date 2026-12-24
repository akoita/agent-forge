"""Request-framing and upstream-address hardening for the egress proxy."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

from agent_forge.sandbox.egress_proxy import (
    EgressProxyServer,
    _is_blocked_ip,
    _parse_connect_target,
    _parse_http_target,
)


@dataclass
class _Upstream:
    """A stand-in origin that records each request head it receives."""

    heads: list[bytes] = field(default_factory=list)
    dials: list[tuple[str, int]] = field(default_factory=list)


@pytest.fixture
async def proxy_and_upstream() -> AsyncIterator[tuple[EgressProxyServer, _Upstream]]:
    record = _Upstream()

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        record.heads.append(head)
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(_handle, host="127.0.0.1", port=0)
    up_port = int(server.sockets[0].getsockname()[1])

    async def _connector(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        record.dials.append((host, port))
        return await asyncio.open_connection("127.0.0.1", up_port)

    proxy = EgressProxyServer(["pypi.org"], connector=_connector)
    await proxy.start()
    try:
        yield proxy, record
    finally:
        await proxy.stop()
        server.close()
        await server.wait_closed()


async def _send(proxy: EgressProxyServer, raw: bytes) -> bytes:
    assert proxy.bound_port is not None
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.bound_port)
    writer.write(raw)
    await writer.drain()
    response = await asyncio.wait_for(reader.read(), timeout=5)
    writer.close()
    return response


class TestUpstreamHostHeader:
    """The upstream always sees the host the allowlist checked."""

    @pytest.mark.asyncio
    async def test_absolute_form_replaces_client_host_header(
        self, proxy_and_upstream: tuple[EgressProxyServer, _Upstream]
    ) -> None:
        proxy, upstream = proxy_and_upstream
        response = await _send(
            proxy,
            b"GET http://pypi.org/simple HTTP/1.1\r\nHost: evil.example.com\r\nAccept: */*\r\n\r\n",
        )
        assert response.startswith(b"HTTP/1.1 200 OK")
        assert upstream.dials == [("pypi.org", 80)]
        head = upstream.heads[0]
        assert head.startswith(b"GET /simple HTTP/1.1\r\n")
        assert b"Host: pypi.org\r\n" in head
        assert b"evil.example.com" not in head
        assert b"Accept: */*\r\n" in head

    @pytest.mark.asyncio
    async def test_origin_form_keeps_non_default_port_in_host(
        self, proxy_and_upstream: tuple[EgressProxyServer, _Upstream]
    ) -> None:
        proxy, upstream = proxy_and_upstream
        response = await _send(proxy, b"GET /x?y=1 HTTP/1.1\r\nHost: PyPI.org:8080\r\n\r\n")
        assert response.startswith(b"HTTP/1.1 200 OK")
        assert upstream.dials == [("PyPI.org", 8080)]
        assert upstream.heads[0].count(b"Host:") == 1
        assert b"Host: PyPI.org:8080\r\n" in upstream.heads[0]

    @pytest.mark.asyncio
    async def test_proxy_headers_are_stripped(
        self, proxy_and_upstream: tuple[EgressProxyServer, _Upstream]
    ) -> None:
        proxy, upstream = proxy_and_upstream
        await _send(
            proxy,
            b"GET http://pypi.org/ HTTP/1.1\r\nProxy-Connection: keep-alive\r\n"
            b"Keep-Alive: 5\r\nUpgrade: h2c\r\n\r\n",
        )
        head = upstream.heads[0].lower()
        for name in (b"proxy-connection", b"keep-alive", b"upgrade"):
            assert name not in head
        assert b"connection: close\r\n" in head


class TestMalformedRequestsAreRefused:
    """Heads that a lenient upstream could read differently get HTTP 400."""

    @pytest.mark.parametrize(
        "raw",
        [
            # Two Host headers: the allowlist and the upstream could pick different ones.
            b"GET /simple HTTP/1.1\r\nHost: pypi.org\r\nHost: evil.example.com\r\n\r\n",
            # A bare LF hides a second header line from the proxy.
            b"GET http://pypi.org/ HTTP/1.1\r\nX-A: 1\nHost: evil.example.com\r\n\r\n",
            # A bare CR does the same for upstreams that split on CR.
            b"GET http://pypi.org/ HTTP/1.1\r\nX-A: 1\rHost: evil.example.com\r\n\r\n",
            # Folded header line (obs-fold).
            b"GET http://pypi.org/ HTTP/1.1\r\nX-A: 1\r\n Host: evil.example.com\r\n\r\n",
            # Whitespace between a header name and its colon.
            b"GET http://pypi.org/ HTTP/1.1\r\nHost : evil.example.com\r\n\r\n",
            # Header line without a colon.
            b"GET http://pypi.org/ HTTP/1.1\r\nnot-a-header\r\n\r\n",
            # Request line with the wrong number of parts.
            b"GET http://pypi.org/ extra HTTP/1.1\r\n\r\n",
            # Port out of range in an absolute-form target.
            b"GET http://pypi.org:99999/ HTTP/1.1\r\n\r\n",
            # Content-Length that is not a plain number.
            b"POST http://pypi.org/ HTTP/1.1\r\nContent-Length: 1, 1\r\n\r\nx",
            b"POST http://pypi.org/ HTTP/1.1\r\nContent-Length: \xb2\r\n\r\nxx",
            b"POST http://pypi.org/ HTTP/1.1\r\nContent-Length: " + b"9" * 5000 + b"\r\n\r\n",
            # Two lengths, which an upstream may read differently.
            b"POST http://pypi.org/ HTTP/1.1\r\nContent-Length: 0\r\nContent-Length: 1\r\n\r\nx",
        ],
    )
    @pytest.mark.asyncio
    async def test_returns_400_without_dialing(
        self, proxy_and_upstream: tuple[EgressProxyServer, _Upstream], raw: bytes
    ) -> None:
        proxy, upstream = proxy_and_upstream
        response = await _send(proxy, raw)
        assert response.startswith(b"HTTP/1.1 400 Bad Request")
        assert upstream.dials == []

    @pytest.mark.asyncio
    async def test_chunked_body_gets_411_without_dialing(
        self, proxy_and_upstream: tuple[EgressProxyServer, _Upstream]
    ) -> None:
        proxy, upstream = proxy_and_upstream
        response = await _send(
            proxy,
            b"POST http://pypi.org/ HTTP/1.1\r\nTransfer-Encoding: chunked\r\n"
            b"Content-Length: 3\r\n\r\n0\r\n\r\n",
        )
        assert response.startswith(b"HTTP/1.1 411 Length Required")
        assert upstream.dials == []

    @pytest.mark.asyncio
    async def test_content_length_body_is_forwarded(
        self, proxy_and_upstream: tuple[EgressProxyServer, _Upstream]
    ) -> None:
        proxy, upstream = proxy_and_upstream
        response = await _send(
            proxy, b"POST http://pypi.org/up HTTP/1.1\r\nContent-Length: 5\r\n\r\nhello"
        )
        assert response.startswith(b"HTTP/1.1 200 OK")
        assert b"Content-Length: 5\r\n" in upstream.heads[0]

    @pytest.mark.asyncio
    async def test_large_body_is_passed_on_in_pieces(self) -> None:
        size = 300_000
        received = bytearray()
        largest = 0

        class _Recorder:
            """An upstream writer that keeps what it gets."""

            def write(self, data: bytes) -> None:
                nonlocal largest
                largest = max(largest, len(data))
                received.extend(data)

            async def drain(self) -> None:
                return None

        reader = asyncio.StreamReader()
        reader.feed_data(b"x" * size + b"next request")
        proxy = EgressProxyServer(("pypi.org",))
        await proxy._forward_body(reader, _Recorder(), size)  # type: ignore[arg-type]
        assert bytes(received) == b"x" * size
        assert largest <= 65536

    @pytest.mark.asyncio
    async def test_unknown_method_gets_405(
        self, proxy_and_upstream: tuple[EgressProxyServer, _Upstream]
    ) -> None:
        proxy, upstream = proxy_and_upstream
        response = await _send(proxy, b"TRACE http://pypi.org/ HTTP/1.1\r\n\r\n")
        assert response.startswith(b"HTTP/1.1 405 Method Not Allowed")
        assert upstream.dials == []

    @pytest.mark.asyncio
    async def test_bad_connect_target_gets_400(
        self, proxy_and_upstream: tuple[EgressProxyServer, _Upstream]
    ) -> None:
        proxy, upstream = proxy_and_upstream
        response = await _send(proxy, b"CONNECT pypi.org HTTP/1.1\r\n\r\n")
        assert response.startswith(b"HTTP/1.1 400 Bad Request")
        assert upstream.dials == []


class TestPolicyChecks:
    """Port and method rules are enforced before dialing."""

    @pytest.mark.asyncio
    async def test_disallowed_port_and_method_are_forbidden(
        self, proxy_and_upstream: tuple[EgressProxyServer, _Upstream]
    ) -> None:
        proxy, upstream = proxy_and_upstream
        proxy.update_policy(["pypi.org"], allowed_ports=[443], http_methods=["GET"])
        port_response = await _send(proxy, b"CONNECT pypi.org:22 HTTP/1.1\r\n\r\n")
        method_response = await _send(proxy, b"DELETE http://pypi.org/ HTTP/1.1\r\n\r\n")
        assert port_response.startswith(b"HTTP/1.1 403 Forbidden")
        assert method_response.startswith(b"HTTP/1.1 403 Forbidden")
        assert upstream.dials == []
        assert proxy.blocked_requests == ["pypi.org", "pypi.org"]

    @pytest.mark.asyncio
    async def test_any_public_mode_still_refuses_ip_literals_and_localhost(
        self, proxy_and_upstream: tuple[EgressProxyServer, _Upstream]
    ) -> None:
        proxy, upstream = proxy_and_upstream
        proxy.update_policy([], allow_any_public=True)
        for target in (b"127.0.0.1:80", b"localhost:80", b"[::1]:80"):
            response = await _send(proxy, b"CONNECT " + target + b" HTTP/1.1\r\n\r\n")
            assert response.startswith((b"HTTP/1.1 403", b"HTTP/1.1 400")), target
        assert upstream.dials == []

    @pytest.mark.asyncio
    async def test_upstream_dial_errors_map_to_403_and_502(self) -> None:
        async def _refuse(
            _host: str, _port: int
        ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
            raise PermissionError("non-public")

        async def _unreachable(
            _host: str, _port: int
        ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
            raise OSError("unreachable")

        for connector, expected in (
            (_refuse, b"403 Forbidden"),
            (_unreachable, b"502 Bad Gateway"),
        ):
            proxy = EgressProxyServer(["pypi.org"], connector=connector)
            await proxy.start()
            try:
                response = await _send(proxy, b"CONNECT pypi.org:443 HTTP/1.1\r\n\r\n")
            finally:
                await proxy.stop()
            assert expected in response


class TestParsersAndAddressChecks:
    """Pure helpers that decide where the proxy may connect."""

    @pytest.mark.parametrize(
        ("target", "expected"),
        [
            ("pypi.org:443", ("pypi.org", 443)),
            ("pypi.org", None),
            ("[::1]:443", None),
            (":443", None),
            ("pypi.org:https", None),
            ("pypi.org:0", None),
            ("pypi.org:65536", None),
        ],
    )
    def test_parse_connect_target(self, target: str, expected: tuple[str, int] | None) -> None:
        assert _parse_connect_target(target) == expected

    @pytest.mark.parametrize(
        ("target", "headers", "expected"),
        [
            ("https://pypi.org/a?b=1", {}, ("pypi.org", 443, "/a?b=1")),
            ("http://pypi.org", {}, ("pypi.org", 80, "/")),
            ("http://pypi.org:abc/", {}, None),
            ("http:///nohost", {}, None),
            ("/a", {"host": "pypi.org"}, ("pypi.org", 80, "/a")),
            ("/a", {"host": "pypi.org:8443"}, ("pypi.org", 8443, "/a")),
            ("/a", {}, None),
            ("/a", {"host": "[::1]:80"}, None),
            ("/a", {"host": "pypi.org:x"}, None),
            ("/a", {"host": ":80"}, None),
            ("/a", {"host": "pypi.org:70000"}, None),
        ],
    )
    def test_parse_http_target(
        self,
        target: str,
        headers: dict[str, str],
        expected: tuple[str, int, str] | None,
    ) -> None:
        assert _parse_http_target(target, headers) == expected

    @pytest.mark.parametrize(
        "address",
        [
            "127.0.0.1",
            "10.0.0.5",
            "169.254.169.254",
            # Shared address space, where Alibaba Cloud serves instance metadata.
            "100.100.100.200",
            "100.64.0.1",
            "198.18.0.1",
            "0.0.0.0",  # noqa: S104
            "224.0.0.1",
            "::1",
            "fd00:ec2::254",
            "::ffff:127.0.0.1",
            # IPv4 addresses behind NAT64 and 6to4 prefixes.
            "64:ff9b::a9fe:a9fe",
            "64:ff9b::a00:5",
            "2002:7f00:1::1",
        ],
    )
    def test_non_public_addresses_are_blocked(self, address: str) -> None:
        assert _is_blocked_ip(address) is True

    @pytest.mark.parametrize("address", ["8.8.8.8", "151.101.0.223", "2606:4700::1111"])
    def test_public_addresses_are_allowed(self, address: str) -> None:
        assert _is_blocked_ip(address) is False
