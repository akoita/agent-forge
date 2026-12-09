"""MCP client conformance for revisions 2026-07-28 and 2025-03-26 (#289).

The modern reference is the official MCP Python SDK (``mcp`` >= 2.3) over stdio
and Streamable HTTP. Legacy servers are minimal scripts that speak only the
``initialize`` handshake of 2025-03-26, as such servers do.
"""

from __future__ import annotations

import base64
import json
import socket
import subprocess
import sys
import time
from typing import TYPE_CHECKING, Any

import httpx
import pytest
import respx

from agent_forge.config import MCPServerSettings, MCPSettings
from agent_forge.tools import mcp as mcp_module
from agent_forge.tools import mcp_protocol as proto
from agent_forge.tools.base import ToolRegistry
from agent_forge.tools.mcp import MCPClientManager, MCPError, MCPServerClient

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

pytest.importorskip("mcp.server.mcpserver")

REFERENCE_SERVER = """
import sys
from mcp.server.mcpserver import MCPServer

app = MCPServer("reference")


@app.tool()
def add(a: int, b: int) -> int:
    \"\"\"Add two integers.\"\"\"
    return a + b


if sys.argv[1] == "stdio":
    app.run(transport="stdio")
else:
    app.run(transport="streamable-http", host="127.0.0.1", port=int(sys.argv[2]))
"""

LEGACY_SERVER = """
import json, sys

silent = sys.argv[1] == "silent"
initialized = False
for line in sys.stdin:
    req = json.loads(line)
    method, req_id = req.get("method"), req.get("id")
    if method == "notifications/initialized":
        initialized = True
        continue
    if req_id is None:
        continue
    if method == "initialize":
        assert "_meta" not in req.get("params", {})
        result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "legacy", "version": "1"}}
    elif not initialized:
        if silent:
            continue
        print(json.dumps({"jsonrpc": "2.0", "id": req_id,
                          "error": {"code": -32002, "message": "Server not initialized"}}),
              flush=True)
        continue
    elif method == "tools/list":
        result = {"tools": [{"name": "echo", "description": "Echo text.",
                             "inputSchema": {"type": "object",
                                             "properties": {"text": {"type": "string"}}}}]}
    elif method == "tools/call":
        result = {"content": [{"type": "text", "text": req["params"]["arguments"]["text"]}]}
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": req_id,
                          "error": {"code": -32601, "message": "Method not found"}}), flush=True)
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result}), flush=True)
"""


def _stdio(script: Path, *args: str) -> MCPSettings:
    return MCPSettings(
        servers={
            "srv": MCPServerSettings(
                command=sys.executable,
                args=[str(script), *args],
                startup_timeout_seconds=15,
            )
        }
    )


async def _call(manager: MCPClientManager, name: str, arguments: dict[str, Any]) -> str:
    from agent_forge.eval.deterministic import SubprocessEvalSandbox

    registry = ToolRegistry()
    manager.register_tools(registry)
    result = await registry.get(name).execute(arguments, SubprocessEvalSandbox())
    assert result.exit_code == 0, result.error
    return result.output


@pytest.fixture
def reference(tmp_path: Path) -> Path:
    script = tmp_path / "reference.py"
    script.write_text(REFERENCE_SERVER, encoding="utf-8")
    return script


@pytest.fixture
def legacy(tmp_path: Path) -> Path:
    script = tmp_path / "legacy.py"
    script.write_text(LEGACY_SERVER, encoding="utf-8")
    return script


@pytest.mark.asyncio
async def test_modern_reference_server_over_stdio(reference: Path) -> None:
    manager = MCPClientManager.from_settings(_stdio(reference, "stdio"))
    async with manager:
        [status] = manager.statuses()
        assert status.connected, status.error
        assert status.protocol_version == "2026-07-28"
        assert manager.clients["srv"].server_info["name"] == "reference"
        assert (await _call(manager, "mcp__srv__add", {"a": 2, "b": 3})).startswith("5")


