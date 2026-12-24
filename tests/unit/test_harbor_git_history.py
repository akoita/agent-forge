"""Tests for hiding later Git history from the agent during a Harbor trial."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest

from plugins.harbor_adapter.git_history import hide_git_history, restore_git_objects

if TYPE_CHECKING:
    from pathlib import Path


@dataclass
class _Res:
    stdout: str
    stderr: str
    return_code: int


class HostEnv:
    """Runs commands on the host in *workdir*, like a container whose paths are the host's."""

    def __init__(self, workdir: Path) -> None:
        self.workdir = workdir

    async def exec(self, command: str, timeout_sec: int | None = None, **_: object) -> _Res:
        proc = await asyncio.to_thread(
            subprocess.run,
            ["bash", "-c", command],
            cwd=self.workdir,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        return _Res(proc.stdout, proc.stderr, proc.returncode)

    async def upload_file(self, source_path: Path | str, target_path: str) -> None:
        shutil.copyfile(source_path, target_path)

    async def download_file(self, source_path: str, target_path: Path | str) -> None:
        shutil.copyfile(source_path, target_path)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@pytest.fixture
def repo_with_future_fix(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "app"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "a.py").write_text("bug = True\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "a.py").write_text("bug = False\n")
    _git(repo, "commit", "-qam", "the fix")
    fix = _git(repo, "rev-parse", "HEAD")
    _git(repo, "tag", "v1")
    # A clone's symbolic origin/HEAD must not break the prune.
    _git(repo, "update-ref", "refs/remotes/origin/main", fix)
    _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    _git(repo, "checkout", "-q", "--detach", base)
    return repo, base, fix


def _has_object(repo: Path, sha: str) -> bool:
    res = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), "cat-file", "-e", sha],  # noqa: S607
        check=False,
    )
    return res.returncode == 0


@pytest.mark.asyncio
async def test_future_commit_is_hidden_then_restored(
    repo_with_future_fix: tuple[Path, str, str], tmp_path: Path
) -> None:
    repo, base, fix = repo_with_future_fix
    env = HostEnv(repo)

    hidden = await hide_git_history(env, tmp_path / "host")
    assert hidden is not None
    assert (hidden.commits_before, hidden.commits_after) == (2, 1)
    assert not _has_object(repo, fix)
    assert _git(repo, "for-each-ref") == ""
    assert _git(repo, "rev-parse", "HEAD") == base

    # The agent edits and commits while history is hidden.
    (repo / "a.py").write_text("bug = None\n")
    _git(repo, "commit", "-qam", "agent change")
    agent_head = _git(repo, "rev-parse", "HEAD")

    await restore_git_objects(env, hidden)
    assert _has_object(repo, fix)
    assert _git(repo, "rev-parse", "HEAD") == agent_head
    assert _git(repo, "show", f"{fix}:a.py") == "bug = False"
    assert not hidden.host_tar.exists()


@pytest.mark.asyncio
async def test_branch_checked_out_at_head_is_kept(tmp_path: Path) -> None:
    repo = tmp_path / "app"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "f").write_text("x")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "one")
    _git(repo, "branch", "later")

    hidden = await hide_git_history(HostEnv(repo), tmp_path / "host")
    assert hidden is not None
    assert _git(repo, "for-each-ref", "--format=%(refname)") == "refs/heads/main"


@pytest.mark.asyncio
async def test_non_repository_is_left_alone(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    assert await hide_git_history(HostEnv(plain), tmp_path / "host") is None


@pytest.mark.asyncio
async def test_restore_does_not_depend_on_cp(
    repo_with_future_fix: tuple[Path, str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BusyBox ``cp -Rn`` copies nothing into an existing tree and exits 0."""
    repo, _base, fix = repo_with_future_fix
    env = HostEnv(repo)
    hidden = await hide_git_history(env, tmp_path / "host")
    assert hidden is not None

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "cp").write_text("#!/bin/sh\nexit 0\n")
    (fake_bin / "cp").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}:{os.environ['PATH']}")

    await restore_git_objects(env, hidden)
    assert _has_object(repo, fix)


@pytest.mark.asyncio
async def test_incomplete_restore_raises(
    repo_with_future_fix: tuple[Path, str, str], tmp_path: Path
) -> None:
    repo, _base, _fix = repo_with_future_fix
    env = HostEnv(repo)
    hidden = await hide_git_history(env, tmp_path / "host")
    assert hidden is not None
    # A copy that lost the later commits: archive the pruned objects instead.
    subprocess.run(  # noqa: S603
        ["tar", "-C", str(repo), "-cf", str(hidden.host_tar), ".git/objects"],  # noqa: S607
        check=True,
    )

    with pytest.raises(RuntimeError, match="original refs readable"):
        await restore_git_objects(env, hidden)
