"""Provider API keys: key file, precedence, key checks and Studio routes."""

from __future__ import annotations

import json
import os
import stat
from typing import TYPE_CHECKING

import httpx
import pytest
import respx

from agent_forge.acp.provider_keys import _provider_status
from agent_forge.config import ForgeConfig
from agent_forge.llm.credentials import (
    CredentialError,
    CredentialStore,
    mask_key,
    resolve_api_key,
)
from agent_forge.llm.key_check import KeyCheckResult, check_api_key

if TYPE_CHECKING:
    from pathlib import Path

# Low-entropy fake key so secret scanners do not flag the fixture.
SECRET = "fake-" + "x" * 20 + "WXYZ"


# --- key file --------------------------------------------------------------


def test_store_writes_owner_only_file_and_round_trips(tmp_path: Path) -> None:
    store = CredentialStore(tmp_path / "af" / "credentials.json")
    store.set("ANTHROPIC_API_KEY", f"  {SECRET}\n")
    assert store.get("ANTHROPIC_API_KEY") == SECRET
    mode = stat.S_IMODE(os.stat(store.path).st_mode)
    assert mode == 0o600
    assert stat.S_IMODE(os.stat(store.path.parent).st_mode) == 0o700
    assert json.loads(store.path.read_text())["keys"] == {"ANTHROPIC_API_KEY": SECRET}
    assert store.delete("ANTHROPIC_API_KEY") is True
    assert store.delete("ANTHROPIC_API_KEY") is False
    assert store.get("ANTHROPIC_API_KEY") == ""


@pytest.mark.parametrize("bad", ["", "   ", "two words", "a\nb", "x" * 2000])
def test_store_rejects_bad_keys_without_echoing_them(tmp_path: Path, bad: str) -> None:
    store = CredentialStore(tmp_path / "c.json")
    with pytest.raises(CredentialError) as info:
        store.set("OPENAI_API_KEY", bad)
    assert bad.strip() == "" or bad not in str(info.value)


def test_store_rejects_bad_names(tmp_path: Path) -> None:
    with pytest.raises(CredentialError):
        CredentialStore(tmp_path / "c.json").set("lower", SECRET)


def test_corrupt_file_reads_as_empty(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    path.write_text("{not json")
    assert CredentialStore(path).get("OPENAI_API_KEY") == ""


def test_env_var_wins_over_saved_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = CredentialStore(tmp_path / "c.json")
    store.set("GEMINI_API_KEY", SECRET)
    monkeypatch.setenv("GEMINI_API_KEY", "env-" + "y" * 16)
    assert resolve_api_key("GEMINI_API_KEY", store).source == "env"
    monkeypatch.setenv("GEMINI_API_KEY", "  ")  # empty counts as unset
    resolved = resolve_api_key("GEMINI_API_KEY", store)
    assert (resolved.value, resolved.source) == (SECRET, "stored")
    monkeypatch.delenv("GEMINI_API_KEY")
    store.delete("GEMINI_API_KEY")
    assert resolve_api_key("GEMINI_API_KEY", store).source == ""


def test_default_store_follows_env_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "elsewhere.json"
    monkeypatch.setenv("AGENT_FORGE_CREDENTIALS_FILE", str(path))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    CredentialStore().set("OPENROUTER_API_KEY", SECRET)
    assert path.is_file()
    assert resolve_api_key("OPENROUTER_API_KEY").value == SECRET


def test_mask_shows_last_four_only() -> None:
    assert mask_key(SECRET) == "WXYZ"
    assert mask_key("short") == ""


def test_chat_resolver_uses_saved_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_forge.agent.chat import _resolve_default_api_key
    from agent_forge.config import ForgeConfig

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ValueError, match="Add one in Studio"):
        _resolve_default_api_key(ForgeConfig(), "anthropic")
    CredentialStore().set("ANTHROPIC_API_KEY", SECRET)
    assert _resolve_default_api_key(ForgeConfig(), "anthropic") == SECRET


# --- key checks ------------------------------------------------------------


