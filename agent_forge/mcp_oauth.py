"""OAuth 2.1 for HTTP MCP servers, brokered on the host (#289).

Implements the client side of the MCP ``2026-07-28`` authorization spec:
Protected Resource Metadata (RFC 9728), authorization server metadata with
issuer validation (RFC 8414 / OpenID Connect Discovery), client registration
by pre-registration, Client ID Metadata Documents or Dynamic Client
Registration, PKCE S256, resource indicators (RFC 8707) and ``iss`` validation
of the authorization response (RFC 9207).

Tokens live in ``~/.agent-forge/mcp-oauth.json`` (mode 0600) and are only ever
sent by the host's MCP client to the server they were issued for. They never
enter a sandbox or a child process environment.

Spec: https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import re
import secrets
import time
import webbrowser
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

import httpx

from agent_forge import __version__
from agent_forge import config as _config_mod
from agent_forge.auth import CredentialStore
from agent_forge.tools import mcp_protocol as proto

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from agent_forge.config import MCPServerSettings

OAUTH_FILENAME = "mcp-oauth.json"
_ACCEPT_JSON = {"Accept": "application/json"}
_REFRESH_MARGIN_SECONDS = 60
_PARAM_RE = re.compile(r'([A-Za-z_][A-Za-z0-9_-]*)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^\s,]+))')
_CALLBACK_PAGE = (
    b"<!doctype html><title>agent-forge</title>"
    b"<p>Authorization received. You can close this tab and return to the terminal.</p>"
)


class OAuthError(RuntimeError):
    """The authorization flow cannot continue; the message says why."""


@dataclass
class Discovery:
    """What the client learned about a protected MCP server."""

    resource: str
    issuer: str
    metadata: dict[str, Any]
    challenge_scopes: list[str] = field(default_factory=list)
    supported_scopes: list[str] = field(default_factory=list)


class OAuthStore(CredentialStore):
    """Client registrations keyed by issuer and tokens keyed by resource, 0600 on disk."""

    def __init__(self, path: Path | None = None) -> None:
        super().__init__(path if path is not None else _config_mod.USER_CONFIG_DIR / OAUTH_FILENAME)

    def load(self, key: str) -> dict[str, Any] | None:
        """Return the stored entry for *key*."""
        return self._load_raw().get(key)

    def save(self, key: str, value: dict[str, Any]) -> None:
        """Store *value* under *key*."""
        data = self._load_raw()
        data[key] = value
        self._save_raw(data)

    def remove(self, key: str) -> bool:
        """Delete *key*; return whether it existed."""
        data = self._load_raw()
        if data.pop(key, None) is None:
            return False
        self._save_raw(data)
        return True


def canonical_resource(url: str) -> str:
    """The MCP server's canonical URI: lowercase scheme and host, no fragment or trailing slash."""
    parts = urlsplit(url.strip())
    if not parts.scheme or not parts.netloc:
        msg = f"MCP server URL must be absolute: {url!r}"
        raise OAuthError(msg)
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ""))


def parse_www_authenticate(header: str) -> dict[str, str]:
    """Parameters of a ``Bearer`` challenge (``resource_metadata``, ``scope``, ``error``)."""
    if not header.strip().lower().startswith("bearer"):
        return {}
    return {
        key.lower(): (quoted if quoted else bare).replace('\\"', '"')
        for key, quoted, bare in _PARAM_RE.findall(header[6:])
    }


def protected_resource_urls(server_url: str) -> list[str]:
    """RFC 9728 well-known URLs to try, path-specific first."""
    parts = urlsplit(server_url)
    root = f"{parts.scheme}://{parts.netloc}/.well-known/oauth-protected-resource"
    path = parts.path.rstrip("/")
    return [f"{root}{path}", root] if path else [root]


def authorization_server_urls(issuer: str) -> list[str]:
    """RFC 8414 and OpenID Connect discovery URLs, in the order the spec requires."""
    parts = urlsplit(issuer)
    origin = f"{parts.scheme}://{parts.netloc}"
    path = parts.path.rstrip("/")
    if not path:
        return [
            f"{origin}/.well-known/oauth-authorization-server",
            f"{origin}/.well-known/openid-configuration",
        ]
    return [
        f"{origin}/.well-known/oauth-authorization-server{path}",
        f"{origin}/.well-known/openid-configuration{path}",
        f"{origin}{path}/.well-known/openid-configuration",
    ]


