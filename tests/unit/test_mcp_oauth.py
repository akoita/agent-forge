"""OAuth 2.1 for HTTP MCP servers (#289).

A local fake authorization server and protected MCP server check each step the
2026-07-28 authorization spec requires: metadata discovery and issuer checks,
registration, PKCE S256, the resource parameter, ``iss`` validation, token use
and refresh, and that the token never reaches the sandbox.
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any, ClassVar
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest

from agent_forge import mcp_oauth
from agent_forge.config import MCPServerSettings, MCPSettings
from agent_forge.eval.deterministic import SubprocessEvalSandbox
from agent_forge.mcp_oauth import OAuthError, OAuthStore
from agent_forge.tools.base import ToolRegistry
from agent_forge.tools.mcp import MCPClientManager

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

ACCESS = "at-secret-1"
REFRESHED = "at-secret-2"


class _Fake(BaseHTTPRequestHandler):
    base = ""
    state: ClassVar[dict[str, Any]] = {}

    def log_message(self, *args: Any) -> None:
        return None

    def _json(self, status: int, body: Any, headers: dict[str, str] | None = None) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        s = type(self).state
        issuer = f"{self.base}/as"
        if parts.path == "/.well-known/oauth-protected-resource/mcp":
            self._json(
                200,
                {
                    "resource": f"{self.base}/mcp",
                    "authorization_servers": [issuer],
                    "scopes_supported": ["tools:read"],
                },
            )
        elif parts.path == "/.well-known/oauth-authorization-server/as":
            self._json(
                200,
                {
                    "issuer": s.get("advertised_issuer", issuer),
                    "authorization_endpoint": f"{self.base}/as/authorize",
                    "token_endpoint": f"{self.base}/as/token",
                    "registration_endpoint": f"{self.base}/as/register",
                    "code_challenge_methods_supported": s.get("pkce", ["S256"]),
                    "authorization_response_iss_parameter_supported": True,
                    "scopes_supported": ["tools:read", "offline_access"],
                },
            )
        elif parts.path == "/as/authorize":
            q = {k: v[0] for k, v in parse_qs(parts.query).items()}
            s["authorize"] = q
            params = {"code": "code-1", "state": q["state"], "iss": s.get("iss", issuer)}
            self.send_response(302)
            self.send_header("Location", f"{q['redirect_uri']}?{urlencode(params)}")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self._json(404, {})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        s = type(self).state
        if self.path == "/as/register":
            s["register"] = json.loads(raw)
            self._json(201, {"client_id": "client-1"})
        elif self.path == "/as/token":
            form = {k: v[0] for k, v in parse_qs(raw.decode()).items()}
            s.setdefault("token_requests", []).append(form)
            if form["grant_type"] == "authorization_code":
                challenge = s["authorize"]["code_challenge"]
                digest = hashlib.sha256(form["code_verifier"].encode()).digest()
                ok = base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == challenge
                if not ok:
                    self._json(400, {"error": "invalid_grant"})
                    return
                body = {
                    "access_token": ACCESS,
                    "token_type": "Bearer",
                    "expires_in": s.get("expires_in", 3600),
                    "refresh_token": "rt-1",
                    "scope": "tools:read",
                }
            else:
                body = {"access_token": REFRESHED, "token_type": "Bearer", "expires_in": 3600}
            self._json(200, body)
        elif self.path == "/mcp":
            auth = self.headers.get("Authorization", "")
            s.setdefault("mcp_auth", []).append(auth)
            if auth not in {f"Bearer {ACCESS}", f"Bearer {REFRESHED}"}:
                challenge = (
                    f'Bearer resource_metadata="{self.base}/.well-known/oauth-protected-resource/'
                    'mcp", scope="tools:read"'
                )
                self._json(401, {}, {"WWW-Authenticate": challenge})
                return
            req = json.loads(raw)
            method = req["method"]
            if method == "server/discover":
                result: dict[str, Any] = {
                    "resultType": "complete",
                    "supportedVersions": ["2026-07-28"],
                    "capabilities": {"tools": {}},
                }
            elif method == "tools/list":
                result = {
                    "resultType": "complete",
                    "tools": [{"name": "whoami", "inputSchema": {"type": "object"}}],
                }
            else:
                result = {"resultType": "complete", "content": [{"type": "text", "text": "ok"}]}
            self._json(200, {"jsonrpc": "2.0", "id": req["id"], "result": result})
        else:
            self._json(404, {})


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Fake)
    _Fake.base = f"http://127.0.0.1:{server.server_address[1]}"
    _Fake.state = {}
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield _Fake.base
    finally:
        server.shutdown()


async def _browser(url: str) -> None:
    """Stands in for the user: follows the authorize redirect to the loopback callback."""
    async with httpx.AsyncClient(follow_redirects=True, trust_env=False) as client:
        await client.get(url)


def _settings(base: str) -> MCPServerSettings:
    return MCPServerSettings(transport="http", url=f"{base}/mcp", oauth=True)


@pytest.mark.asyncio
async def test_login_then_tools_work_and_the_token_stays_on_the_host(
    fake: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = OAuthStore(tmp_path / "oauth.json")
    record = await mcp_oauth.login(_settings(fake), open_browser=_browser, store=store)

    state = _Fake.state
    authorize = state["authorize"]
    assert authorize["code_challenge_method"] == "S256"
    assert authorize["resource"] == f"{fake}/mcp"
    assert authorize["scope"] == "tools:read offline_access"
    assert state["register"]["application_type"] == "native"
    assert state["register"]["redirect_uris"] == [authorize["redirect_uri"]]
    token_form = state["token_requests"][0]
    assert token_form["resource"] == f"{fake}/mcp"
    assert record["issuer"] == f"{fake}/as"
    assert (tmp_path / "oauth.json").stat().st_mode & 0o777 == 0o600

    monkeypatch.setattr(mcp_oauth, "OAuthStore", lambda _path=None: store)
    manager = MCPClientManager.from_settings(MCPSettings(servers={"remote": _settings(fake)}))
    sandbox = SubprocessEvalSandbox()
    await sandbox.start(str(tmp_path))
    async with manager:
        registry = ToolRegistry()
        manager.register_tools(registry)
        result = await registry.get("mcp__remote__whoami").execute({}, sandbox)
        env = await sandbox.exec("env")
    assert result.output == "ok"
    assert state["mcp_auth"][-1] == f"Bearer {ACCESS}"
    assert ACCESS not in env.stdout
    assert "rt-1" not in env.stdout


@pytest.mark.asyncio
async def test_expired_token_is_refreshed_with_the_resource(fake: str, tmp_path: Path) -> None:
    store = OAuthStore(tmp_path / "oauth.json")
    _Fake.state["expires_in"] = 1
    await mcp_oauth.login(_settings(fake), open_browser=_browser, store=store)
    provider = mcp_oauth.TokenProvider("remote", _settings(fake), store=store)
    assert await provider() == REFRESHED
    refresh = _Fake.state["token_requests"][-1]
    assert refresh["grant_type"] == "refresh_token"
    assert refresh["resource"] == f"{fake}/mcp"
    assert mcp_oauth.stored_token(_settings(fake), store)["refresh_token"] == "rt-1"  # noqa: S105 — fake token


@pytest.mark.asyncio
async def test_wrong_iss_in_the_redirect_is_rejected(fake: str, tmp_path: Path) -> None:
    _Fake.state["iss"] = "https://attacker.example"
    with pytest.raises(OAuthError, match="different issuer"):
        await mcp_oauth.login(
            _settings(fake), open_browser=_browser, store=OAuthStore(tmp_path / "o.json")
        )
    assert "token_requests" not in _Fake.state


@pytest.mark.asyncio
async def test_metadata_with_another_issuer_is_refused(fake: str, tmp_path: Path) -> None:
    _Fake.state["advertised_issuer"] = "https://honest.example"
    with pytest.raises(OAuthError, match="names issuer"):
        await mcp_oauth.login(
            _settings(fake), open_browser=_browser, store=OAuthStore(tmp_path / "o.json")
        )


@pytest.mark.asyncio
async def test_server_without_pkce_s256_is_refused(fake: str, tmp_path: Path) -> None:
    _Fake.state["pkce"] = ["plain"]
    with pytest.raises(OAuthError, match="PKCE"):
        await mcp_oauth.login(
            _settings(fake), open_browser=_browser, store=OAuthStore(tmp_path / "o.json")
        )


@pytest.mark.asyncio
async def test_without_a_token_the_server_reports_how_to_authorize(
    fake: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = OAuthStore(tmp_path / "empty.json")
    monkeypatch.setattr(mcp_oauth, "OAuthStore", lambda _path=None: store)
    manager = MCPClientManager.from_settings(MCPSettings(servers={"remote": _settings(fake)}))
    async with manager:
        [status] = manager.statuses()
    assert not status.connected
    assert "agent-forge auth mcp remote" in (status.error or "")


@pytest.mark.parametrize(
    "page", ["file:///etc/passwd", "javascript:alert(1)", "http://as.example/a"]
)
def test_a_server_cannot_make_the_browser_open_anything_else(page: str) -> None:
    with pytest.raises(OAuthError, match="sign-in page"):
        mcp_oauth._web_page(page)
    assert mcp_oauth._web_page("https://as.example/a") == "https://as.example/a"


def test_discovery_urls_follow_the_spec_order() -> None:
    assert mcp_oauth.protected_resource_urls("https://ex.com/public/mcp") == [
        "https://ex.com/.well-known/oauth-protected-resource/public/mcp",
        "https://ex.com/.well-known/oauth-protected-resource",
    ]
    assert mcp_oauth.authorization_server_urls("https://auth.ex.com/tenant1") == [
        "https://auth.ex.com/.well-known/oauth-authorization-server/tenant1",
        "https://auth.ex.com/.well-known/openid-configuration/tenant1",
        "https://auth.ex.com/tenant1/.well-known/openid-configuration",
    ]
    assert mcp_oauth.canonical_resource("HTTPS://MCP.Example.com/mcp/#x") == (
        "https://mcp.example.com/mcp"
    )
    assert mcp_oauth.parse_www_authenticate(
        'Bearer error="insufficient_scope", scope="files:read files:write"'
    ) == {"error": "insufficient_scope", "scope": "files:read files:write"}


def test_missing_iss_is_rejected_only_when_promised() -> None:
    promised = {"authorization_response_iss_parameter_supported": True}
    params = {"code": "c", "state": "s"}
    with pytest.raises(OAuthError):
        mcp_oauth.check_authorization_response(
            params, state="s", issuer="https://a", metadata=promised
        )
    assert (
        mcp_oauth.check_authorization_response(params, state="s", issuer="https://a", metadata={})
        == "c"
    )
