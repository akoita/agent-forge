"""MCP client transports when the server misbehaves.

``test_mcp_client.py`` covers the working paths. These tests cover what the
agent sees when an MCP server will not start, dies, answers slowly, or sends
something that is not a JSON-RPC reply, over both stdio and HTTP.
"""

from __future__ import annotations

import json
import sys
import textwrap
from typing import TYPE_CHECKING, Any

import httpx
import pytest
import respx

from agent_forge.config import MCPServerSettings
from agent_forge.tools import mcp

if TYPE_CHECKING:
    from pathlib import Path

URL = "https://mcp.example/mcp"


# --- helpers ------------------------------------------------------------------


def test_tool_names_are_safe_identifiers() -> None:
    assert mcp.normalize_mcp_tool_name("my server!", "do/thing") == "mcp__my_server__do_thing"
    assert mcp.normalize_mcp_tool_name("///", "") == "mcp__item__item"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({"type": "object"}, {"type": "object", "properties": {}}),
        ({"properties": {"a": {}}}, {"type": "object", "properties": {"a": {}}}),
        ({"type": "string"}, {"type": "string"}),
        (None, {"type": "object", "properties": {}}),
        ("nonsense", {"type": "object", "properties": {}}),
    ],
)
def test_input_schema_is_always_a_usable_schema(raw: Any, expected: dict[str, Any]) -> None:
    assert mcp._normalize_input_schema(raw) == expected


def test_stdio_env_passes_only_what_is_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key-for-tests")
    monkeypatch.setenv("ALLOWED_VAR", "yes")
    monkeypatch.setenv("REFERENCED", "expanded")
    settings = MCPServerSettings(
        command="x",
        env_passthrough=["ALLOWED_VAR", "NOT_SET_ANYWHERE"],
        env={"FROM_CONFIG": "${REFERENCED}-${MISSING_VAR}"},
    )

    env = mcp.build_stdio_env(settings)

    assert "ANTHROPIC_API_KEY" not in env
    assert env["ALLOWED_VAR"] == "yes"
    assert "NOT_SET_ANYWHERE" not in env
    assert env["FROM_CONFIG"] == "expanded-"


def test_long_output_is_truncated_within_the_limit() -> None:
    text, truncated = mcp._truncate_text("x" * 500, 100)
    assert truncated is True
    assert len(text) == 100
    assert text.endswith("[truncated 400 chars]")
    assert mcp._truncate_text("short", 100) == ("short", False)


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        ("plain", "plain"),
        ({"type": "text", "text": "hi"}, "hi"),
        (
            {"type": "resource", "resource": {"uri": "file:///a", "text": "body"}},
            "[file:///a]\nbody",
        ),
        ({"type": "resource", "resource": {"text": "body"}}, "body"),
        ({"type": "resource", "resource": {"uri": "file:///b"}}, "[resource: file:///b]"),
        ({"type": "resource", "resource": {}}, "[resource: binary]"),
        ({"type": "image", "mimeType": "image/png"}, "[image: image/png]"),
        ({"type": "audio"}, "[audio: application/octet-stream]"),
        ({"type": "other", "x": 1}, '{"type": "other", "x": 1}'),
    ],
)
def test_content_items_are_rendered_as_text(item: Any, expected: str) -> None:
    assert mcp._format_content_item(item) == expected


def test_tool_result_combines_content_structured_data_and_the_error_flag() -> None:
    text, is_error, truncated = mcp._format_tool_result_payload(
        {
            "content": [{"type": "text", "text": "failed"}, {"type": "text", "text": ""}],
            "structuredContent": {"code": 7},
            "isError": True,
        },
        1000,
    )
    assert text == 'failed\n{\n  "code": 7\n}'
    assert is_error is True
    assert truncated is False
    assert mcp._format_tool_result_payload({}, 10) == ("", False, False)


def test_structured_data_repeated_as_text_reaches_the_model_once() -> None:
    data = {"run_id": "r1", "done": True}
    text = json.dumps(data)
    payload = {"content": [{"type": "text", "text": text}], "structuredContent": data}
    assert mcp._format_tool_result_payload(payload, 1000)[0] == text