@pytest.mark.parametrize(
    ("provider", "url", "header", "value"),
    [
        ("anthropic", "https://api.anthropic.com/v1/models", "x-api-key", SECRET),
        ("openai", "https://api.openai.com/v1/models", "authorization", f"Bearer {SECRET}"),
        (
            "gemini",
            "https://generativelanguage.googleapis.com/v1beta/models",
            "x-goog-api-key",
            SECRET,
        ),
        ("openrouter", "https://openrouter.ai/api/v1/key", "authorization", f"Bearer {SECRET}"),
        ("deepseek", "https://api.deepseek.com/models", "authorization", f"Bearer {SECRET}"),
        ("mistral", "https://api.mistral.ai/v1/models", "authorization", f"Bearer {SECRET}"),
        ("moonshot", "https://api.moonshot.ai/v1/models", "authorization", f"Bearer {SECRET}"),
    ],
)
@respx.mock
async def test_check_sends_key_in_header_only(
    provider: str, url: str, header: str, value: str
) -> None:
    route = respx.get(url__startswith=url).mock(return_value=httpx.Response(200, json={}))
    result = await check_api_key(provider, SECRET)
    assert result.ok
    request = route.calls.last.request
    assert request.headers[header] == value
    assert SECRET not in str(request.url)


@pytest.mark.parametrize(
    ("status", "ok", "rejected"),
    [(401, False, True), (403, False, False), (429, True, False), (503, False, False)],
)
@respx.mock
async def test_check_maps_status(status: int, ok: bool, rejected: bool) -> None:
    respx.get(url__startswith="https://api.openai.com/v1/models").mock(
        return_value=httpx.Response(status)
    )
    result = await check_api_key("openai", SECRET)
    assert (result.ok, result.rejected) == (ok, rejected)
    assert SECRET not in result.message


@respx.mock
async def test_check_403_keeps_the_key_and_quotes_the_provider() -> None:
    """A network-policy 403 is not a bad key; say what the provider said (#710)."""
    respx.get(url__startswith="https://api.anthropic.com").mock(
        return_value=httpx.Response(
            403,
            json={
                "type": "error",
                "error": {
                    "type": "permission_error",
                    "message": f"Access restricted by network policy. {SECRET}",
                },
            },
        )
    )
    result = await check_api_key("anthropic", SECRET)
    assert not result.ok
    assert not result.rejected
    assert "refused the request (HTTP 403)" in result.message
    assert "Access restricted by network policy" in result.message
    assert SECRET not in result.message


@respx.mock
async def test_check_401_quotes_the_provider() -> None:
    respx.get(url__startswith="https://api.openai.com/v1/models").mock(
        return_value=httpx.Response(401, json={"error": {"message": "Incorrect API key."}})
    )
    result = await check_api_key("openai", SECRET)
    assert result.rejected
    assert result.message == "openai rejected the key (HTTP 401): Incorrect API key."


@respx.mock
async def test_check_reports_network_errors_without_the_key() -> None:
    respx.get(url__startswith="https://api.anthropic.com").mock(
        side_effect=httpx.ConnectError(f"boom {SECRET}")
    )
    result = await check_api_key("anthropic", SECRET)
    assert not result.ok
    assert not result.rejected
    assert SECRET not in result.message


async def test_check_unsupported_provider() -> None:
    result = await check_api_key("openai-compatible", SECRET)
    assert not result.ok


# --- Studio routes ---------------------------------------------------------


def _client(tmp_path: Path, checks: list[tuple[str, str]], verdict: KeyCheckResult):  # type: ignore[no-untyped-def]
    from fastapi.testclient import TestClient

    from agent_forge.acp.server import ACPServer
    from agent_forge.acp.ws_transport import create_acp_ws_app
    from agent_forge.config import ForgeConfig

    async def checker(provider: str, key: str, _base_url: str) -> KeyCheckResult:
        checks.append((provider, key))
        return verdict

    store = CredentialStore(tmp_path / "keys.json")
    app = create_acp_ws_app(
        workspace_root=tmp_path,
        server_factory=lambda: ACPServer(config=ForgeConfig()),
        bearer_token="t" * 32,
        sandbox_idle_timeout_seconds=None,
        config_loader=ForgeConfig,
        credential_store=store,
    )
    # Swap in the fake checker so no request leaves the test.
    app.state.provider_keys.checker = checker
    return TestClient(app), store


