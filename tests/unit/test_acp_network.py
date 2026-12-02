"""The ``_agentforge/network`` ACP method: report the sandbox network, or close it."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from agent_forge.acp import ACPServer
from agent_forge.acp.server import NETWORK_METHOD
from agent_forge.agent.session import SessionStore
from agent_forge.config import ForgeConfig
from agent_forge.tools import ToolRegistry

if TYPE_CHECKING:
    from pathlib import Path


class _Reader:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[bytes] = asyncio.Queue()

    async def feed(self, obj: dict[str, Any]) -> None:
        await self.queue.put((json.dumps(obj) + "\n").encode())

    async def readline(self) -> bytes:
        return await self.queue.get()


class _Writer:
    def __init__(self) -> None:
        self.messages: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    def write(self, data: bytes) -> None:
        for line in data.decode().splitlines():
            if line.strip():
                self.messages.put_nowait(json.loads(line))

    async def drain(self) -> None:
        await asyncio.sleep(0)

    def close(self) -> None:
        pass


class _NetSandbox:
    """Just enough of a sandbox for the network method."""

    def __init__(self, mode: str) -> None:
        self.network_mode = mode
        self.switches: list[str] = []

    async def set_network_mode(self, mode: str, **_: Any) -> None:
        self.switches.append(mode)
        self.network_mode = mode

    def network_status(self) -> dict[str, Any]:
        hosts = [] if self.network_mode == "off" else ["pypi.org"]
        return {"mode": self.network_mode, "hosts": hosts, "requests": 3, "blocked": ["evil.test"]}


async def _until(writer: _Writer, req_id: int) -> dict[str, Any]:
    while True:
        msg = await asyncio.wait_for(writer.messages.get(), timeout=10)
        if msg.get("id") == req_id and "method" not in msg:
            return msg


async def _start(tmp_path: Path) -> tuple[ACPServer, _Reader, _Writer, str, asyncio.Task[None]]:
    repo = tmp_path / "repo"
    repo.mkdir()
    cfg = ForgeConfig()
    cfg.context.enabled = False
    server = ACPServer(
        config=cfg,
        approval_mode="auto",
        session_store=SessionStore(base_dir=tmp_path / "sessions"),
        tools_factory=ToolRegistry,
        enable_client_fs_read=False,
    )
    reader, writer = _Reader(), _Writer()
    task = asyncio.create_task(server.serve(reader, writer))
    await reader.feed({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    await _until(writer, 1)
    await reader.feed(
        {"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": str(repo)}}
    )
    resp = await _until(writer, 2)
    return server, reader, writer, resp["result"]["sessionId"], task


async def _call(reader: _Reader, writer: _Writer, req_id: int, params: dict[str, Any]) -> Any:
    await reader.feed({"jsonrpc": "2.0", "id": req_id, "method": NETWORK_METHOD, "params": params})
    return await _until(writer, req_id)


def _attach(server: ACPServer, sandbox: _NetSandbox) -> None:
    server._sandbox_pool.get = lambda _sid: SimpleNamespace(sandbox=sandbox)  # type: ignore[method-assign]


async def test_unknown_session_is_an_error(tmp_path: Path) -> None:
    _server, reader, writer, _sid, task = await _start(tmp_path)
    try:
        resp = await _call(reader, writer, 10, {"sessionId": "nope"})
        assert "error" in resp
    finally:
        task.cancel()


async def test_without_a_sandbox_the_network_is_off(tmp_path: Path) -> None:
    _server, reader, writer, sid, task = await _start(tmp_path)
    try:
        resp = await _call(reader, writer, 10, {"sessionId": sid})
        assert resp["result"]["mode"] == "off"
        assert resp["result"]["hosts"] == []
    finally:
        task.cancel()


async def test_clients_cannot_open_the_network(tmp_path: Path) -> None:
    server, reader, writer, sid, task = await _start(tmp_path)
    sandbox = _NetSandbox("off")
    _attach(server, sandbox)
    try:
        resp = await _call(reader, writer, 10, {"sessionId": sid, "mode": "open"})
        assert "only set mode 'off'" in resp["error"]["message"]
        assert sandbox.switches == []
    finally:
        task.cancel()


async def test_status_and_turn_off(tmp_path: Path) -> None:
    server, reader, writer, sid, task = await _start(tmp_path)
    sandbox = _NetSandbox("registries")
    _attach(server, sandbox)
    try:
        status = await _call(reader, writer, 10, {"sessionId": sid})
        assert status["result"] == {
            "mode": "registries",
            "hosts": ["pypi.org"],
            "requests": 3,
            "blocked": ["evil.test"],
        }
        off = await _call(reader, writer, 11, {"sessionId": sid, "mode": "off"})
        assert sandbox.switches == ["off"]
        assert off["result"]["mode"] == "off"
    finally:
        task.cancel()