async def _get_json(http: httpx.AsyncClient, url: str) -> dict[str, Any] | None:
    try:
        response = await http.get(url, headers={"Accept": "application/json"})
    except httpx.HTTPError:
        return None
    if response.status_code != 200:
        return None
    with contextlib.suppress(ValueError):
        body = response.json()
        return body if isinstance(body, dict) else None
    return None


async def _probe(http: httpx.AsyncClient, server_url: str, token: str = "") -> httpx.Response:
    """Send an MCP ``server/discover`` and return the raw HTTP response."""
    params = {"_meta": proto.request_meta(proto.MODERN_PROTOCOL_VERSION, _client_info())}
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        **proto.standard_headers("server/discover", params, proto.MODERN_PROTOCOL_VERSION),
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    payload = {"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": params}
    return await http.post(server_url, json=payload, headers=headers)


def _client_info() -> dict[str, str]:
    return {"name": "agent-forge", "version": __version__}


async def discover(http: httpx.AsyncClient, server_url: str, token: str = "") -> Discovery:
    """Find the server's authorization server and validate its metadata.

    Raises:
        OAuthError: The server needs no authorization, or its metadata is
            missing or fails validation.
    """
    response = await _probe(http, server_url, token)
    challenge = parse_www_authenticate(response.headers.get("www-authenticate", ""))
    if response.status_code not in {401, 403}:
        msg = f"{server_url} did not ask for authorization (HTTP {response.status_code})"
        raise OAuthError(msg)
    prm = None
    if challenge.get("resource_metadata"):
        prm = await _get_json(http, challenge["resource_metadata"])
    if prm is None:
        for url in protected_resource_urls(server_url):
            prm = await _get_json(http, url)
            if prm is not None:
                break
    if prm is None:
        msg = f"{server_url} publishes no OAuth protected resource metadata"
        raise OAuthError(msg)
    resource = _validated_resource(prm, server_url)
    servers = prm.get("authorization_servers")
    if not isinstance(servers, list) or not servers:
        msg = "protected resource metadata lists no authorization server"
        raise OAuthError(msg)
    issuer = str(servers[0])
    metadata = await _authorization_server_metadata(http, issuer)
    supported = prm.get("scopes_supported")
    return Discovery(
        resource=resource,
        issuer=issuer,
        metadata=metadata,
        challenge_scopes=challenge.get("scope", "").split(),
        supported_scopes=[str(s) for s in supported] if isinstance(supported, list) else [],
    )


def _validated_resource(prm: dict[str, Any], server_url: str) -> str:
    """Use the metadata's ``resource`` only if it covers this server (same origin, path prefix)."""
    canonical = canonical_resource(server_url)
    declared = prm.get("resource")
    if not isinstance(declared, str) or not declared:
        return canonical
    resource = canonical_resource(declared)
    same_origin = urlsplit(resource).netloc == urlsplit(canonical).netloc
    if not same_origin or not (canonical + "/").startswith(resource.rstrip("/") + "/"):
        msg = f"protected resource metadata names {resource}, which does not cover {canonical}"
        raise OAuthError(msg)
    return resource


async def _authorization_server_metadata(http: httpx.AsyncClient, issuer: str) -> dict[str, Any]:
    for url in authorization_server_urls(issuer):
        metadata = await _get_json(http, url)
        if metadata is None:
            continue
        if metadata.get("issuer") != issuer:
            msg = f"authorization server metadata at {url} names issuer {metadata.get('issuer')!r}"
            raise OAuthError(msg)
        methods = metadata.get("code_challenge_methods_supported")
        if not isinstance(methods, list) or "S256" not in methods:
            msg = f"authorization server {issuer} does not advertise PKCE S256; refusing"
            raise OAuthError(msg)
        for endpoint in ("authorization_endpoint", "token_endpoint"):
            if not isinstance(metadata.get(endpoint), str):
                msg = f"authorization server {issuer} metadata lacks {endpoint}"
                raise OAuthError(msg)
        return metadata
    msg = f"no authorization server metadata found for {issuer}"
    raise OAuthError(msg)


