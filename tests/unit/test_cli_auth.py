"""``agent-forge auth``: status, login, logout, MCP OAuth and GitHub CLI import (#587).

``CredentialStore`` lives under ``USER_CONFIG_DIR``, which every test here
points at a temp folder, so nothing reads or writes a developer's real
credentials.
"""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner

from agent_forge import mcp_oauth
from agent_forge.auth import CredentialStore
from agent_forge.cli.auth import auth
from agent_forge.config import ForgeConfig, MCPServerSettings

if TYPE_CHECKING:
    from pathlib import Path

# Not a real credential: a fixed, readable value the CLI must never echo.
_SECRET = "fake-credential-value-for-tests"  # noqa: S105


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("agent_forge.config.USER_CONFIG_DIR", tmp_path / "home")


def _run(*args: str, stdin: str | None = None) -> Any:
    return CliRunner().invoke(auth, list(args), input=stdin)


# ── status, login, logout ───────────────────────────────────────────────


def test_status_json_lists_known_services_without_secrets() -> None:
    CredentialStore().set("github", _SECRET, host="github.com")
    result = _run("status", "--output-format", "json")
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    rows = {row["service"]: row for row in data["services"]}
    assert rows["github"]["configured"] is True
    assert _SECRET not in result.output
    assert data["credentials_path"] == str(CredentialStore().path)


def test_status_table_masks_tokens() -> None:
    CredentialStore().set("github", _SECRET)
    result = _run("status")
    assert result.exit_code == 0, result.output
    assert "github" in result.output
    assert _SECRET not in result.output


def test_status_includes_a_custom_stored_service() -> None:
    CredentialStore().set("my-registry", "tok-123456789")
    data = json.loads(_run("status", "--output-format", "json").output)
    assert "my-registry" in {row["service"] for row in data["services"]}


def test_login_from_stdin_then_logout() -> None:
    stdin_args = ["login", "github", "--token-stdin"]
    result = _run(*stdin_args, stdin=f"{_SECRET}\n")
    assert result.exit_code == 0, result.output
    assert "Stored credentials for github" in result.output
    assert _SECRET not in result.output
    assert CredentialStore().get("github").token == _SECRET  # type: ignore[union-attr]

    out = _run("logout", "github")
    assert "Removed stored credentials for github" in out.output
    assert CredentialStore().get("github") is None
    assert "No stored credentials found" in _run("logout", "github").output


def test_login_prompts_when_no_token_is_given() -> None:
    result = _run("login", "github", stdin=_SECRET + "\n")
    assert result.exit_code == 0, result.output
    assert CredentialStore().get("github").token == _SECRET  # type: ignore[union-attr]


@pytest.mark.parametrize("command", ["login", "logout"])
def test_invalid_service_name_fails(command: str) -> None:
    args = [command, "bad name!"] + (["--token", "x"] if command == "login" else [])
    result = _run(*args)
    assert result.exit_code == 1


# ── import-gh ───────────────────────────────────────────────────────────


