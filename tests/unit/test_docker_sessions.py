"""Docker exec sessions against a fake Docker API backed by real sockets (#586).

``FakeDockerAPI`` hands the session manager one end of a socket pair per exec,
and the test plays the Docker daemon on the other end: it writes raw PTY bytes
or 8-byte multiplexed frames, reads what the session writes, and decides when
the exec has exited. The integration suite covers a real daemon.
"""

from __future__ import annotations

import asyncio
import socket
import struct
from typing import Any

import pytest
from docker.errors import APIError

from agent_forge.sandbox.docker_sessions import DockerSessionManager
from agent_forge.sandbox.sessions import SessionLimits


class FakeDockerAPI:
    """The slice of ``docker.APIClient`` that ``DockerSessionManager`` uses."""

    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []
        self.daemon_ends: dict[str, socket.socket] = {}
        self.exit_codes: dict[str, int | None] = {}
        self.inspect_error = False
        self.kill_scripts: list[str] = []

    def exec_create(self, container: str, cmd: list[str], **kwargs: Any) -> dict[str, str]:
        exec_id = f"exec-{len(self.created)}"
        self.created.append({"id": exec_id, "container": container, "cmd": cmd, **kwargs})
        if "kill -TERM" in cmd[-1]:
            self.kill_scripts.append(cmd[-1])
        return {"Id": exec_id}

    def exec_start(self, exec_id: str, **kwargs: Any) -> Any:
        if not kwargs.get("socket"):
            # The kill helper: the session whose PGID file it names dies.
            script = next(c["cmd"][-1] for c in self.created if c["id"] == exec_id)
            pgid_file = script.split("cat ", 1)[1].split(" ", 1)[0]
            for created in self.created:
                target = created["id"]
                hit = target != exec_id and pgid_file in created["cmd"][-1]
                if hit and self.exit_codes.get(target) is None:
                    self.exit_codes[target] = 137
                    self.daemon_ends[target].close()
            return (b"", b"")
        ours, theirs = socket.socketpair()
        self.daemon_ends[exec_id] = theirs
        self.exit_codes[exec_id] = None
        return ours

    def exec_inspect(self, exec_id: str) -> dict[str, Any]:
        if self.inspect_error:
            raise APIError("daemon gone")
        code = self.exit_codes[exec_id]
        return {"Running": code is None, "ExitCode": code}

    # Test helpers, playing the daemon.

    def last(self) -> str:
        return self.created[-1]["id"]

    def send(self, exec_id: str, data: bytes) -> None:
        self.daemon_ends[exec_id].sendall(data)

    def send_frame(self, exec_id: str, data: bytes, stream: int = 1) -> None:
        self.send(exec_id, struct.pack(">BxxxI", stream, len(data)) + data)

    def exit(self, exec_id: str, code: int) -> None:
        self.exit_codes[exec_id] = code
        self.daemon_ends[exec_id].close()


class _Client:
    def __init__(self) -> None:
        self.api = FakeDockerAPI()


@pytest.fixture
def client() -> _Client:
    return _Client()


@pytest.fixture
async def manager(client: _Client) -> Any:
    mgr = DockerSessionManager(
        client,
        container_id="c1",
        user="1000:1000",
        environment=lambda: {"HTTP_PROXY": "http://proxy:8080"},
    )
    yield mgr
    await mgr.close_all()


async def test_start_wraps_the_command_and_records_its_process_group(
    manager: DockerSessionManager, client: _Client
) -> None:
    snap = await manager.start("echo 'hi there'", initial_wait_seconds=0)
    created = client.api.created[0]
    assert created["container"] == "c1"
    assert created["user"] == "1000:1000"
    assert created["tty"] is True
    assert created["environment"] == {"HTTP_PROXY": "http://proxy:8080"}
    script = created["cmd"][2]
    assert f"/tmp/.af_sess_{snap.session_id}.pgid" in script
    assert script.endswith("exec bash -c 'echo '\"'\"'hi there'\"'\"''")
    assert snap.running is True
    assert snap.pty is True


async def test_pty_output_and_exit_code(manager: DockerSessionManager, client: _Client) -> None:
    snap = await manager.start("make", initial_wait_seconds=0)
    exec_id = client.api.last()
    client.api.send(exec_id, b"building\r\n")
    polled = await manager.poll(snap.session_id, wait_seconds=2)
    assert "building" in polled.page.text
    client.api.exit(exec_id, 2)
    done = await manager.poll(snap.session_id, wait_seconds=2)
    assert done.running is False
    assert done.exit_code == 2