def test_jsonrpc_errors_and_mismatched_ids_are_rejected() -> None:
    with pytest.raises(mcp.MCPProtocolError, match="-32601: nope") as info:
        mcp._extract_jsonrpc_message({"error": {"code": -32601, "message": "nope"}}, 1)
    assert info.value.code == -32601
    with pytest.raises(mcp.MCPProtocolError, match="-32000") as info:
        mcp._extract_jsonrpc_message({"error": {"code": "bad", "message": "m"}}, 1)
    assert info.value.code == -32000
    with pytest.raises(mcp.MCPProtocolError, match="boom"):
        mcp._extract_jsonrpc_message({"error": "boom"}, 1)
    with pytest.raises(mcp.MCPTransportError, match="Mismatched"):
        mcp._extract_jsonrpc_message({"id": 9, "result": {}}, 1)
    assert mcp._extract_jsonrpc_message({"id": 1, "result": [1]}, 1) == {"value": [1]}


def test_sse_stream_returns_the_last_matching_reply() -> None:
    body = (
        'data: {"jsonrpc":"2.0","method":"notifications/progress"}\n\n'
        "data: not json\n\n"
        'data: {"jsonrpc":"2.0","id":2,"result":{"wrong":true}}\n\n'
        'data: {"jsonrpc":"2.0","id":1,\n'
        'data: "result":{"ok":true}}\n'
    )
    assert mcp._extract_jsonrpc_from_sse(body, 1) == {"ok": True}
    with pytest.raises(mcp.MCPTransportError, match="No JSON-RPC response matching id=3"):
        mcp._extract_jsonrpc_from_sse(body, 3)


def test_circuit_breaker_reports_cooldown_and_half_opens() -> None:
    now = [100.0]
    breaker = mcp.MCPCircuitBreaker(
        failure_threshold=2, recovery_timeout_seconds=10, clock=lambda: now[0]
    )
    assert breaker.retry_after_seconds == 0.0
    breaker.record_failure()
    assert breaker.state == "closed"
    breaker.record_failure()
    assert breaker.state == "open"
    assert breaker.allow_request() is False
    now[0] += 4
    assert breaker.retry_after_seconds == 6.0
    now[0] += 7
    assert breaker.state == "half_open"
    assert breaker.allow_request() is True
    breaker.record_success()
    assert breaker.state == "closed"


# --- stdio --------------------------------------------------------------------


def _server(tmp_path: Path, body: str) -> MCPServerSettings:
    script = tmp_path / "server.py"
    script.write_text(textwrap.dedent(body))
    return MCPServerSettings(command=sys.executable, args=[str(script)])


async def test_stdio_needs_a_command() -> None:
    with pytest.raises(mcp.MCPTransportError, match="non-empty 'command'"):
        await mcp.StdioMCPTransport(MCPServerSettings(command="  ")).connect(timeout=1)


async def test_stdio_reports_a_command_that_does_not_exist() -> None:
    transport = mcp.StdioMCPTransport(MCPServerSettings(command="/nonexistent/mcp-server"))

    with pytest.raises(mcp.MCPTransportError, match="Failed to start MCP server"):
        await transport.connect(timeout=5)
    with pytest.raises(mcp.MCPTransportError, match="not running"):
        await transport.request("ping", timeout=1)


async def test_stdio_skips_noise_and_other_ids(tmp_path: Path) -> None:
    settings = _server(
        tmp_path,
        """
        import json, sys
        for line in sys.stdin:
            req = json.loads(line)
            if "id" not in req:
                continue
            print("starting up...", flush=True)
            print(json.dumps({"jsonrpc": "2.0", "id": 999, "result": {}}), flush=True)
            print(json.dumps({"jsonrpc": "2.0", "id": req["id"],
                              "result": {"echo": req.get("params")}}), flush=True)
        """,
    )
    transport = mcp.StdioMCPTransport(settings)
    await transport.connect(timeout=10)
    await transport.connect(timeout=10)  # already running: no second process
    try:
        await transport.notify("notifications/initialized", {"x": 1})
        assert await transport.request("tools/list", {"a": 1}, timeout=10) == {"echo": {"a": 1}}
        assert await transport.request("ping", timeout=10) == {"echo": None}
    finally:
        await transport.close()
    await transport.close()  # second close is harmless


