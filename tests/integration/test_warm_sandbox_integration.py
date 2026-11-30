"""A dev server started in one turn still answers in the next (#356), on real sandboxes."""

from __future__ import annotations

import asyncio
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

_DOCKER_IMAGE = "agent-forge-sandbox:latest"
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
    assert not await sandbox.is_alive()