async def test_framed_output_without_pty(manager: DockerSessionManager, client: _Client) -> None:
    snap = await manager.start("pytest", pty_enabled=False, initial_wait_seconds=0)
    exec_id = client.api.last()
    assert client.api.created[0]["tty"] is False
    client.api.send_frame(exec_id, b"")  # empty frames are skipped
    client.api.send_frame(exec_id, b"out ")
    # A frame split across two writes is reassembled.
    frame = struct.pack(">BxxxI", 2, 4) + b"err!"
    client.api.send(exec_id, frame[:6])
    await asyncio.sleep(0.1)
    client.api.send(exec_id, frame[6:])
    client.api.exit(exec_id, 0)
    for _ in range(40):
        snap = await manager.poll(snap.session_id, wait_seconds=0.1)
        if not snap.running:
            break
    assert snap.page.text == "out err!"
    assert snap.exit_code == 0


async def test_write_sends_input(manager: DockerSessionManager, client: _Client) -> None:
    snap = await manager.start("cat", initial_wait_seconds=0)
    exec_id = client.api.last()
    daemon = client.api.daemon_ends[exec_id]
    await manager.write(snap.session_id, "hello\n", wait_seconds=0)
    daemon.settimeout(2)
    assert daemon.recv(16) == b"hello\n"


async def test_write_after_exit_is_refused(manager: DockerSessionManager, client: _Client) -> None:
    snap = await manager.start("true", initial_wait_seconds=0)
    client.api.exit(client.api.last(), 0)
    await manager.poll(snap.session_id, wait_seconds=1)
    with pytest.raises(RuntimeError, match="already exited"):
        await manager.write(snap.session_id, "x")


async def test_cancel_kills_the_process_group(
    manager: DockerSessionManager, client: _Client
) -> None:
    snap = await manager.start("sleep 100", initial_wait_seconds=0)
    done = await manager.cancel(snap.session_id)
    assert done.running is False
    assert done.exit_code == 137
    [script] = client.api.kill_scripts
    assert f"/tmp/.af_sess_{snap.session_id}.pgid" in script
    assert 'kill -TERM -"$p"' in script
    assert 'kill -KILL -"$p"' in script


async def test_cancel_without_an_exit_code_reports_minus_nine(
    manager: DockerSessionManager, client: _Client
) -> None:
    snap = await manager.start("sleep 100", initial_wait_seconds=0)
    client.api.inspect_error = True
    client.api.exec_start = lambda *_a, **_k: (b"", b"")  # type: ignore[method-assign]
    done = await manager.cancel(snap.session_id)
    assert done.exit_code == -9


async def test_cancel_of_a_finished_session_sends_no_kill(
    manager: DockerSessionManager, client: _Client
) -> None:
    snap = await manager.start("true", initial_wait_seconds=0)
    client.api.exit(client.api.last(), 0)
    await manager.poll(snap.session_id, wait_seconds=1)
    done = await manager.cancel(snap.session_id)
    assert done.exit_code == 0
    assert client.api.kill_scripts == []


async def test_timeout_cancels_the_session(manager: DockerSessionManager, client: _Client) -> None:
    snap = await manager.start("sleep 100", max_duration_seconds=1, initial_wait_seconds=0)
    for _ in range(40):
        snap = await manager.poll(snap.session_id, wait_seconds=0.1)
        if not snap.running:
            break
    assert snap.timed_out is True
    assert snap.running is False


async def test_capacity_limit(client: _Client) -> None:
    mgr = DockerSessionManager(
        client, container_id="c1", user="u", limits=SessionLimits(max_concurrent_sessions=1)
    )
    try:
        first = await mgr.start("a", initial_wait_seconds=0)
        with pytest.raises(RuntimeError, match="Maximum concurrent terminal sessions"):
            await mgr.start("b", initial_wait_seconds=0)
        client.api.exit(client.api.last(), 0)
        await mgr.poll(first.session_id, wait_seconds=1)
        await mgr.start("c", initial_wait_seconds=0)
    finally:
        await mgr.close_all()


async def test_unknown_session(manager: DockerSessionManager) -> None:
    with pytest.raises(KeyError, match="Unknown terminal session"):
        await manager.poll("sess-nope")


async def test_inspect_error_keeps_the_session_running(
    manager: DockerSessionManager, client: _Client
) -> None:
    snap = await manager.start("x", initial_wait_seconds=0)
    client.api.inspect_error = True
    assert (await manager.poll(snap.session_id)).running is True


async def test_list_and_close_all(manager: DockerSessionManager, client: _Client) -> None:
    a = await manager.start("a", initial_wait_seconds=0)
    b = await manager.start("b", initial_wait_seconds=0)
    listed = {s.session_id: s.running for s in await manager.list_sessions()}
    assert listed == {a.session_id: True, b.session_id: True}
    await manager.close_all()
    assert all(not s.running for s in await manager.list_sessions())
    assert len(client.api.kill_scripts) == 2
