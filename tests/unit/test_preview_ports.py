"""Forward sandbox ports to the browser through the Studio bridge (#335)."""

from __future__ import annotations

import asyncio
import socket
import struct
import subprocess
import sys
import time
import urllib.request
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, patch

import pytest

from agent_forge.acp.preview import PortForwarder, PreviewError
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.ports import (
    DockerExecPortStream,
    TcpPortStream,
    host_listening_ports,
    parse_listening_ports,
)
from agent_forge.sandbox.warm import WarmSandboxPool

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.sandbox.ports import PortStream

_PROC_NET_TCP = """\
  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 00000000:1F40 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 3838 1
   1: 0100007F:1538 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 4242 1
   2: 0100007F:1F40 0100007F:A1B2 01 00000000:00000000 00:00000000 00000000  1000        0 5555 1
"""


def test_parse_listening_ports_keeps_listen_state_only() -> None:
    assert parse_listening_ports(_PROC_NET_TCP) == {8000, 5432}
    assert parse_listening_ports(_PROC_NET_TCP, inodes={"4242"}) == {5432}
    assert parse_listening_ports("garbage\n\n") == set()


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_host_listening_ports_follows_the_process_tree(tmp_path: Path) -> None:
    port = _free_port()
    # A shell parent with the server as its child, like a bwrap session.
    proc = subprocess.Popen(  # noqa: S603
        ["/bin/sh", "-c", f"{sys.executable} -m http.server {port} --bind 127.0.0.1"],
        cwd=tmp_path,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 10
        found: set[int] = set()
        while time.monotonic() < deadline and port not in found:
            time.sleep(0.1)
            found = host_listening_ports([proc.pid])
        assert port in found
        assert host_listening_ports([]) == set()
    finally:
        proc.terminate()
        proc.wait(timeout=5)


class _LoopbackSandbox:
    """A sandbox stand-in whose "inside" is a local asyncio server."""

    def __init__(self, ports: set[int]) -> None:
        self.ports = ports

    async def listening_ports(self) -> set[int]:
        return set(self.ports)

    async def open_port(self, port: int) -> PortStream:
        return await TcpPortStream.connect(port)


class _Lease:
    def __init__(self, sandbox: Any) -> None:
        self.sandbox = sandbox
        self.touches = 0

    def touch(self) -> None:
        self.touches += 1


class _Pool:
    def __init__(self, sandboxes: dict[str, Any]) -> None:
        self.leases = {sid: _Lease(sb) for sid, sb in sandboxes.items()}

    def running(self) -> dict[str, Any]:
        return {sid: lease.sandbox for sid, lease in self.leases.items() if lease.sandbox}

    def get(self, session_id: str) -> _Lease | None:
        return self.leases.get(session_id)


async def _echo_http_server() -> tuple[asyncio.base_events.Server, int]:
    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        body = b"hello from the sandbox"
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n%s"
            % (len(body), body)
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(_handle, "127.0.0.1", 0)
    return server, int(server.sockets[0].getsockname()[1])


@pytest.mark.asyncio
async def test_forwarder_serves_the_sandbox_app_on_its_own_origin() -> None:
    server, port = await _echo_http_server()
    pool = _Pool({"s1": _LoopbackSandbox({port})})
    forwarder = PortForwarder(pool)  # type: ignore[arg-type]
    try:
        assert await forwarder.list_ports() == [{"sessionId": "s1", "port": port, "url": None}]
        url = await forwarder.forward(port)
        assert url.startswith("http://127.0.0.1:") and not url.endswith(f":{port}/")
        assert await forwarder.forward(port) == url, "a second request reuses the listener"

        body = await asyncio.to_thread(lambda: urllib.request.urlopen(url, timeout=5).read())  # noqa: S310
        assert body == b"hello from the sandbox"
        assert pool.leases["s1"].touches >= 1, "browsing the preview keeps the sandbox awake"
        assert (await forwarder.list_ports())[0]["url"] == url
    finally:
        await forwarder.close_all()
        server.close()


@pytest.mark.asyncio
async def test_forwarder_refuses_ports_outside_the_sandbox() -> None:
    pool = _Pool({"s1": _LoopbackSandbox({8000})})
    forwarder = PortForwarder(pool)  # type: ignore[arg-type]
    with pytest.raises(PreviewError, match="Nothing in the agent sandbox listens on port 22"):
        await forwarder.forward(22)
    with pytest.raises(PreviewError, match="No agent sandbox is running"):
        await PortForwarder(_Pool({})).forward(8000)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_forward_closes_when_its_sandbox_stops() -> None:
    server, port = await _echo_http_server()
    pool = _Pool({"s1": _LoopbackSandbox({port})})
    forwarder = PortForwarder(pool)  # type: ignore[arg-type]
    try:
        url = await forwarder.forward(port)
        host_port = int(url.rstrip("/").rsplit(":", 1)[1])
        pool.leases["s1"].sandbox = None
        assert await forwarder.list_ports() == []
        with pytest.raises(ConnectionRefusedError):
            await asyncio.open_connection("127.0.0.1", host_port)
    finally:
        await forwarder.close_all()
        server.close()


@pytest.mark.asyncio
async def test_docker_exec_stream_demultiplexes_stdout_frames() -> None:
    ours, theirs = socket.socketpair()
    stream = DockerExecPortStream(ours)
    stdout = b"HTTP/1.1 200 OK\r\n"
    theirs.sendall(
        struct.pack(">BxxxI", 2, 5) + b"noise" + struct.pack(">BxxxI", 1, len(stdout)) + stdout
    )
    theirs.shutdown(socket.SHUT_WR)

    assert await stream.read() == stdout, "stderr frames are dropped"
    assert await stream.read() == b""

    await stream.write(b"GET / HTTP/1.1\r\n\r\n")
    await stream.close_write()
    assert theirs.recv(100) == b"GET / HTTP/1.1\r\n\r\n"
    await stream.close()
    theirs.close()


def test_preview_routes_require_auth_and_csrf(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from agent_forge.acp.server import ACPServer
    from agent_forge.acp.ws_transport import create_acp_ws_app
    from agent_forge.config import ForgeConfig

    token = "t" * 32
    app = create_acp_ws_app(
        workspace_root=tmp_path,
        server_factory=lambda: ACPServer(config=ForgeConfig()),
        bearer_token=token,
        sandbox_idle_timeout_seconds=None,
    )
    with TestClient(app) as client:
        assert client.get("/preview/ports").status_code == 401
        session = client.post("/auth/session", headers={"Authorization": f"Bearer {token}"})
        csrf = session.json()["csrfToken"]
        assert client.get("/preview/ports").json() == {"ports": [], "processes": []}
        assert client.post("/preview/forward", json={"port": 8000}).status_code == 403
        missing = client.post(
            "/preview/forward", json={"port": 8000}, headers={"X-CSRF-Token": csrf}
        )
        assert missing.status_code == 404
        assert "No agent sandbox is running" in missing.json()["detail"]
        bad = client.post("/preview/forward", json={"port": 0}, headers={"X-CSRF-Token": csrf})
        assert bad.status_code == 422


def test_bwrap_forwards_ports_through_its_namespace_with_network_off(tmp_path: Path) -> None:
    """The preview tunnel connects inside the sandbox's own namespace (#477)."""
    from agent_forge.sandbox.bwrap import BwrapSandbox

    async def scenario() -> bytes:
        async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            writer.write(await reader.read(100))
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(echo, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        sandbox = BwrapSandbox()
        with (
            patch("agent_forge.sandbox.bwrap.platform.system", return_value="Linux"),
            patch("agent_forge.sandbox.bwrap.shutil.which", return_value="/usr/bin/bwrap"),
        ):
            sandbox._bwrap_path = "/usr/bin/bwrap"
            await sandbox.start(str(tmp_path), SandboxConfig(backend="bwrap"))
        sandbox.listening_ports = AsyncMock(return_value={port})  # type: ignore[method-assign]
        stream = await sandbox.open_port(port)
        await stream.write(b"ping")
        data = await stream.read()
        await stream.close()
        await sandbox.stop()
        server.close()
        return data

    assert asyncio.run(scenario()) == b"ping"


def test_bwrap_refuses_ports_nothing_listens_on(tmp_path: Path) -> None:
    from agent_forge.sandbox.bwrap import BwrapSandbox

    async def scenario() -> None:
        sandbox = BwrapSandbox()
        sandbox._bwrap_path = "/usr/bin/bwrap"
        with patch("agent_forge.sandbox.bwrap.platform.system", return_value="Linux"):
            await sandbox.start(str(tmp_path), SandboxConfig(backend="bwrap"))
        sandbox.listening_ports = AsyncMock(return_value=set())  # type: ignore[method-assign]
        try:
            with pytest.raises(ConnectionError, match="No server"):
                await sandbox.open_port(8000)
        finally:
            await sandbox.stop()

    asyncio.run(scenario())


def test_warm_pool_touch_restarts_idle_timer() -> None:
    pool = WarmSandboxPool(idle_timeout_seconds=None)
    lease = pool.lease("s")
    lease.touch()  # no sandbox yet: nothing to do, must not raise
    assert lease.sandbox is None


def test_studio_csp_lets_the_preview_pane_frame_loopback_servers_only(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from agent_forge.acp.server import ACPServer
    from agent_forge.acp.ws_transport import create_acp_ws_app
    from agent_forge.config import ForgeConfig

    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>Studio</title>", encoding="utf-8")
    app = create_acp_ws_app(
        workspace_root=tmp_path,
        server_factory=lambda: ACPServer(config=ForgeConfig()),
        bearer_token="t" * 32,
        sandbox_idle_timeout_seconds=None,
        studio_dist_dir=dist,
    )
    with TestClient(app) as client:
        studio_csp = client.get("/").headers["Content-Security-Policy"]
        api_csp = client.get("/preview/ports").headers["Content-Security-Policy"]
    assert "frame-src http://127.0.0.1:*;" in studio_csp
    assert "frame-ancestors 'none'" in studio_csp, "Studio itself still cannot be framed"
    assert "frame-src" not in api_csp


class _SessionSandbox(_LoopbackSandbox):
    """Loopback sandbox that also tracks background commands and can stop listeners."""

    def __init__(self, ports: set[int]) -> None:
        super().__init__(ports)
        from agent_forge.sandbox.sessions import BoundedOutputSpool

        self.spool = BoundedOutputSpool()
        self.spool.append(b"x" * 40_000 + b"\nServing HTTP on 0.0.0.0 port 8000\n")
        self.cancelled: list[str] = []
        self.stopped_ports: list[int] = []

    def _snapshot(self, offset: int | None, max_bytes: int) -> Any:
        from agent_forge.sandbox.sessions import SessionSnapshot

        return SessionSnapshot(
            session_id="t1",
            command="python3 -m http.server 8000",
            running="t1" not in self.cancelled,
            exit_code=-15 if "t1" in self.cancelled else None,
            pty=False,
            page=self.spool.read(offset=offset, max_bytes=max_bytes),
            elapsed_seconds=12.5,
        )

    async def list_sessions(self) -> list[Any]:
        return [self._snapshot(offset=0, max_bytes=1)]

    async def poll_session(
        self,
        session_id: str,
        *,
        wait_seconds: float = 0.5,
        offset: int | None = None,
        max_bytes: int = 32 * 1024,
    ) -> Any:
        if session_id != "t1":
            raise KeyError(session_id)
        return self._snapshot(offset=offset, max_bytes=max_bytes)

    async def cancel_session(self, session_id: str) -> Any:
        if session_id != "t1":
            raise KeyError(session_id)
        self.cancelled.append(session_id)
        self.ports.clear()
        return self._snapshot(offset=0, max_bytes=1)

    async def stop_listener(self, port: int) -> bool:
        if port not in self.ports:
            return False
        self.stopped_ports.append(port)
        self.ports.discard(port)
        return True


@pytest.mark.asyncio
async def test_processes_tray_lists_tails_and_stops_background_commands() -> None:
    sandbox = _SessionSandbox({8000})
    forwarder = PortForwarder(_Pool({"s1": sandbox}))  # type: ignore[arg-type]
    rows = await forwarder.list_processes()
    assert rows == [
        {
            "sessionId": "s1",
            "processId": "t1",
            "command": "python3 -m http.server 8000",
            "running": True,
            "exitCode": None,
            "elapsedSeconds": 12.5,
        }
    ]
    log = await forwarder.read_log("s1", "t1", max_bytes=100)
    assert log["text"].endswith("Serving HTTP on 0.0.0.0 port 8000\n")
    assert log["truncated"] is True
    assert sandbox.spool.cursor_offset == 0, "reading logs must not move the agent's cursor"

    with pytest.raises(PreviewError, match="No background command"):
        await forwarder.read_log("s1", "nope")
    with pytest.raises(PreviewError, match="not running"):
        await forwarder.stop_process("other", "t1")

    await forwarder.stop_process("s1", "t1")
    assert sandbox.cancelled == ["t1"]
    assert (await forwarder.list_processes())[0]["running"] is False


@pytest.mark.asyncio
async def test_stop_port_stops_the_listener_and_closes_its_forward() -> None:
    server, port = await _echo_http_server()
    sandbox = _SessionSandbox({port})
    forwarder = PortForwarder(_Pool({"s1": sandbox}))  # type: ignore[arg-type]
    try:
        url = await forwarder.forward(port)
        host_port = int(url.rstrip("/").rsplit(":", 1)[1])
        await forwarder.stop_port(port)
        assert sandbox.stopped_ports == [port]
        with pytest.raises(ConnectionRefusedError):
            await asyncio.open_connection("127.0.0.1", host_port)
        with pytest.raises(PreviewError, match="Nothing in the agent sandbox listens"):
            await forwarder.stop_port(port)
    finally:
        await forwarder.close_all()
        server.close()


def test_process_routes_require_auth_and_csrf(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from agent_forge.acp.server import ACPServer
    from agent_forge.acp.ws_transport import create_acp_ws_app
    from agent_forge.config import ForgeConfig

    token = "t" * 32
    app = create_acp_ws_app(
        workspace_root=tmp_path,
        server_factory=lambda: ACPServer(config=ForgeConfig()),
        bearer_token=token,
        sandbox_idle_timeout_seconds=None,
    )
    with TestClient(app) as client:
        assert client.get("/preview/processes/s1/t1/log").status_code == 401
        session = client.post("/auth/session", headers={"Authorization": f"Bearer {token}"})
        csrf = session.json()["csrfToken"]
        assert client.get("/preview/ports").json() == {"ports": [], "processes": []}
        assert client.get("/preview/processes/s1/t1/log").status_code == 404
        assert client.post("/preview/processes/s1/t1/stop").status_code == 403
        assert client.post("/preview/stop-port", json={"port": 8000}).status_code == 403
        stop = client.post(
            "/preview/stop-port", json={"port": 8000}, headers={"X-CSRF-Token": csrf}
        )
        assert stop.status_code == 404
