"""New editor settings and hooks are held when real sandboxed commands create them."""

from __future__ import annotations

import asyncio
import os
import shutil
from typing import TYPE_CHECKING, Any

import pytest
from waiting import polling

from agent_forge import held_files
from agent_forge.agent.approvals import KEEP_NEW_FILES, ApprovalGate, ApprovalRequest
from agent_forge.agent.core import react_loop
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.sandbox.base import Sandbox, SandboxConfig
from agent_forge.sandbox.bwrap import BwrapSandbox
from agent_forge.sandbox.docker import DockerSandbox
from agent_forge.testing import ScriptedModel, call, init_repo, reply
from agent_forge.tools import create_default_registry

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.integration
needs_bwrap = pytest.mark.skipif(shutil.which("bwrap") is None, reason="needs bubblewrap")
_DOCKER_IMAGE = os.environ.get("AGENT_FORGE_SANDBOX_IMAGE", "agent-forge-sandbox:latest")


async def _run(
    repo: Path, *scripts: str, keep: bool | None, sandbox: Sandbox | None = None
) -> tuple[AgentRun, list[Any]]:
    """Run commands in a real sandbox; ``keep`` None means nobody is there."""
    cards: list[Any] = []

    async def person(request: ApprovalRequest) -> bool:
        if request.tool_name != KEEP_NEW_FILES:
            return True
        cards.append(request.arguments)
        return bool(keep)

    started = sandbox is not None
    if sandbox is None:
        sandbox = BwrapSandbox()
        await sandbox.start(str(repo), SandboxConfig(backend="bwrap"))
    run = AgentRun(
        task="t",
        repo_path=str(repo),
        config=AgentConfig(model="scripted", context_enabled=False),
    )
    steps = []
    for number, text in enumerate(scripts):
        # In scripts of the project, as a build would do it.
        (repo / f"step{number}.sh").write_text(text)
        steps.append(call("run_shell", command=f"sh step{number}.sh"))
    model = ScriptedModel([*steps, reply("done")])
    gate = ApprovalGate(mode="prompt", callback=None if keep is None else person)
    try:
        await react_loop(run, model, create_default_registry(), sandbox, approval_gate=gate)
    finally:
        if not started:
            await sandbox.stop()
    assert run.state is RunState.COMPLETED
    return run, cards


_MAKE = "mkdir .vscode && echo '{}' > .vscode/tasks.json && echo ok > made.txt"


@needs_bwrap
@pytest.mark.parametrize("keep", [None, False])
async def test_new_files_leave_the_project(tmp_path: Path, keep: bool | None) -> None:
    repo = init_repo(tmp_path / "project", {"README.md": "hello\n"})
    _, cards = await _run(repo, _MAKE, keep=keep)
    assert len(cards) == (0 if keep is None else 1)
    assert not (repo / ".vscode").exists()
    assert (repo / "made.txt").read_text() == "ok\n"
    assert [held.paths for held in held_files.list_held(repo)] == [[".vscode/tasks.json"]]


@needs_bwrap
async def test_kept_files_are_read_only_afterwards(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "project", {"README.md": "hello\n"})
    _, cards = await _run(repo, _MAKE, keep=True)
    assert cards[0]["content"] == {".vscode/tasks.json": "{}\n"}
    assert (repo / ".vscode/tasks.json").read_text() == "{}\n"
    run, cards = await _run(repo, "echo changed > .vscode/tasks.json", keep=True)
    assert run.tool_invocations[0].result.exit_code != 0
    assert cards == []
    assert (repo / ".vscode/tasks.json").read_text() == "{}\n"


@needs_bwrap
@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores the rights this is about")
async def test_a_closed_project_folder_does_not_keep_new_files_in(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "project", {"README.md": "hello\n"})
    try:
        _, cards = await _run(repo, f"{_MAKE} && chmod 555 .", keep=False)
        assert repo.stat().st_mode & 0o7777 == 0o555
    finally:
        repo.chmod(0o755)
    assert [card["paths"] for card in cards] == [[".vscode/tasks.json"]]
    assert not (repo / ".vscode").exists()
    assert (repo / "made.txt").read_text() == "ok\n"


async def test_docker_holds_what_it_did_not_mount(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "project", {"README.md": "hello\n"})
    (repo / ".idea").mkdir()
    (repo / ".idea/mine.xml").write_text("mine")
    sandbox = DockerSandbox()
    await sandbox.start(str(repo), SandboxConfig(image=_DOCKER_IMAGE))
    try:
        assert sandbox.read_only_paths is not None
        assert {".idea", ".git/config", ".git/hooks"} <= sandbox.read_only_paths
        assert ".vscode" not in sandbox.read_only_paths
        # Kept once, then changed: the container started before the folder existed.
        change = "echo changed > .vscode/tasks.json"
        _, cards = await _run(repo, _MAKE, change, keep=True, sandbox=sandbox)
        shown = [card["content"][".vscode/tasks.json"] for card in cards]
        assert shown == ["{}\n", "changed\n"]

    finally:
        await sandbox.stop()
    assert (repo / ".idea/mine.xml").read_text() == "mine"


@pytest.mark.skipif(
    os.environ.get("AGENT_FORGE_SANDBOX_RUNTIME", "").startswith("runsc"),
    reason="gVisor does not show Docker the processes of a container",
)
async def test_docker_says_what_still_runs(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "project", {"README.md": "hello\n"})
    sandbox = DockerSandbox()
    await sandbox.start(str(repo), SandboxConfig(image=_DOCKER_IMAGE))
    try:
        await _run(repo, _MAKE, keep=True, sandbox=sandbox)
        # Nothing is left running, so what appears between turns is the user's.
        assert await sandbox.commands_left() is False
        (repo / ".vscode/mine.json").write_text("mine")
        _, cards = await _run(repo, "true", keep=False, sandbox=sandbox)
        assert cards == []
        assert (repo / ".vscode/mine.json").read_text() == "mine"

        # A process that outlives its turn is seen, and what it leaves is held.
        later = "(sleep 2; echo 1 > .vscode/late.json; touch done) >/dev/null 2>&1 &"
        await _run(repo, later, keep=False, sandbox=sandbox)
        assert await sandbox.commands_left() is True
        for _ in polling():
            if (repo / "done").exists():
                break
            await asyncio.sleep(0.05)
        _, cards = await _run(repo, "true", keep=False, sandbox=sandbox)
        assert [card["paths"] for card in cards] == [[".vscode/late.json"]]
    finally:
        await sandbox.stop()
