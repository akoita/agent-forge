"""Stop ends a running command, and every process it started, in a real sandbox (#901)."""

from __future__ import annotations

import asyncio
import platform
import shutil
import time
from typing import TYPE_CHECKING

import docker
import pytest
from docker.errors import DockerException
from waiting import polling

from agent_forge.agent.budget import CancellationToken
from agent_forge.agent.core import react_loop
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.llm.base import Role
from agent_forge.sandbox.base import Sandbox, SandboxConfig
from agent_forge.sandbox.bwrap import BwrapSandbox
from agent_forge.sandbox.docker import DockerSandbox
from agent_forge.testing import ScriptedModel, call, reply
from agent_forge.tools import create_default_registry

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

pytestmark = pytest.mark.integration

# A silent command with children that leave its process group or clear their environment.
SILENT = (
    "echo started; touch kept.txt; "
    "sleep 98761 & (setsid sleep 98762 &) ; (env -i sleep 98763 &) ; sleep 98764"
)


@pytest.fixture(params=["bwrap", "docker"])
async def sandbox(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Sandbox]:
    made: Sandbox
    if request.param == "bwrap":
        if platform.system() != "Linux" or shutil.which("bwrap") is None:
            pytest.skip("bubblewrap is not available")
        made = BwrapSandbox()
    else:
        try:
            docker.from_env().images.get("agent-forge-sandbox:latest")
        except DockerException:
            pytest.skip("Docker daemon or agent-forge-sandbox:latest image unavailable")
        made = DockerSandbox()
    await made.start(str(tmp_path), SandboxConfig(backend=request.param, timeout_seconds=600))
    yield made
    await made.stop()


async def _sleepers(sandbox: Sandbox) -> list[str]:
    """The test's sleeping processes: in the container, or on the host for bwrap."""
    find = (
        "for f in /proc/[0-9]*/cmdline; do (tr '\\0' ' ' < $f; echo) 2>/dev/null; done "
        "| grep -x 'sleep 9876[1-4] ' | sort"
    )
    if isinstance(sandbox, DockerSandbox):
        return (await sandbox.exec(find)).stdout.split(" \n")[:-1]
    proc = await asyncio.create_subprocess_shell(find, stdout=asyncio.subprocess.PIPE)
    return (await proc.communicate())[0].decode().split(" \n")[:-1]


async def _until_running(sandbox: Sandbox) -> None:
    for _ in polling():
        if len(set(await _sleepers(sandbox))) == 4:
            return
        await asyncio.sleep(0.1)
    pytest.fail("the command did not start its four processes")


@pytest.mark.asyncio
async def test_stop_ends_a_silent_command_and_its_children(
    sandbox: Sandbox, tmp_path: Path
) -> None:
    model = ScriptedModel(
        [call("run_shell", command=SILENT, timeout_seconds=600), reply("never reached")]
    )
    run = AgentRun(task="wait", repo_path=str(tmp_path), config=AgentConfig())
    token = CancellationToken()
    loop = asyncio.create_task(
        react_loop(run, model, create_default_registry(), sandbox, cancellation_token=token)
    )
    await _until_running(sandbox)

    asked = time.monotonic()
    token.cancel("Stopped at your request.")
    await asyncio.wait_for(loop, timeout=20)
    took = time.monotonic() - asked

    assert took < 3
    assert await _sleepers(sandbox) == []
    assert run.state is RunState.CANCELLED
    result = run.messages[-1]
    assert result.role is Role.TOOL
    assert result.is_error
    assert "started" in result.content
    assert "Stopped before it finished" in result.content
    # What the command changed before the stop stays, and the sandbox still works.
    assert (tmp_path / "kept.txt").exists()
    assert (await sandbox.exec("echo next")).stdout.strip() == "next"


@pytest.mark.asyncio
async def test_a_command_at_its_time_limit_leaves_no_process(sandbox: Sandbox) -> None:
    result = await sandbox.exec(SILENT, timeout_seconds=2)

    assert result.exit_code == 124
    assert await _sleepers(sandbox) == []


@pytest.mark.asyncio
async def test_stop_leaves_other_commands_alone(sandbox: Sandbox) -> None:
    server = await sandbox.start_session("sleep 98761", pty=False)
    running = asyncio.create_task(sandbox.exec("sleep 98762", timeout_seconds=600))
    for _ in polling():
        if len(await _sleepers(sandbox)) == 2:
            break
        await asyncio.sleep(0.1)

    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running

    assert await _sleepers(sandbox) == ["sleep 98761"]
    assert (await sandbox.poll_session(server.session_id, wait_seconds=0)).running


@pytest.mark.asyncio
async def test_a_stop_just_as_a_command_starts_leaves_no_process(sandbox: Sandbox) -> None:
    for delay_ms in range(0, 60, 4):
        running = asyncio.create_task(sandbox.exec("sleep 98761", timeout_seconds=600))
        await asyncio.sleep(delay_ms / 1000)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running

    assert await _sleepers(sandbox) == []
