"""A dev server started in one turn still answers in the next (#356), on real sandboxes."""

from __future__ import annotations

import asyncio
import os
import platform
import shutil
from typing import TYPE_CHECKING

import pytest

from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.warm import WARM_TERMINAL_SESSION_MAX_SECONDS, WarmSandbox
from agent_forge.tools.terminal import ShellStartTool

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.integration

_DOCKER_IMAGE = os.environ.get("AGENT_FORGE_SANDBOX_IMAGE", "agent-forge-sandbox:latest")
_FETCH = (
    'python3 -c "import urllib.request as u;'
    "print(u.urlopen('http://127.0.0.1:8765/index.html', timeout=5).read().decode())\""
)


def _config_for(backend: str) -> SandboxConfig:
    if backend == "bwrap":
        if platform.system() != "Linux" or shutil.which("bwrap") is None:
            pytest.skip("bubblewrap is not available")
        # bwrap starts each command in a fresh namespace; with the network off a
        # server is unreachable from other commands, so share the host network.
        return SandboxConfig(
            backend="bwrap",
            network_enabled=True,
            timeout_seconds=30,
            session_max_duration_seconds=WARM_TERMINAL_SESSION_MAX_SECONDS,
        )
    try:
        import docker

        docker.from_env().images.get(_DOCKER_IMAGE)
    except Exception:  # noqa: BLE001 - any Docker problem means "skip"
        pytest.skip(f"Docker daemon or {_DOCKER_IMAGE} image unavailable")
    return SandboxConfig(
        backend="docker",
        image=_DOCKER_IMAGE,
        timeout_seconds=30,
        session_max_duration_seconds=WARM_TERMINAL_SESSION_MAX_SECONDS,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["docker", "bwrap"])
async def test_server_survives_between_turns_and_stops_when_idle(
    tmp_path: Path, backend: str
) -> None:
    config = _config_for(backend)
    (tmp_path / "index.html").write_text("served across turns\n", encoding="utf-8")
    warm = WarmSandbox(idle_timeout_seconds=2)

    sandbox = await warm.acquire(str(tmp_path), config)
    started = await ShellStartTool().execute(
        {"command": "python3 -m http.server 8765", "pty": False, "wait_seconds": 1.5}, sandbox
    )
    assert started.exit_code == 0, started.error
    warm.release()

    again = await warm.acquire(str(tmp_path), config)
    try:
        assert again is sandbox
        fetched = await again.exec(_FETCH)
        assert fetched.exit_code == 0, fetched.stderr
        assert "served across turns" in fetched.stdout
    finally:
        warm.release()

    await asyncio.sleep(3)
    assert warm.sandbox is None
    # The idle stop has begun, but a slow runtime may still be stopping the container.
    # Nothing is left for close() to stop: it only waits for the stop in progress.
    await warm.close()
    assert not await sandbox.is_alive()


@pytest.mark.asyncio
async def test_preview_forwards_a_server_from_a_sandbox_without_network(tmp_path: Path) -> None:
    import urllib.request

    from agent_forge.acp.preview import PortForwarder
    from agent_forge.sandbox.warm import WarmSandboxPool

    config = _config_for("docker")
    assert not config.network_enabled
    (tmp_path / "index.html").write_text("<h1>preview</h1>\n" + "x" * 100_000, encoding="utf-8")
    pool = WarmSandboxPool(idle_timeout_seconds=None)
    forwarder = PortForwarder(pool)
    lease = pool.lease("studio-session")
    try:
        sandbox = await lease.acquire(str(tmp_path), config)
        started = await ShellStartTool().execute(
            {"command": "python3 -m http.server 8765", "pty": False, "wait_seconds": 1.5}, sandbox
        )
        assert started.exit_code == 0, started.error
        lease.release()

        ports = [row["port"] for row in await forwarder.list_ports()]
        assert 8765 in ports
        url = await forwarder.forward(8765)
        for _ in range(3):  # each request is a fresh relay through docker exec
            body = await asyncio.to_thread(
                lambda: urllib.request.urlopen(url + "index.html", timeout=10).read()  # noqa: S310
            )
            assert body.startswith(b"<h1>preview</h1>")
            assert len(body) > 100_000
    finally:
        await forwarder.close_all()
        await pool.close_all()


@pytest.mark.asyncio
async def test_processes_tray_stop_frees_the_port(tmp_path: Path) -> None:
    from agent_forge.acp.preview import PortForwarder
    from agent_forge.sandbox.warm import WarmSandboxPool

    config = _config_for("docker")
    (tmp_path / "index.html").write_text("tray\n", encoding="utf-8")
    pool = WarmSandboxPool(idle_timeout_seconds=None)
    forwarder = PortForwarder(pool)
    lease = pool.lease("studio-session")
    try:
        sandbox = await lease.acquire(str(tmp_path), config)
        started = await ShellStartTool().execute(
            {"command": "python3 -u -m http.server 8765", "pty": False, "wait_seconds": 1.5},
            sandbox,
        )
        assert started.exit_code == 0, started.error
        # A server started outside the terminal tool, as `nohup ... &` would.
        detached = await sandbox.exec(
            "nohup python3 -m http.server 8766 >/tmp/s.log 2>&1 & sleep 1.5; echo started"
        )
        assert detached.exit_code == 0, detached.stderr
        lease.release()

        ports = {row["port"] for row in await forwarder.list_ports()}
        assert {8765, 8766} <= ports
        [process] = await forwarder.list_processes()
        assert process["command"] == "python3 -u -m http.server 8765"
        assert process["running"] is True
        log = await forwarder.read_log("studio-session", process["processId"])
        assert "Serving HTTP" in log["text"]

        await forwarder.stop_process("studio-session", process["processId"])
        await forwarder.stop_port(8766)
        await asyncio.sleep(0.5)
        ports = {row["port"] for row in await forwarder.list_ports()}
        assert 8765 not in ports, "stopping the command frees its port"
        assert 8766 not in ports, "stopping the port frees it"
    finally:
        await forwarder.close_all()
        await pool.close_all()