async def register_client(
    http: httpx.AsyncClient,
    found: Discovery,
    settings: MCPServerSettings,
    redirect_uri: str,
    *,
    client_metadata_url: str = "",
    store: OAuthStore,
) -> dict[str, Any]:
    """Pick a client id: pre-registered, Client ID Metadata Document, then DCR.

    Registrations are keyed by issuer and never reused with another
    authorization server.
    """
    if settings.oauth_client_id:
        if settings.oauth_issuer and settings.oauth_issuer != found.issuer:
            msg = (
                f"oauth_client_id is registered with {settings.oauth_issuer}, but the server now "
                f"uses {found.issuer}; register a client there and update the config"
            )
            raise OAuthError(msg)
        return {"client_id": settings.oauth_client_id, "kind": "pre-registered"}
    if client_metadata_url and found.metadata.get("client_id_metadata_document_supported"):
        return {"client_id": client_metadata_url, "kind": "metadata-document"}
    key = f"client:{found.issuer}"
    stored = store.load(key)
    if stored and redirect_uri in stored.get("redirect_uris", []):
        return stored
    endpoint = found.metadata.get("registration_endpoint")
    if not isinstance(endpoint, str):
        msg = (
            f"{found.issuer} offers no client registration this client can use; "
            "register a client there and set oauth_client_id for this server"
        )
        raise OAuthError(msg)
    body = {
        "client_name": "agent-forge",
        "redirect_uris": [redirect_uri],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "application_type": "native",
    }
    response = await http.post(endpoint, json=body)
    if response.status_code not in {200, 201}:
        msg = f"client registration at {endpoint} failed (HTTP {response.status_code})"
        raise OAuthError(msg)
    client = response.json()
    record = {
        "client_id": str(client["client_id"]),
        "client_secret": str(client.get("client_secret") or ""),
        "redirect_uris": [redirect_uri],
        "issuer": found.issuer,
        "kind": "dynamic",
    }
    store.save(key, record)
    return record


def pkce_pair() -> tuple[str, str]:
    """A PKCE code verifier and its S256 challenge."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def choose_scopes(found: Discovery, previous: list[str], extra: list[str]) -> list[str]:
    """Challenge scopes, else the server's ``scopes_supported``; plus previous and extra ones."""
    base = found.challenge_scopes or found.supported_scopes
    scopes = list(dict.fromkeys([*previous, *base, *extra]))
    offline = found.metadata.get("scopes_supported")
    if scopes and isinstance(offline, list) and "offline_access" in offline:
        scopes.append("offline_access")
    return list(dict.fromkeys(scopes))


def check_authorization_response(
    params: dict[str, str], *, state: str, issuer: str, metadata: dict[str, Any]
) -> str:
    """Validate ``state`` and ``iss`` (RFC 9207) and return the authorization code."""
    iss = params.get("iss")
    if iss is None and metadata.get("authorization_response_iss_parameter_supported") is True:
        msg = "authorization response has no iss although the server promises one; rejected"
        raise OAuthError(msg)
    if iss is not None and iss != issuer:
        msg = "authorization response came from a different issuer; rejected"
        raise OAuthError(msg)
    if not secrets.compare_digest(params.get("state", ""), state):
        msg = "authorization response state does not match; rejected"
        raise OAuthError(msg)
    if "error" in params:
        detail = params.get("error_description") or params["error"]
        msg = f"authorization was refused: {detail}"
        raise OAuthError(msg)
    code = params.get("code", "")
    if not code:
        msg = "authorization response has no code"
        raise OAuthError(msg)
    return code


class _Callback:
    """One-shot loopback listener for the authorization redirect (RFC 8252)."""

    def __init__(self, port: int) -> None:
        self._port = port
        self._server: asyncio.base_events.Server | None = None
        self._result: asyncio.Future[dict[str, str]] | None = None

    async def start(self) -> str:
        loop = asyncio.get_running_loop()
        self._result = loop.create_future()
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", self._port)
        port = self._server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{port}/callback"

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request_line = (await reader.readline()).decode("latin-1")
            while (await reader.readline()) not in {b"\r\n", b"\n", b""}:
                pass
            target = request_line.split(" ")[1] if " " in request_line else ""
            parts = urlsplit(target)
            if parts.path == "/callback" and self._result and not self._result.done():
                query = {k: v[0] for k, v in parse_qs(parts.query).items()}
                self._result.set_result(query)
                status, body = b"200 OK", _CALLBACK_PAGE
            else:
                status, body = b"404 Not Found", b""
            writer.write(
                b"HTTP/1.1 " + status + b"\r\nContent-Type: text/html; charset=utf-8\r\n"
                b"Content-Length: "
                + str(len(body)).encode()
                + b"\r\nConnection: close\r\n\r\n"
                + body
            )
            await writer.drain()
        finally:
            writer.close()

    async def wait(self, timeout: float) -> dict[str, str]:
        if self._result is None:
            msg = "callback listener was not started"
            raise OAuthError(msg)
        try:
            return await asyncio.wait_for(self._result, timeout=timeout)
        except TimeoutError as exc:
            msg = f"no authorization response within {int(timeout)}s"
            raise OAuthError(msg) from exc

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()