async def test_stdio_times_out_on_a_silent_server(tmp_path: Path) -> None:
    settings = _server(tmp_path, "import time\ntime.sleep(30)\n")
    transport = mcp.StdioMCPTransport(settings)
    await transport.connect(timeout=10)
    try:
        with pytest.raises(mcp.MCPTimeoutError, match=r"timed out after 0\.3s"):
            await transport.request("ping", timeout=0.3)
    finally:
        await transport.close()


async def test_stdio_reports_a_server_that_dies_with_its_stderr(tmp_path: Path) -> None:
    settings = _server(
        tmp_path,
        """
        import sys
        sys.stdin.readline()
        sys.stderr.write("fatal: missing API key\\n")
        sys.exit(3)
        """,
    )
    transport = mcp.StdioMCPTransport(settings)
    await transport.connect(timeout=10)
    try:
        with pytest.raises(mcp.MCPTransportError, match="closed stdout unexpectedly: fatal"):
            await transport.request("ping", timeout=10)
    finally:
        await transport.close()


async def test_stdio_close_kills_a_server_that_ignores_terminate(tmp_path: Path) -> None:
    settings = _server(
        tmp_path,
        """
        import signal, sys, time
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        print("{}", flush=True)
        time.sleep(60)
        """,
    )
    transport = mcp.StdioMCPTransport(settings)
    await transport.connect(timeout=10)
    process = transport._process
    assert process is not None and process.stdout is not None
    await process.stdout.readline()  # the handler is installed

    await transport.close()

    assert process.returncode is not None
    assert process.returncode != 0


# --- HTTP ---------------------------------------------------------------------


def _http(**fields: Any) -> mcp.HttpMCPTransport:
    return mcp.HttpMCPTransport(MCPServerSettings(transport="http", url=URL, **fields))


async def test_http_needs_a_url() -> None:
    transport = mcp.HttpMCPTransport(MCPServerSettings(transport="http", url=" "))
    with pytest.raises(mcp.MCPTransportError, match="non-empty 'url'"):
        await transport.connect(timeout=1)


@respx.mock
async def test_http_timeouts_and_connection_errors_are_reported() -> None:
    transport = _http()
    respx.post(URL).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(mcp.MCPTimeoutError, match="'tools/list' timed out after 2s"):
        await transport.request("tools/list", timeout=2)
    respx.post(URL).mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(mcp.MCPTransportError, match="'ping' failed: refused"):
        await transport.request("ping", timeout=2)
    await transport.close()


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(200, text="<html>login</html>"), "Invalid JSON response"),
        (httpx.Response(200, json=[1, 2]), "must be a JSON object"),
        (httpx.Response(502, text="bad gateway"), "returned status 502: bad gateway"),
    ],
)
@respx.mock
async def test_http_replies_that_are_not_jsonrpc_are_rejected(
    response: httpx.Response, message: str
) -> None:
    respx.post(URL).mock(return_value=response)
    transport = _http()
    with pytest.raises(mcp.MCPTransportError, match=message):
        await transport.request("ping", timeout=2)
    await transport.close()


@respx.mock
async def test_http_error_status_with_a_jsonrpc_body_keeps_the_code() -> None:
    respx.post(URL).mock(
        return_value=httpx.Response(
            400, json={"error": {"code": -32602, "message": "bad params", "data": {"f": 1}}}
        )
    )
    transport = _http()
    with pytest.raises(mcp.MCPProtocolError, match="-32602: bad params") as info:
        await transport.request("tools/call", {"name": "x"}, timeout=2)
    assert info.value.code == -32602
    await transport.close()