@pytest.fixture
def reference_http(reference: Path) -> Iterator[str]:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, str(reference), "http", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}/mcp"
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.1)
        yield url
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.mark.asyncio
async def test_modern_reference_server_over_streamable_http(
    reference_http: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    settings = MCPSettings(servers={"srv": MCPServerSettings(transport="http", url=reference_http)})
    manager = MCPClientManager.from_settings(settings)
    async with manager:
        [status] = manager.statuses()
        assert status.connected, status.error
        assert status.protocol_version == "2026-07-28"
        assert (await _call(manager, "mcp__srv__add", {"a": 20, "b": 22})).startswith("42")


@pytest.mark.asyncio
async def test_legacy_2025_03_26_server_gets_the_handshake(legacy: Path) -> None:
    manager = MCPClientManager.from_settings(_stdio(legacy, "errors"))
    async with manager:
        [status] = manager.statuses()
        assert status.connected, status.error
        assert status.protocol_version == "2025-03-26"
        assert await _call(manager, "mcp__srv__echo", {"text": "hi"}) == "hi"


@pytest.mark.asyncio
async def test_silent_legacy_server_falls_back_after_the_probe_times_out(
    legacy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_module, "_PROBE_TIMEOUT_SECONDS", 0.5)
    manager = MCPClientManager.from_settings(_stdio(legacy, "silent"))
    async with manager:
        [status] = manager.statuses()
        assert status.protocol_version == "2025-03-26"
        assert await _call(manager, "mcp__srv__echo", {"text": "ok"}) == "ok"


URL = "https://mcp.example.com/mcp"


def _modern_handler(seen: list[httpx.Request], **overrides: Any) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = json.loads(request.content)
        meta = body["params"]["_meta"]
        assert meta[proto.META_PROTOCOL_VERSION] == request.headers["mcp-protocol-version"]
        assert request.headers["mcp-method"] == body["method"]
        assert "mcp-session-id" not in request.headers
        method = body["method"]
        if method in overrides:
            return overrides[method](body)
        if method == "server/discover":
            result: dict[str, Any] = {
                "resultType": "complete",
                "supportedVersions": ["2026-07-28"],
                "capabilities": {"tools": {}},
                "ttlMs": 0,
                "cacheScope": "private",
            }
        elif method == "tools/list":
            result = {
                "resultType": "complete",
                "ttlMs": 0,
                "cacheScope": "private",
                "tools": [
                    {
                        "name": "query région",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "region": {"type": "string", "x-mcp-header": "Region"},
                                "opts": {
                                    "type": "object",
                                    "properties": {
                                        "dry": {"type": "boolean", "x-mcp-header": "Dry"}
                                    },
                                },
                                "sql": {"type": "string"},
                            },
                        },
                    },
                    {
                        "name": "bad",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "rows": {
                                    "type": "array",
                                    "items": {"type": "string", "x-mcp-header": "Row"},
                                }
                            },
                        },
                    },
                ],
            }
        else:
            result = {"resultType": "complete", "content": [{"type": "text", "text": "done"}]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    return handler


@pytest.mark.asyncio
async def test_streamable_http_headers_and_x_mcp_header() -> None:
    seen: list[httpx.Request] = []
    settings = MCPSettings(servers={"srv": MCPServerSettings(transport="http", url=URL)})
    with respx.mock() as router:
        router.post(URL).mock(side_effect=_modern_handler(seen))
        manager = MCPClientManager.from_settings(settings)
        async with manager:
            names = [t.remote_name for t in manager.clients["srv"].tools]
            assert names == ["query région"]  # "bad" annotates an array item
            out = await _call(
                manager,
                "mcp__srv__query_r_gion",
                {"region": "us-west1", "opts": {"dry": True}, "sql": "SELECT 1"},
            )
    assert out == "done"
    call = seen[-1]
    encoded = base64.b64encode("query région".encode()).decode()
    assert call.headers["mcp-name"] == f"=?base64?{encoded}?="
    assert call.headers["mcp-param-region"] == "us-west1"
    assert call.headers["mcp-param-dry"] == "true"
    body = json.loads(call.content)
    assert body["params"]["_meta"][proto.META_CLIENT_CAPABILITIES] == {}
    assert body["params"]["_meta"][proto.META_CLIENT_INFO]["name"] == "agent-forge"


@pytest.mark.asyncio
async def test_unsupported_version_is_reported_not_retried_as_legacy() -> None:
    def unsupported(body: dict[str, Any]) -> httpx.Response:
        error = {
            "code": -32022,
            "message": "Unsupported protocol version",
            "data": {"supported": ["2027-01-01"], "requested": "2026-07-28"},
        }
        return httpx.Response(400, json={"jsonrpc": "2.0", "id": body["id"], "error": error})

    seen: list[httpx.Request] = []
    client = MCPServerClient("srv", MCPServerSettings(transport="http", url=URL))
    with respx.mock() as router:
        router.post(URL).mock(side_effect=_modern_handler(seen, **{"server/discover": unsupported}))
        with pytest.raises(MCPError, match="2027-01-01"):
            await client.connect()
    assert [json.loads(r.content)["method"] for r in seen] == ["server/discover"]


@pytest.mark.asyncio
async def test_legacy_http_server_falls_back_to_a_session() -> None:
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            return httpx.Response(204)
        body = json.loads(request.content)
        methods.append(body["method"])
        if body["method"] == "server/discover":
            return httpx.Response(400, text="Bad Request: no session")
        if body["method"] == "initialize":
            result = {"protocolVersion": "2025-03-26", "capabilities": {}}
            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": body["id"], "result": result},
                headers={"Mcp-Session-Id": "s1"},
            )
        if "id" not in body:
            return httpx.Response(202)
        assert request.headers["mcp-session-id"] == "s1"
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"tools": []}}
        )

    client = MCPServerClient("srv", MCPServerSettings(transport="http", url=URL))
    with respx.mock() as router:
        router.route(url=URL).mock(side_effect=handler)
        await client.connect()
        assert client.status.protocol_version == "2025-03-26"
        await client.close()
    assert methods == ["server/discover", "initialize", "notifications/initialized", "tools/list"]


@pytest.mark.asyncio
async def test_input_required_result_becomes_a_tool_error() -> None:
    def needs_input(body: dict[str, Any]) -> httpx.Response:
        result = {
            "resultType": "input_required",
            "inputRequests": {"q": {"method": "elicitation/create", "params": {}}},
        }
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    seen: list[httpx.Request] = []
    client = MCPServerClient("srv", MCPServerSettings(transport="http", url=URL))
    with respx.mock() as router:
        router.post(URL).mock(side_effect=_modern_handler(seen, **{"tools/call": needs_input}))
        await client.connect()
        result = await client.call_tool("query région", {"region": "eu"})
    assert result.exit_code == 1
    assert "elicitation/create" in (result.error or "")


@pytest.mark.parametrize(
    ("value", "encoded"),
    [
        ("us-west1", "us-west1"),
        ("Hello, 世界", "=?base64?SGVsbG8sIOS4lueVjA==?="),
        (" padded ", "=?base64?IHBhZGRlZCA=?="),
        ("line1\nline2", "=?base64?bGluZTEKbGluZTI=?="),
        ("=?base64?literal?=", "=?base64?PT9iYXNlNjQ/bGl0ZXJhbD89?="),
    ],
)
def test_header_value_encoding_matches_the_spec_examples(value: str, encoded: str) -> None:
    assert proto.encode_header_value(value) == encoded
