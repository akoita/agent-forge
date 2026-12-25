"""Host-side domain-allowlisted HTTP/CONNECT egress proxy for sandboxed runs."""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hmac
import ipaddress
import re
import socket
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from urllib.parse import urlsplit

_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_STRIPPED_PROXY_HEADERS = frozenset(
    {"proxy-connection", "proxy-authorization", "connection", "keep-alive", "te", "upgrade"}
)
_MAX_HEAD_TIMEOUT_S = 10.0
#: Hosts kept for the "blocked" and "allowed" reports; a loop of requests must not
#: fill the host's memory.
_MAX_RECORDED = 10_000
_ADDRESS_TIMEOUT_S = 10.0
"""How long one address of a host may take to accept a connection."""
_DIAL_TIMEOUT_S = 30.0
"""How long reaching a host may take in all, name lookup included."""
_KEEPALIVE = (
    ("TCP_KEEPIDLE", 30),
    ("TCP_KEEPALIVE", 30),
    ("TCP_KEEPINTVL", 10),
    ("TCP_KEEPCNT", 3),
)
"""Probe a silent upstream, so a connection whose other end is gone fails in about a minute."""


class _MalformedRequestError(Exception):
    """A request head that the proxy must refuse with HTTP 400."""


ConnectorFn = Callable[[str, int], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]


def _is_ip_literal(value: str) -> bool:
    candidate = value.strip("[]")
    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        return False
    return True


def _is_valid_dns_name(host: str) -> bool:
    if "." not in host or len(host) > 253:
        return False
    labels = host.split(".")
    if any(not _DNS_LABEL_RE.match(label) for label in labels):
        return False
    return not labels[-1].isdigit()


def validate_egress_domain(raw: str) -> str:
    """Validate and normalize an allowed egress domain or leading-wildcard rule."""
    cleaned = raw.strip().lower().rstrip(".")
    if not cleaned:
        msg = "Allowed egress domain cannot be empty"
        raise ValueError(msg)
    if any(ch.isspace() for ch in cleaned) or any(tok in cleaned for tok in ("://", "/", ":")):
        msg = f"Invalid egress domain '{raw}': pass a hostname without scheme, port, or path"
        raise ValueError(msg)
    if cleaned == "localhost" or _is_ip_literal(cleaned):
        msg = f"Refusing localhost or IP literal in egress allowlist: '{raw}'"
        raise ValueError(msg)

    if "*" in cleaned:
        if not cleaned.startswith("*."):
            msg = f"Wildcard egress domain must start with '*.': '{raw}'"
            raise ValueError(msg)
        suffix = cleaned[2:]
        if "*" in suffix or not _is_valid_dns_name(suffix):
            msg = f"Invalid wildcard egress domain: '{raw}'"
            raise ValueError(msg)
        return cleaned

    if not _is_valid_dns_name(cleaned):
        msg = f"Invalid egress domain: '{raw}'"
        raise ValueError(msg)
    return cleaned


def is_domain_allowed(host: str, allowed_domains: Iterable[str]) -> bool:
    """Return True if *host* matches an exact or ``*.domain`` rule in *allowed_domains*."""
    norm = host.strip().lower().rstrip(".")
    if not norm or norm == "localhost" or _is_ip_literal(norm):
        return False
    for raw_rule in allowed_domains:
        rule = raw_rule.strip().lower().rstrip(".")
        if norm == rule:
            return True
        if rule.startswith("*."):
            suffix = rule[1:]
            if norm.endswith(suffix) and len(norm) > len(suffix):
                return True
    return False