@pytest.mark.parametrize(
    ("status", "hint"),
    [(401, "authorize again)"), (403, "adding --scope for missing scopes)")],
)
@respx.mock
async def test_http_auth_failures_with_oauth_say_how_to_fix_them(status: int, hint: str) -> None:
    respx.post(URL).mock(
        return_value=httpx.Response(status, headers={"WWW-Authenticate": 'Bearer scope="a"'})
    )

    async def token() -> str:
        return "tok"

    transport = mcp.HttpMCPTransport(
        MCPServerSettings(transport="http", url=URL), token_provider=token
    )
    with pytest.raises(mcp.MCPHTTPStatusError) as info:
        await transport.request("ping", timeout=2)
    assert hint in str(info.value)
    assert info.value.status == status
    assert info.value.www_authenticate == 'Bearer scope="a"'
    assert respx.calls[0].request.headers["authorization"] == "Bearer tok"
    await transport.close()


@respx.mock
async def test_http_token_provider_failure_is_a_transport_error() -> None:
    async def token() -> str:
        raise RuntimeError("refresh failed")

    transport = mcp.HttpMCPTransport(
        MCPServerSettings(transport="http", url=URL), token_provider=token
    )
    with pytest.raises(mcp.MCPTransportError, match="refresh failed"):
        await transport.request("ping", timeout=2)
    assert not respx.calls
    await transport.close()


@respx.mock
async def test_http_auth_env_is_required_and_uses_the_configured_scheme(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The refused request used id 1, so the next one is id 2.
    route = respx.post(URL).mock(
        return_value=httpx.Response(200, json={"jsonrpc": "2.0", "id": 2, "result": {}})
    )
    monkeypatch.setattr("agent_forge.auth.resolve_auth_env_fallback", lambda _name: None)
    monkeypatch.delenv("MCP_TEST_TOKEN", raising=False)
    transport = _http(auth_env="MCP_TEST_TOKEN", auth_scheme="Token")

    with pytest.raises(mcp.MCPTransportError, match="Missing required auth env var"):
        await transport.request("ping", timeout=2)
    assert not route.called

    monkeypatch.setenv("MCP_TEST_TOKEN", "value-for-tests")
    assert await transport.request("ping", timeout=2) == {}
    assert route.calls[0].request.headers["authorization"] == "Token value-for-tests"
    await transport.close()


@respx.mock
async def test_http_legacy_session_is_sent_back_and_deleted_on_close() -> None:
    respx.post(URL).mock(
        return_value=httpx.Response(
            200,
            headers={"Mcp-Session-Id": "sess-1", "Content-Type": "text/event-stream"},
            text='data: {"jsonrpc":"2.0","id":1,"result":{"ok":true}}\n\n',
        )
    )
    delete = respx.delete(URL).mock(return_value=httpx.Response(204))
    transport = _http()

    assert await transport.request("initialize", timeout=2) == {"ok": True}
    transport.legacy_version = "2025-06-18"
    await transport.notify("notifications/initialized")
    sent = respx.calls[1].request
    assert sent.headers["mcp-session-id"] == "sess-1"
    assert sent.headers["mcp-protocol-version"] == "2025-06-18"

    await transport.close()
    assert delete.called
    assert delete.calls[0].request.headers["mcp-session-id"] == "sess-1"
    await transport.close()  # nothing left to close


@respx.mock
async def test_http_failed_notification_is_reported() -> None:
    respx.post(URL).mock(return_value=httpx.Response(500))
    transport = _http()
    with pytest.raises(mcp.MCPTransportError, match="notification failed with status 500"):
        await transport.notify("notifications/initialized", {"a": 1})
    await transport.close()


@respx.mock
async def test_http_caller_owned_client_is_left_open() -> None:
    respx.post(URL).mock(
        return_value=httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {}})
    )
    async with httpx.AsyncClient() as client:
        transport = mcp.HttpMCPTransport(
            MCPServerSettings(transport="http", url=URL), http_client=client
        )
        await transport.connect(timeout=1)
        await transport.request("ping", timeout=2)
        await transport.close()
        assert client.is_closed is False