async def _token_request(
    http: httpx.AsyncClient, endpoint: str, form: dict[str, str], client_secret: str
) -> dict[str, Any]:
    response = (
        await http.post(
            endpoint, data=form, auth=(form["client_id"], client_secret), headers=_ACCEPT_JSON
        )
        if client_secret
        else await http.post(endpoint, data=form, headers=_ACCEPT_JSON)
    )
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code != 200 or not isinstance(body, dict) or "access_token" not in body:
        detail = (
            body.get("error_description") or body.get("error") if isinstance(body, dict) else ""
        )
        msg = f"token request failed (HTTP {response.status_code}){f': {detail}' if detail else ''}"
        raise OAuthError(msg)
    if str(body.get("token_type", "Bearer")).lower() != "bearer":
        msg = f"unsupported token type {body.get('token_type')!r}"
        raise OAuthError(msg)
    return body


def _token_record(
    body: dict[str, Any],
    *,
    found_issuer: str,
    client: dict[str, Any],
    resource: str,
    token_endpoint: str,
    scopes: list[str],
    previous: dict[str, Any] | None = None,
) -> dict[str, Any]:
    expires_in = body.get("expires_in")
    return {
        "access_token": str(body["access_token"]),
        "refresh_token": str(
            body.get("refresh_token") or (previous or {}).get("refresh_token", "")
        ),
        "expires_at": time.time() + float(expires_in) if isinstance(expires_in, int | float) else 0,
        "scope": str(body.get("scope") or " ".join(scopes)),
        "issuer": found_issuer,
        "client_id": client["client_id"],
        "client_secret": str(client.get("client_secret") or ""),
        "resource": resource,
        "token_endpoint": token_endpoint,
    }


async def login(
    settings: MCPServerSettings,
    *,
    extra_scopes: list[str] | None = None,
    client_metadata_url: str = "",
    open_browser: Callable[[str], Awaitable[None] | None] | None = None,
    show_url: Callable[[str], None] | None = None,
    store: OAuthStore | None = None,
    http: httpx.AsyncClient | None = None,
    timeout_seconds: float = 300.0,
) -> dict[str, Any]:
    """Run the browser authorization flow for one HTTP MCP server and store its token.

    Returns:
        The stored token record (holds secrets; do not print it).
    """
    active_store = store or OAuthStore()
    own_http = http is None
    client_http = http or httpx.AsyncClient(timeout=30.0)
    callback = _Callback(settings.oauth_redirect_port)
    try:
        found = await discover(client_http, settings.url)
        previous = active_store.load(f"token:{found.resource}")
        scopes = choose_scopes(
            found,
            str((previous or {}).get("scope", "")).split() + list(settings.oauth_scopes),
            list(extra_scopes or []),
        )
        redirect_uri = await callback.start()
        client = await register_client(
            client_http,
            found,
            settings,
            redirect_uri,
            client_metadata_url=client_metadata_url,
            store=active_store,
        )
        if settings.oauth_client_secret_env:
            import os

            client = {
                **client,
                "client_secret": os.environ.get(settings.oauth_client_secret_env, ""),
            }
        verifier, challenge = pkce_pair()
        state = secrets.token_urlsafe(32)
        query = {
            "response_type": "code",
            "client_id": client["client_id"],
            "redirect_uri": redirect_uri,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state,
            "resource": found.resource,
        }
        if scopes:
            query["scope"] = " ".join(scopes)
        page = _web_page(found.metadata["authorization_endpoint"])
        url = f"{page}?{urlencode(query)}"
        if show_url is not None:
            show_url(url)
        opener = open_browser or _open_in_browser
        opened = opener(url)
        if asyncio.iscoroutine(opened):
            await opened
        params = await callback.wait(timeout_seconds)
        code = check_authorization_response(
            params, state=state, issuer=found.issuer, metadata=found.metadata
        )
        body = await _token_request(
            client_http,
            found.metadata["token_endpoint"],
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client["client_id"],
                "code_verifier": verifier,
                "resource": found.resource,
            },
            str(client.get("client_secret") or ""),
        )
        record = _token_record(
            body,
            found_issuer=found.issuer,
            client=client,
            resource=found.resource,
            token_endpoint=found.metadata["token_endpoint"],
            scopes=scopes,
        )
        active_store.save(f"token:{found.resource}", record)
        return record
    finally:
        await callback.close()
        if own_http:
            await client_http.aclose()