def _is_blocked_ip(ip_str: str) -> bool:
    addr = ipaddress.ip_address(ip_str)
    # ``is_global`` also covers shared address space such as 100.64.0.0/10,
    # where some clouds serve instance metadata (for example 100.100.100.200).
    return (
        not addr.is_global
        or addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


async def _safe_open_connection(
    host: str, port: int
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not infos:
        msg = f"No addresses resolved for host '{host}'"
        raise OSError(msg)

    resolved_ips: list[str] = []
    for _family, _type, _proto, _canon, sockaddr in infos:
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        if _is_blocked_ip(raw_ip):
            msg = f"Refusing non-public upstream IP '{raw_ip}' for '{host}'"
            raise PermissionError(msg)
        if raw_ip not in resolved_ips:
            resolved_ips.append(raw_ip)

    # The first address can be unreachable from here, such as IPv6 without a route.
    failure: OSError | None = None
    for ip in resolved_ips:
        try:
            return await asyncio.wait_for(
                asyncio.open_connection(ip, port), timeout=_ADDRESS_TIMEOUT_S
            )
        except OSError as exc:  # TimeoutError included
            failure = exc
    assert failure is not None  # noqa: S101 - at least one address was tried
    raise failure


def _enable_keepalive(writer: asyncio.StreamWriter) -> None:
    sock = writer.get_extra_info("socket")
    if sock is None:
        return
    with contextlib.suppress(OSError):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        for name, value in _KEEPALIVE:
            option = getattr(socket, name, None)
            if option is not None:
                sock.setsockopt(socket.IPPROTO_TCP, option, value)


def build_proxy_env_vars(proxy_url: str) -> dict[str, str]:
    """Return standard HTTP/HTTPS proxy environment variables for sandboxed processes."""
    return {
        "HTTP_PROXY": proxy_url,
        "HTTPS_PROXY": proxy_url,
        "http_proxy": proxy_url,
        "https_proxy": proxy_url,
        "NO_PROXY": "localhost,127.0.0.1",
        "no_proxy": "localhost,127.0.0.1",
    }


def _parse_connect_target(target: str) -> tuple[str, int] | None:
    if ":" not in target or target.startswith("["):
        return None
    host, port_str = target.rsplit(":", 1)
    if not host or not port_str.isdigit():
        return None
    port = int(port_str)
    if not 1 <= port <= 65535:
        return None
    return host, port


def _parse_http_target(target: str, headers: dict[str, str]) -> tuple[str, int, str] | None:
    if target.startswith(("http://", "https://")):
        parsed = urlsplit(target)
        try:
            explicit_port = parsed.port
        except ValueError:
            return None
        if not parsed.hostname:
            return None
        port = explicit_port or (443 if parsed.scheme.lower() == "https" else 80)
        origin_path = parsed.path or "/"
        if parsed.query:
            origin_path = f"{origin_path}?{parsed.query}"
        return parsed.hostname, port, origin_path

    host_header = headers.get("host", "").strip()
    if not host_header or host_header.startswith("["):
        return None
    if ":" in host_header:
        host, port_str = host_header.rsplit(":", 1)
        if not port_str.isdigit():
            return None
        port = int(port_str)
    else:
        host, port = host_header, 80
    if not host or not 1 <= port <= 65535:
        return None
    return host, port, target or "/"


async def _write_http_error(writer: asyncio.StreamWriter, status: int, reason: str) -> None:
    body = f"{status} {reason}\n".encode()
    payload = (
        f"HTTP/1.1 {status} {reason}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    ).encode() + body
    writer.write(payload)
    await writer.drain()


async def _pipe_stream(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    on_data: Callable[[int], None],
) -> None:
    try:
        while chunk := await reader.read(65536):
            on_data(len(chunk))
            writer.write(chunk)
            await writer.drain()
    except (OSError, ConnectionError, asyncio.CancelledError):
        pass
    finally:
        if writer.can_write_eof():
            with contextlib.suppress(OSError, RuntimeError):
                writer.write_eof()


class EgressProxyServer:
    """Bounded host-side HTTP/CONNECT proxy enforcing an explicit domain allowlist."""

    def __init__(
        self,
        allowed_domains: Sequence[str],
        *,
        bind_host: str = "127.0.0.1",
        advertise_host: str | None = None,
        port: int = 0,
        auth_token: str | None = None,
        connector: ConnectorFn | None = None,
        allow_any_public: bool = False,
        allowed_ports: Iterable[int] = (),
        http_methods: Iterable[str] | None = None,
        listen_socket: socket.socket | None = None,
    ) -> None:
        self._allowed_domains: tuple[str, ...] = ()
        self._allow_any_public = False
        self._allowed_ports: frozenset[int] = frozenset()
        self._http_methods: frozenset[str] | None = None
        self.update_policy(
            allowed_domains,
            allow_any_public=allow_any_public,
            allowed_ports=allowed_ports,
            http_methods=http_methods,
        )
        self._bind_host = bind_host
        self._advertise_host = advertise_host or bind_host
        self._requested_port = port
        self._listen_socket = listen_socket
        self._auth_token = auth_token
        self._connector: ConnectorFn = connector or _safe_open_connection
        self._server: asyncio.Server | None = None
        self._bound_port: int | None = None
        self._client_tasks: set[asyncio.Task[None]] = set()
        self._allowed_requests: deque[str] = deque(maxlen=_MAX_RECORDED)
        self._blocked_requests: deque[str] = deque(maxlen=_MAX_RECORDED)
        self._received_bytes = 0
        self._open_connections = 0
        self._last_data_at: float | None = None

    def update_policy(
        self,
        allowed_domains: Sequence[str],
        *,
        allow_any_public: bool = False,
        allowed_ports: Iterable[int] = (),
        http_methods: Iterable[str] | None = None,
    ) -> None:
        """Replace what the proxy allows; applies to new connections at once.

        Args:
            allowed_domains: Exact hosts or ``*.suffix`` rules.
            allow_any_public: Allow any public host instead of a list. Private,
                loopback, link-local and metadata addresses stay blocked.
            allowed_ports: Destination ports to allow; empty allows any port.
            http_methods: Methods allowed on plain-HTTP requests; ``None``
                allows any. HTTPS tunnels are opaque to the proxy.

        Raises:
            ValueError: If a domain is invalid, or no domain is given without
                ``allow_any_public``.
        """
        domains = tuple(validate_egress_domain(item) for item in allowed_domains)
        if not domains and not allow_any_public:
            msg = "EgressProxyServer requires at least one allowed domain"
            raise ValueError(msg)
        self._allowed_domains = domains
        self._allow_any_public = allow_any_public
        self._allowed_ports = frozenset(int(port) for port in allowed_ports)
        self._http_methods = (
            None if http_methods is None else frozenset(m.upper() for m in http_methods)
        )

    @property
    def bound_port(self) -> int | None:
        """Bound TCP port once started, else ``None``."""
        return self._bound_port

    @property
    def secret_values(self) -> tuple[str, ...]:
        """Credentials sandbox processes see, in every form they may print them.

        The per-run token appears in the proxy URL (``HTTPS_PROXY``, generated
        tool settings) and base64-encoded in ``Proxy-Authorization`` headers.
        """
        if not self._auth_token:
            return ()
        encoded = base64.b64encode(f"af:{self._auth_token}".encode()).decode()
        return (self._auth_token, encoded)

    @property
    def proxy_url(self) -> str:
        """Proxy URL advertised to sandbox processes."""
        if self._bound_port is None:
            msg = "EgressProxyServer has not been started"
            raise RuntimeError(msg)
        if self._auth_token is not None:
            return f"http://af:{self._auth_token}@{self._advertise_host}:{self._bound_port}"
        return f"http://{self._advertise_host}:{self._bound_port}"

    @property
    def allowed_requests(self) -> list[str]:
        """Hostnames permitted by the proxy during its lifetime."""
        return list(self._allowed_requests)

    @property
    def blocked_requests(self) -> list[str]:
        """Hostnames rejected with HTTP 403 by the proxy during its lifetime."""
        return list(self._blocked_requests)

    def activity(self) -> dict[str, float]:
        """Bytes received from hosts, open connections and time since data last moved."""
        found: dict[str, float] = {
            "received_bytes": self._received_bytes,
            "open_connections": self._open_connections,
        }
        if self._last_data_at is not None:
            found["idle_seconds"] = time.monotonic() - self._last_data_at
        return found

    def _on_received(self, count: int) -> None:
        self._received_bytes += count
        self._last_data_at = time.monotonic()

    def _on_sent(self, _count: int) -> None:
        self._last_data_at = time.monotonic()

    @contextlib.asynccontextmanager
    async def _upstream(self, writer: asyncio.StreamWriter) -> AsyncIterator[None]:
        """Count an upstream connection while it is open, and close it at the end."""
        _enable_keepalive(writer)
        self._open_connections += 1
        try:
            yield
        finally:
            self._open_connections -= 1
            writer.close()
            with contextlib.suppress(OSError, RuntimeError):
                await writer.wait_closed()

    async def start(self) -> str:
        """Start listening for proxy connections and return :attr:`proxy_url`."""
        if self._server is not None:
            return self.proxy_url
        if self._listen_socket is not None:
            # A socket made elsewhere, such as inside a sandbox's network namespace.
            self._server = await asyncio.start_server(
                self._handle_client_wrapper, sock=self._listen_socket
            )
        else:
            self._server = await asyncio.start_server(
                self._handle_client_wrapper,
                host=self._bind_host,
                port=self._requested_port,
            )
        sockets = self._server.sockets
        if not sockets:
            await self.stop()
            msg = "Failed to bind egress proxy listening socket"
            raise OSError(msg)
        self._bound_port = int(sockets[0].getsockname()[1])
        return self.proxy_url

    async def stop(self) -> None:
        """Stop accepting connections and tear down active relay tasks."""
        server = self._server
        self._server = None
        self._bound_port = None
        if server is not None:
            server.close()
        tasks = list(self._client_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._client_tasks.clear()
        if server is not None:
            await server.wait_closed()

    async def _handle_client_wrapper(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._client_tasks.add(task)
        try:
            await self._handle_client(reader, writer)
        finally:
            if task is not None:
                self._client_tasks.discard(task)
            writer.close()
            with contextlib.suppress(OSError, RuntimeError):
                await writer.wait_closed()

    def _authorize_request(self, headers: dict[str, str]) -> bool:
        if self._auth_token is None:
            return True
        auth_header = headers.get("proxy-authorization", "").strip()
        scheme, _, token = auth_header.partition(" ")
        if scheme.lower() != "basic" or not token:
            return False
        try:
            decoded = base64.b64decode(token.strip(), validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError, binascii.Error):
            return False
        return hmac.compare_digest(decoded, f"af:{self._auth_token}")

    @staticmethod
    async def _read_http_head(
        reader: asyncio.StreamReader,
    ) -> tuple[str, str, str, list[tuple[str, str]], dict[str, str]] | None:
        """Read and parse one request head.

        Returns ``None`` when the client sent no complete head in time.

        Raises:
            _MalformedRequestError: If the head breaks the RFC 9112 framing
                rules that a proxy must enforce.
        """
        try:
            raw_head = await asyncio.wait_for(
                reader.readuntil(b"\r\n\r\n"),
                timeout=_MAX_HEAD_TIMEOUT_S,
            )
        except (TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            return None

        text = raw_head[:-4].decode("latin-1", errors="replace")
        lines = text.split("\r\n")
        # A bare CR or LF would let a client hide a second header line from
        # this proxy that a lenient upstream still reads (RFC 9112 section 2.2).
        if any("\r" in line or "\n" in line for line in lines):
            raise _MalformedRequestError
        parts = lines[0].split(" ")
        if len(parts) != 3:
            raise _MalformedRequestError
        method, target, version = parts[0].upper(), parts[1], parts[2]
        raw_headers: list[tuple[str, str]] = []
        headers_map: dict[str, str] = {}
        host_count = length_count = 0
        for line in lines[1:]:
            name, sep, value = line.partition(":")
            # Folded lines and spaces before the colon must be rejected
            # (RFC 9112 sections 5.1 and 5.2).
            if not sep or not name or name != name.strip() or line[0] in " \t":
                raise _MalformedRequestError
            lower = name.lower()
            if lower == "host":
                host_count += 1
            length_count += lower == "content-length"
            raw_headers.append((name, value.strip()))
            headers_map[lower] = value.strip()
        # More than one Host header must be rejected (RFC 9112 section 3.2), and two
        # lengths could be read differently upstream (section 6.3).
        if host_count > 1 or length_count > 1:
            raise _MalformedRequestError
        return method, target, version, raw_headers, headers_map

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            parsed = await self._read_http_head(reader)
        except _MalformedRequestError:
            await _write_http_error(writer, 400, "Bad Request")
            return
        if parsed is None:
            return
        method, target, version, raw_headers, headers_map = parsed

        if not self._authorize_request(headers_map):
            writer.write(
                b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                b'Proxy-Authenticate: Basic realm="agent-forge"\r\n'
                b"Content-Length: 0\r\nConnection: close\r\n\r\n"
            )
            await writer.drain()
            return

        if method == "CONNECT":
            await self._handle_connect(target, reader, writer)
        elif method in _HTTP_METHODS:
            await self._handle_http_forward(
                method, target, version, raw_headers, headers_map, reader, writer
            )
        else:
            await _write_http_error(writer, 405, "Method Not Allowed")

    async def _dial_allowed(
        self, host: str, port: int, writer: asyncio.StreamWriter
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter] | None:
        if not self._host_allowed(host) or (
            self._allowed_ports and port not in self._allowed_ports
        ):
            self._blocked_requests.append(host)
            await _write_http_error(writer, 403, "Forbidden")
            return None
        try:
            conn = await asyncio.wait_for(self._connector(host, port), timeout=_DIAL_TIMEOUT_S)
        except PermissionError:
            self._blocked_requests.append(host)
            await _write_http_error(writer, 403, "Forbidden")
            return None
        except TimeoutError:
            await _write_http_error(writer, 504, "Gateway Timeout")
            return None
        except OSError:
            await _write_http_error(writer, 502, "Bad Gateway")
            return None
        self._allowed_requests.append(host)
        return conn

    def _host_allowed(self, host: str) -> bool:
        if self._allow_any_public:
            norm = host.strip().lower().rstrip(".")
            # IP literals and localhost are refused here; resolved addresses are
            # checked against private ranges when dialing.
            return bool(norm) and norm != "localhost" and not _is_ip_literal(norm)
        return is_domain_allowed(host, self._allowed_domains)

    async def _handle_connect(
        self,
        target: str,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        parsed_target = _parse_connect_target(target)
        if parsed_target is None:
            await _write_http_error(writer, 400, "Bad Request")
            return
        host, port = parsed_target
        upstream = await self._dial_allowed(host, port, writer)
        if upstream is None:
            return

        up_reader, up_writer = upstream
        async with self._upstream(up_writer):
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            await asyncio.gather(
                _pipe_stream(reader, up_writer, self._on_sent),
                _pipe_stream(up_reader, writer, self._on_received),
                return_exceptions=True,
            )

    async def _forward_body(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, length: int
    ) -> None:
        """Pass on *length* bytes in pieces, so a large body never sits in host memory."""
        await writer.drain()
        while length > 0:
            chunk = await reader.read(min(length, 65536))
            if not chunk:
                raise asyncio.IncompleteReadError(b"", length)
            length -= len(chunk)
            self._on_sent(len(chunk))
            writer.write(chunk)
            await writer.drain()

    async def _handle_http_forward(
        self,
        method: str,
        target: str,
        version: str,
        raw_headers: list[tuple[str, str]],
        headers_map: dict[str, str],
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        parsed_target = _parse_http_target(target, headers_map)
        if parsed_target is None:
            await _write_http_error(writer, 400, "Bad Request")
            return
        host, port, origin_path = parsed_target
        # The proxy reads a request body only by Content-Length. A chunked body
        # would hang the request, and a body framed both ways can be read
        # differently upstream, so refuse it before dialing.
        if "transfer-encoding" in headers_map:
            await _write_http_error(writer, 411, "Length Required")
            return
        raw_len = headers_map.get("content-length", "0")
        if not re.fullmatch(r"[0-9]{1,18}", raw_len):
            await _write_http_error(writer, 400, "Bad Request")
            return
        if self._http_methods is not None and method.upper() not in self._http_methods:
            self._blocked_requests.append(host)
            await _write_http_error(writer, 403, "Forbidden")
            return
        upstream = await self._dial_allowed(host, port, writer)
        if upstream is None:
            return

        up_reader, up_writer = upstream
        async with self._upstream(up_writer):
            with contextlib.suppress(asyncio.IncompleteReadError, OSError):
                # Send the Host the allowlist checked, never the client's own: for an
                # absolute-form target a proxy must replace it (RFC 9112 section
                # 3.2.2), or a shared CDN could route the request to another site.
                header_lines = [
                    f"{method} {origin_path} {version}",
                    f"Host: {host}:{port}" if port not in (80, 443) else f"Host: {host}",
                ]
                for name, value in raw_headers:
                    lower = name.lower()
                    if lower in _STRIPPED_PROXY_HEADERS or lower == "host":
                        continue
                    header_lines.append(f"{name}: {value}")
                header_lines.append("Connection: close")
                head_bytes = ("\r\n".join(header_lines) + "\r\n\r\n").encode("latin-1")

                up_writer.write(head_bytes)
                await self._forward_body(reader, up_writer, int(raw_len))
                await _pipe_stream(up_reader, writer, self._on_received)