def _login(client) -> dict[str, str]:  # type: ignore[no-untyped-def]
    resp = client.post("/auth/session", headers={"Authorization": "Bearer " + "t" * 32})
    return {"X-CSRF-Token": resp.json()["csrfToken"]}


def test_routes_need_auth_and_csrf(tmp_path: Path) -> None:
    client, _ = _client(tmp_path, [], KeyCheckResult(True, "ok"))
    with client:
        assert client.get("/settings/provider-keys").status_code == 401
        _login(client)
        resp = client.post(
            "/settings/provider-keys/save", json={"provider": "openai", "key": SECRET}
        )
        assert resp.status_code == 403


def test_save_test_remove_never_echo_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    checks: list[tuple[str, str]] = []
    client, store = _client(tmp_path, checks, KeyCheckResult(True, "openai accepted the key."))
    with client:
        csrf = _login(client)
        listing = client.get("/settings/provider-keys").json()
        names = {p["provider"] for p in listing["providers"]}
        assert {"anthropic", "openai", "gemini", "openrouter"} <= names
        assert "openai-compatible" not in names  # reads no key by default
        # Everyone who still needs a key is told where to get one.
        assert all(p["keyUrl"].startswith("https://") for p in listing["providers"])

        saved = client.post(
            "/settings/provider-keys/save",
            json={"provider": "openai", "key": SECRET},
            headers=csrf,
        )
        assert saved.status_code == 200
        assert SECRET not in saved.text
        assert saved.json()["status"] == {
            "provider": "openai",
            "envVar": "OPENAI_API_KEY",
            "source": "stored",
            "last4": "WXYZ",
            "hasStoredKey": True,
            "storedLast4": "WXYZ",
            "canTest": True,
            "keyUrl": "https://platform.openai.com/api-keys",
            "keyNote": "",
        }
        assert store.get("OPENAI_API_KEY") == SECRET
        assert checks == [("openai", SECRET)]

        tested = client.post(
            "/settings/provider-keys/test", json={"provider": "openai"}, headers=csrf
        )
        assert tested.json()["check"]["ok"] is True
        assert SECRET not in client.get("/settings/provider-keys").text

        monkeypatch.setenv("OPENAI_API_KEY", "env-" + "z" * 16 + "1234")
        status = client.get("/settings/provider-keys").json()["providers"]
        openai = next(p for p in status if p["provider"] == "openai")
        assert (openai["source"], openai["last4"], openai["storedLast4"]) == ("env", "1234", "WXYZ")

        removed = client.post(
            "/settings/provider-keys/remove", json={"provider": "openai"}, headers=csrf
        )
        assert removed.json()["removed"] is True
        assert store.get("OPENAI_API_KEY") == ""


def test_rejected_key_is_not_saved(tmp_path: Path) -> None:
    client, store = _client(
        tmp_path, [], KeyCheckResult(False, "openai rejected the key (HTTP 401).", rejected=True)
    )
    with client:
        csrf = _login(client)
        resp = client.post(
            "/settings/provider-keys/save",
            json={"provider": "openai", "key": SECRET},
            headers=csrf,
        )
        assert resp.status_code == 400
        assert "Not saved" in resp.json()["detail"]
        assert SECRET not in resp.text
        assert store.get("OPENAI_API_KEY") == ""


def test_invalid_key_error_does_not_echo_input(tmp_path: Path) -> None:
    client, _ = _client(tmp_path, [], KeyCheckResult(True, "ok"))
    bad = "has space " + SECRET
    with client:
        csrf = _login(client)
        resp = client.post(
            "/settings/provider-keys/save", json={"provider": "openai", "key": bad}, headers=csrf
        )
        assert resp.status_code == 400
        assert SECRET not in resp.text
        unknown = client.post(
            "/settings/provider-keys/save", json={"provider": "nope", "key": SECRET}, headers=csrf
        )
        assert unknown.status_code == 404
        assert SECRET not in unknown.text


def test_provider_at_another_address_names_no_key_page(tmp_path: Path) -> None:
    store = CredentialStore(tmp_path / "credentials.json")
    settings = ForgeConfig().providers["gemini"]
    assert _provider_status("gemini", settings, store)["keyUrl"]
    elsewhere = settings.model_copy(update={"base_url": "https://gateway.example"})
    assert _provider_status("gemini", elsewhere, store)["keyUrl"] == ""