def _web_page(address: str) -> str:
    """Return *address* when a browser may open it.

    The server chooses the sign-in page, so it must not name a file, a script or
    another program's link.
    """
    parts = urlsplit(address)
    local = parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}
    if not (parts.hostname and (parts.scheme == "https" or local)):
        msg = "the server's sign-in page is not an https:// address"
        raise OAuthError(msg)
    return address


def _open_in_browser(url: str) -> None:
    with contextlib.suppress(webbrowser.Error):
        webbrowser.open(url)


def logout(settings: MCPServerSettings, *, store: OAuthStore | None = None) -> bool:
    """Forget the stored token for this server."""
    return (store or OAuthStore()).remove(f"token:{canonical_resource(settings.url)}")


def stored_token(
    settings: MCPServerSettings, store: OAuthStore | None = None
) -> dict[str, Any] | None:
    """The token record for this server's URL, or for a broader resource that covers it."""
    active = store or OAuthStore()
    url = canonical_resource(settings.url)
    parts = urlsplit(url)
    segments = parts.path.split("/")
    for cut in range(len(segments), 0, -1):
        candidate = urlunsplit((parts.scheme, parts.netloc, "/".join(segments[:cut]), "", ""))
        record = active.load(f"token:{candidate}")
        if record is not None:
            return record
    return None


class TokenProvider:
    """Hands the HTTP transport a fresh access token, refreshing it when needed."""

    def __init__(
        self,
        server_name: str,
        settings: MCPServerSettings,
        *,
        store: OAuthStore | None = None,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._name = server_name
        self._settings = settings
        self._store = store or OAuthStore()
        self._http = http
        self._lock = asyncio.Lock()

    async def __call__(self) -> str | None:
        async with self._lock:
            record = stored_token(self._settings, self._store)
            if record is None:
                msg = (
                    f"MCP server '{self._name}' needs authorization: "
                    f"run `agent-forge auth mcp {self._name}`"
                )
                raise OAuthError(msg)
            expires_at = float(record.get("expires_at") or 0)
            if expires_at and expires_at - _REFRESH_MARGIN_SECONDS < time.time():
                record = await self._refresh(record)
            return str(record["access_token"])

    async def _refresh(self, record: dict[str, Any]) -> dict[str, Any]:
        if not record.get("refresh_token"):
            msg = (
                f"the token for MCP server '{self._name}' expired: "
                f"run `agent-forge auth mcp {self._name}`"
            )
            raise OAuthError(msg)
        http = self._http or httpx.AsyncClient(timeout=30.0)
        try:
            body = await _token_request(
                http,
                str(record["token_endpoint"]),
                {
                    "grant_type": "refresh_token",
                    "refresh_token": str(record["refresh_token"]),
                    "client_id": str(record["client_id"]),
                    "resource": str(record["resource"]),
                },
                str(record.get("client_secret") or ""),
            )
        finally:
            if self._http is None:
                await http.aclose()
        updated = _token_record(
            body,
            found_issuer=str(record["issuer"]),
            client={"client_id": record["client_id"], "client_secret": record.get("client_secret")},
            resource=str(record["resource"]),
            token_endpoint=str(record["token_endpoint"]),
            scopes=str(record.get("scope", "")).split(),
            previous=record,
        )
        self._store.save(f"token:{record['resource']}", updated)
        return updated


__all__ = [
    "Discovery",
    "OAuthError",
    "OAuthStore",
    "TokenProvider",
    "authorization_server_urls",
    "canonical_resource",
    "check_authorization_response",
    "choose_scopes",
    "discover",
    "login",
    "logout",
    "parse_www_authenticate",
    "pkce_pair",
    "protected_resource_urls",
    "register_client",
    "stored_token",
]