def _fake_gh(monkeypatch: pytest.MonkeyPatch, *, code: int, out: str, err: str = "") -> None:
    def _run_gh(*_a: Any, **_k: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(["gh"], code, out, err)

    monkeypatch.setattr("agent_forge.auth.subprocess.run", _run_gh)


def test_import_gh_stores_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_gh(monkeypatch, code=0, out=_SECRET + "\n")
    result = _run("import-gh")
    assert result.exit_code == 0, result.output
    assert "Imported GitHub token" in result.output
    assert _SECRET not in result.output
    record = CredentialStore().get("github")
    assert record is not None
    assert record.token == _SECRET
    assert record.host == "github.com"


def test_import_gh_when_not_logged_in(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_gh(monkeypatch, code=1, out="", err="not logged in")
    result = _run("import-gh")
    assert result.exit_code == 1
    assert "not logged in" in result.output
    assert CredentialStore().get("github") is None


def test_import_gh_without_gh(monkeypatch: pytest.MonkeyPatch) -> None:
    def _missing(*_a: Any, **_k: Any) -> None:
        raise FileNotFoundError("gh")

    monkeypatch.setattr("agent_forge.auth.subprocess.run", _missing)
    result = _run("import-gh")
    assert result.exit_code == 1
    assert "GitHub CLI ('gh') is unavailable" in result.output


# ── mcp ─────────────────────────────────────────────────────────────────


@pytest.fixture
def mcp_config(monkeypatch: pytest.MonkeyPatch) -> ForgeConfig:
    cfg = ForgeConfig()
    cfg.mcp.servers = {
        "docs": MCPServerSettings(transport="http", url="https://mcp.example.com", oauth=True),
        "plain": MCPServerSettings(transport="http", url="https://mcp.example.com"),
        "local": MCPServerSettings(transport="stdio", command="srv"),
    }
    cfg.mcp.oauth_client_metadata_url = "https://cimd.example.com/client.json"
    monkeypatch.setattr("agent_forge.config.load_config", lambda *_a, **_k: cfg)
    return cfg


@pytest.mark.parametrize("server", ["missing", "local"])
def test_mcp_needs_an_http_server(mcp_config: ForgeConfig, server: str) -> None:
    result = _run("mcp", server)
    assert result.exit_code == 1
    assert f"No HTTP MCP server named '{server}' in [mcp.servers]." in result.output


def test_mcp_login(mcp_config: ForgeConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    async def _login(settings: MCPServerSettings, **kwargs: Any) -> dict[str, str]:
        seen["settings"] = settings
        seen.update(kwargs)
        kwargs["show_url"]("https://auth.example.com/authorize?x=1")
        return {"issuer": "https://auth.example.com", "scope": "read"}

    monkeypatch.setattr(mcp_oauth, "login", _login)
    result = _run("mcp", "docs", "--scope", "write", "--no-browser")
    assert result.exit_code == 0, result.output
    assert "Authorized docs at https://auth.example.com (scopes: read)" in result.output
    assert "https://auth.example.com/authorize?x=1" in result.output
    assert seen["settings"] is mcp_config.mcp.servers["docs"]
    assert seen["extra_scopes"] == ["write"]
    assert seen["client_metadata_url"] == "https://cimd.example.com/client.json"
    assert seen["open_browser"] is not None  # --no-browser passes a no-op opener


def test_mcp_login_opens_the_browser_by_default(
    mcp_config: ForgeConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    async def _login(_settings: MCPServerSettings, **kwargs: Any) -> dict[str, str]:
        seen.update(kwargs)
        return {"issuer": "i", "scope": ""}

    monkeypatch.setattr(mcp_oauth, "login", _login)
    result = _run("mcp", "docs")
    assert result.exit_code == 0, result.output
    assert seen["open_browser"] is None
    assert "(scopes: none)" in result.output


def test_mcp_without_oauth_enabled_warns(
    mcp_config: ForgeConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _login(_settings: MCPServerSettings, **_kwargs: Any) -> dict[str, str]:
        return {"issuer": "i", "scope": "s"}

    monkeypatch.setattr(mcp_oauth, "login", _login)
    result = _run("mcp", "plain")
    assert "Set oauth = true under [mcp.servers.plain]" in result.output


def test_mcp_login_failure(mcp_config: ForgeConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _login(_settings: MCPServerSettings, **_kwargs: Any) -> dict[str, str]:
        raise mcp_oauth.OAuthError("access_denied")

    monkeypatch.setattr(mcp_oauth, "login", _login)
    result = _run("mcp", "docs")
    assert result.exit_code == 1
    assert "Authorization failed" in result.output
    assert "access_denied" in result.output


@pytest.mark.parametrize(
    ("removed", "text"), [(True, "Token removed."), (False, "No stored token.")]
)
def test_mcp_logout(
    mcp_config: ForgeConfig, monkeypatch: pytest.MonkeyPatch, removed: bool, text: str
) -> None:
    monkeypatch.setattr(mcp_oauth, "logout", lambda _settings: removed)
    result = _run("mcp", "docs", "--logout")
    assert result.exit_code == 0, result.output
    assert text in result.output
