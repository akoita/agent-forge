"""Git works in the repositories inside a folder, in real sandboxes (#984)."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

import docker
import pytest

from agent_forge.orchestration.inner_git import inner_git
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.factory import create_sandbox
from agent_forge.super_agent.shadow_repo import refresh_copy, thread_root

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from agent_forge.sandbox.base import Sandbox

pytestmark = pytest.mark.integration

_IMAGE = os.environ.get("AGENT_FORGE_SANDBOX_IMAGE", "agent-forge-sandbox:latest")
_CONFIGS = {
    "bwrap": SandboxConfig(backend="bwrap"),
    "docker": SandboxConfig(image=_IMAGE),
}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-c", "user.name=T", "-c", "user.email=t@localhost", *args],  # noqa: S607
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _available(backend: str) -> bool:
    if backend == "bwrap":
        return platform.system() == "Linux" and shutil.which("bwrap") is not None
    try:
        docker.from_env().images.get(_IMAGE)
    except docker.errors.DockerException:
        return False
    return True


@pytest.fixture
def base(tmp_path: Path) -> Path:
    for name in ("api", "libs/web app"):
        repo = tmp_path / "work" / name
        repo.mkdir(parents=True)
        _git(repo, "init", "-q")
        (repo / "app.txt").write_text(f"{name}\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "Earlier work")
    return tmp_path


@pytest.fixture(params=list(_CONFIGS))
async def running(
    request: pytest.FixtureRequest, base: Path
) -> AsyncIterator[tuple[Sandbox, Path, str]]:
    """A sandbox on a worktree of the private copy, with git data for both repositories."""
    backend = str(request.param)
    if not _available(backend):
        pytest.skip(f"{backend} is not available")
    root = thread_root(base / "work", base=base / "copies")
    refresh_copy(root)
    worktree = base / "worktree"
    _git(root, "worktree", "add", "-q", "-b", "ticket", str(worktree), "HEAD")
    before = set(Path(tempfile.gettempdir()).glob("agent-forge-git-*"))
    async with inner_git(root, "HEAD", worktree, _CONFIGS[backend]) as config:
        assert len(config.git_folders) == 2
        sandbox = create_sandbox(config)
        await sandbox.start(str(worktree), config)
        try:
            yield sandbox, worktree, backend
        finally:
            await sandbox.stop()
    # Only the empty mount point of a folder the work moved can be left.
    assert not [found for path in worktree.rglob("*/.git") for found in path.iterdir()]
    assert set(Path(tempfile.gettempdir()).glob("agent-forge-git-*")) <= before


async def _run(sandbox: Sandbox, command: str) -> str:
    result = await sandbox.exec(command)
    assert result.exit_code == 0, result.stderr
    return result.stdout.strip()


async def test_git_answers_for_each_repository(running: tuple[Sandbox, Path, str]) -> None:
    sandbox, worktree, _ = running
    for name in ("api", "libs/web app"):
        there = f'cd "/workspace/{name}" && '
        assert await _run(sandbox, there + "git status --porcelain") == ""
        assert await _run(sandbox, there + "git rev-parse --show-prefix --show-toplevel") == (
            f"/workspace/{name}"
        )
        assert await _run(sandbox, there + "git log --format=%s") == "Files as this thread started"
    await _run(sandbox, "echo more >> api/app.txt && echo new > api/new.txt")
    assert await _run(sandbox, "git status --porcelain") == "M api/app.txt\n?? api/new.txt"
    assert await _run(sandbox, "cd api && git diff --stat | tail -1") == (
        "1 file changed, 1 insertion(+)"
    )
    # What the worker commits there stays there; the files are the thread's work.
    await _run(
        sandbox,
        "cd api && git add -A && git -c user.name=a -c user.email=a@localhost commit -qm x",
    )
    assert _git(worktree, "status", "--porcelain").split() == [
        "M",
        "api/app.txt",
        "??",
        "api/new.txt",
    ]


async def test_a_renamed_or_replaced_folder_does_not_break_the_next_command(
    running: tuple[Sandbox, Path, str],
) -> None:
    sandbox, worktree, backend = running
    await _run(sandbox, "mv api moved && ln -s /usr api")
    assert "app.txt" in await _run(sandbox, "ls moved")
    assert await _run(sandbox, 'cd "libs/web app" && git status --porcelain') == ""
    if backend == "bwrap":
        assert not Path("/usr/.git").exists()
        assert (worktree / "api").is_symlink()
        _git(worktree, "add", "-A")
        assert "moved/app.txt" in _git(worktree, "ls-files").split()
