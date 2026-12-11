"""Edge paths of the MCP OAuth client (#607).

``test_mcp_oauth.py`` drives the full flow against a fake authorization
server. These tests pin the failure and reuse paths around it: client
registration, token responses, the loopback callback and the store.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import httpx
import pytest
import respx

from agent_forge import mcp_oauth
from agent_forge.config import MCPServerSettings
from agent_forge.mcp_oauth import Discovery, OAuthError, OAuthStore

if TYPE_CHECKING:
    from pathlib import Path

ISSUER = "https://as.example"
REGISTER = f"{ISSUER}/register"
TOKEN = f"{ISSUER}/token"
REDIRECT = "http://127.0.0.1:5555/callback"


def _found(**metadata: Any) -> Discovery:
    return Discovery(resource="https://mcp.example/mcp", issuer=ISSUER, metadata=metadata)


def _settings(**fields: Any) -> MCPServerSettings:
    return MCPServerSettings(transport="http", url="https://mcp.example/mcp", oauth=True, **fields)


@pytest.fixture
def store(tmp_path: Path) -> OAuthStore:
    return OAuthStore(tmp_path / "oauth.json")


# --- OAuthStore ---------------------------------------------------------------


def test_store_remove_reports_whether_the_key_existed(store: OAuthStore) -> None:
    store.save("a", {"x": 1})
    store.save("b", {"y": 2})

    assert store.remove("a") is True
    assert store.remove("a") is False
    assert store.load("a") is None
    assert store.load("b") == {"y": 2}


# --- register_client ----------------------------------------------------------


async def test_pre_registered_client_id_is_used_as_is(store: OAuthStore) -> None:
    async with httpx.AsyncClient() as http:
        client = await mcp_oauth.register_client(
            http,
            _found(),
            _settings(oauth_client_id="cid", oauth_issuer=ISSUER),
            REDIRECT,
            store=store,
        )
    assert client == {"client_id": "cid", "kind": "pre-registered"}


async def test_pre_registered_client_id_is_refused_for_another_issuer(store: OAuthStore) -> None:
    settings = _settings(oauth_client_id="cid", oauth_issuer="https://other.example")
    async with httpx.AsyncClient() as http:
        with pytest.raises(OAuthError, match=r"registered with https://other\.example"):
            await mcp_oauth.register_client(http, _found(), settings, REDIRECT, store=store)


async def test_metadata_document_is_used_only_when_the_server_supports_it(
    store: OAuthStore,
) -> None:
    doc = "https://client.example/agent-forge.json"
    async with httpx.AsyncClient() as http:
        client = await mcp_oauth.register_client(
            http,
            _found(client_id_metadata_document_supported=True, registration_endpoint=REGISTER),
            _settings(),
            REDIRECT,
            client_metadata_url=doc,
            store=store,
        )
    assert client == {"client_id": doc, "kind": "metadata-document"}


@respx.mock
async def test_dynamic_registration_is_saved_and_reused(store: OAuthStore) -> None:
    route = respx.post(REGISTER).mock(
        return_value=httpx.Response(201, json={"client_id": "dyn-1", "client_secret": "s"})
    )
    found = _found(registration_endpoint=REGISTER)
    async with httpx.AsyncClient() as http:
        first = await mcp_oauth.register_client(http, found, _settings(), REDIRECT, store=store)
        second = await mcp_oauth.register_client(http, found, _settings(), REDIRECT, store=store)

    assert route.call_count == 1
    assert first == second
    assert first["client_id"] == "dyn-1"
    assert first["kind"] == "dynamic"
    assert first["issuer"] == ISSUER
    assert store.load(f"client:{ISSUER}") == first
    sent = route.calls[0].request
    assert b'"token_endpoint_auth_method":"none"' in sent.content.replace(b" ", b"")


@respx.mock
async def test_a_stored_client_for_another_redirect_registers_again(store: OAuthStore) -> None:
    store.save(f"client:{ISSUER}", {"client_id": "old", "redirect_uris": ["http://x/callback"]})
    route = respx.post(REGISTER).mock(return_value=httpx.Response(200, json={"client_id": "new"}))
    async with httpx.AsyncClient() as http:
        client = await mcp_oauth.register_client(
            http, _found(registration_endpoint=REGISTER), _settings(), REDIRECT, store=store
        )
    assert route.called
    assert client["client_id"] == "new"
    assert client["client_secret"] == ""


async def test_without_a_registration_endpoint_the_user_is_told_to_preregister(
    store: OAuthStore,
) -> None:
    async with httpx.AsyncClient() as http:
        with pytest.raises(OAuthError, match="set oauth_client_id"):
            await mcp_oauth.register_client(http, _found(), _settings(), REDIRECT, store=store)


@respx.mock
async def test_failed_registration_is_reported_and_not_saved(store: OAuthStore) -> None:
    respx.post(REGISTER).mock(return_value=httpx.Response(400, json={"error": "invalid"}))
    async with httpx.AsyncClient() as http:
        with pytest.raises(OAuthError, match=r"failed \(HTTP 400\)"):
            await mcp_oauth.register_client(
                http, _found(registration_endpoint=REGISTER), _settings(), REDIRECT, store=store
            )
    assert store.load(f"client:{ISSUER}") is None


# --- _token_request -----------------------------------------------------------


_FORM = {"grant_type": "authorization_code", "code": "c", "client_id": "cid"}


@respx.mock
async def test_token_request_returns_a_bearer_body() -> None:
    respx.post(TOKEN).mock(
        return_value=httpx.Response(200, json={"access_token": "at", "token_type": "bearer"})
    )
    async with httpx.AsyncClient() as http:
        body = await mcp_oauth._token_request(http, TOKEN, dict(_FORM), "")
    assert body["access_token"] == "at"  # noqa: S105
    assert "authorization" not in respx.calls[0].request.headers


@respx.mock
async def test_confidential_client_authenticates_with_basic_auth() -> None:
    respx.post(TOKEN).mock(return_value=httpx.Response(200, json={"access_token": "at"}))
    async with httpx.AsyncClient() as http:
        await mcp_oauth._token_request(http, TOKEN, dict(_FORM), "shh")
    assert respx.calls[0].request.headers["authorization"].startswith("Basic ")


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (
            httpx.Response(400, json={"error": "invalid_grant", "error_description": "expired"}),
            r"HTTP 400\): expired",
        ),
        (httpx.Response(401, json={"error": "invalid_client"}), r"HTTP 401\): invalid_client"),
        (httpx.Response(502, text="<html>bad gateway</html>"), r"HTTP 502\)$"),
        (httpx.Response(200, json={"token_type": "Bearer"}), r"HTTP 200\)$"),
        (httpx.Response(200, json=["not", "a", "dict"]), r"HTTP 200\)"),
        (
            httpx.Response(200, json={"access_token": "at", "token_type": "mac"}),
            "unsupported token type 'mac'",
        ),
    ],
)
@respx.mock
async def test_bad_token_responses_are_rejected(response: httpx.Response, message: str) -> None:
    respx.post(TOKEN).mock(return_value=response)
    async with httpx.AsyncClient() as http:
        with pytest.raises(OAuthError, match=message):
            await mcp_oauth._token_request(http, TOKEN, dict(_FORM), "")


def test_token_record_keeps_the_previous_refresh_token() -> None:
    record = mcp_oauth._token_record(
        {"access_token": "new", "expires_in": "soon"},
        found_issuer=ISSUER,
        client={"client_id": "cid"},
        resource="https://mcp.example/mcp",
        token_endpoint=TOKEN,
        scopes=["a", "b"],
        previous={"refresh_token": "rt-old"},
    )
    assert record["refresh_token"] == "rt-old"  # noqa: S105
    assert record["expires_at"] == 0
    assert record["scope"] == "a b"
    assert record["client_secret"] == ""


# --- _Callback ----------------------------------------------------------------


async def _get(url: str) -> httpx.Response:
    async with httpx.AsyncClient(trust_env=False) as http:
        return await http.get(url)


async def test_callback_wait_before_start_is_an_error() -> None:
    with pytest.raises(OAuthError, match="not started"):
        await mcp_oauth._Callback(0).wait(1)


async def test_callback_times_out_with_a_clear_message() -> None:
    callback = mcp_oauth._Callback(0)
    await callback.start()
    try:
        with pytest.raises(OAuthError, match="no authorization response within 0s"):
            await callback.wait(0.05)
    finally:
        await callback.close()


async def test_callback_ignores_other_paths_and_keeps_the_first_redirect() -> None:
    callback = mcp_oauth._Callback(0)
    url = await callback.start()
    try:
        assert url.startswith("http://127.0.0.1:") and url.endswith("/callback")
        assert (await _get(url.replace("/callback", "/favicon.ico"))).status_code == 404
        first = await _get(f"{url}?code=c1&state=s1")
        assert first.status_code == 200
        # A second redirect after the result is in is not accepted.
        assert (await _get(f"{url}?code=c2&state=s2")).status_code == 404
        assert await callback.wait(1) == {"code": "c1", "state": "s1"}
    finally:
        await callback.close()


async def test_callback_close_without_start_is_harmless() -> None:
    await mcp_oauth._Callback(0).close()


async def test_callback_survives_a_client_that_hangs_up() -> None:
    callback = mcp_oauth._Callback(0)
    url = await callback.start()
    port = int(url.split(":")[2].split("/")[0])
    try:
        _, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.close()
        await writer.wait_closed()
        assert (await _get(f"{url}?code=c&state=s")).status_code == 200
    finally:
        await callback.close()


# --- check_authorization_response --------------------------------------------


def test_refused_authorization_reports_the_server_reason() -> None:
    with pytest.raises(OAuthError, match="refused: user said no"):
        mcp_oauth.check_authorization_response(
            {"state": "s", "error": "access_denied", "error_description": "user said no"},
            state="s",
            issuer=ISSUER,
            metadata={},
        )


def test_state_mismatch_is_rejected() -> None:
    with pytest.raises(OAuthError, match="state does not match"):
        mcp_oauth.check_authorization_response(
            {"state": "evil", "code": "c"}, state="s", issuer=ISSUER, metadata={}
        )


def test_response_without_a_code_is_rejected() -> None:
    with pytest.raises(OAuthError, match="no code"):
        mcp_oauth.check_authorization_response(
            {"state": "s", "iss": ISSUER}, state="s", issuer=ISSUER, metadata={}
        )
