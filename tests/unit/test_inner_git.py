"""Repositories inside a folder keep working git commands in a thread (#984)."""

from __future__ import annotations

import asyncio
import os
import stat
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from agent_forge.agent.approvals import ApprovalGate
from agent_forge.agent.memory import RepoMemoryStore
from agent_forge.agent.models import AgentConfig, RunState
from agent_forge.host_programs import sandbox_can_write
from agent_forge.orchestration import inner_git as module
from agent_forge.orchestration.inner_git import describe_repositories, inner_git
from agent_forge.orchestration.super_agent import Ticket, TicketKind
from agent_forge.orchestration.super_agent_work import (
    SubagentTicketWorker,
    TicketExecutionContext,
    verify_patch_independently,
)
from agent_forge.sandbox import live_workspaces
from agent_forge.sandbox.base import ExecResult, SandboxConfig
from agent_forge.sandbox.git_folders import is_folder_name, ready_git_folders
from agent_forge.super_agent import shadow_repo
from agent_forge.super_agent.shadow_repo import (
    copy_notes,
    refresh_copy,
    repositories_in,
    thread_root,
)
from agent_forge.tools.base import ToolRegistry

_BWRAP = SandboxConfig(backend="bwrap")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-c", "user.name=T", "-c", "user.email=t@localhost", *args],  # noqa: S607
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _repository(path: Path, text: str) -> None:
    path.mkdir(parents=True)
    _git(path, "init", "-q")
    (path / "app.txt").write_text(text)
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "secret plan")


@pytest.fixture
def temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The computer's temporary folder, so a folder left behind is seen."""
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    monkeypatch.setattr(module, "_swept", False)
    return folder


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """The private copy of a folder that holds two repositories, one inside the other."""
    folder = tmp_path / "work"
    _repository(folder / "shop", "shop\n")
    _repository(folder / "shop" / "vendor" / "lib", "lib\n")
    (folder / "notes.txt").write_text("notes\n")
    copy = thread_root(folder, base=tmp_path / "copies")
    refresh_copy(copy)
    return copy


@pytest.fixture
def worktree(root: Path, tmp_path: Path) -> Path:
    path = tmp_path / "worktree"
    _git(root, "worktree", "add", "-q", "--detach", str(path), "HEAD")
    return path


class TestRecord:
    def test_the_copy_says_which_folders_are_repositories(self, root: Path) -> None:
        notes = copy_notes(root)
        assert notes is not None
        assert notes.repositories == ["shop", "shop/vendor/lib"]
        assert repositories_in(root) == ("shop", "shop/vendor/lib")
        assert not list(root.rglob("*/.git"))

    def test_the_record_survives_a_restart_and_lies_outside_the_copy(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(shadow_repo, "_NOTES", {})
        assert repositories_in(root) == ("shop", "shop/vendor/lib")
        assert not [path for path in root.rglob("*") if "repositories.json" in path.name]

    def test_it_follows_the_users_folder(self, root: Path, tmp_path: Path) -> None:
        marker = tmp_path / "work" / "shop" / "vendor" / "lib" / ".git"
        marker.rename(tmp_path / "elsewhere")
        refresh_copy(root)
        assert repositories_in(root) == ("shop",)

    def test_a_linked_worktree_counts_and_a_link_does_not(self, root: Path, tmp_path: Path) -> None:
        folder = tmp_path / "work"
        _git(folder / "shop", "worktree", "add", "-q", str(folder / "trial"))
        (folder / "linked").mkdir()
        (folder / "linked" / ".git").symlink_to(folder / "shop" / ".git")
        (folder / "empty" / ".git").mkdir(parents=True)
        refresh_copy(root)
        assert repositories_in(root) == ("shop", "shop/vendor/lib", "trial")

    def test_only_a_private_copy_has_a_record(self, tmp_path: Path) -> None:
        project = tmp_path / "project"
        _repository(project, "x")
        (tmp_path / "project.repositories.json").write_text('["src"]')
        assert repositories_in(project) == ()

    @pytest.mark.parametrize("text", ["", "{", '{"a": 1}', "[1, null]"])
    def test_an_unreadable_record_names_nothing(self, root: Path, text: str) -> None:
        root.with_name(f"{root.name}.repositories.json").write_text(text)
        assert repositories_in(root) == ()


class TestFolders:
    async def test_each_repository_is_one_clean_commit_of_the_start(
        self, root: Path, worktree: Path, temp: Path
    ) -> None:
        # What a worktree holds never reaches the objects.
        (worktree / "shop" / "app.txt").write_text("changed\n")
        async with inner_git(root, "HEAD", worktree, _BWRAP) as config:
            assert list(config.git_folders) == ["shop", "shop/vendor/lib"]
            for name, text in (("shop", "shop"), ("shop/vendor/lib", "lib")):
                git_dir = config.git_folders[name]
                assert _git(root, f"--git-dir={git_dir}", "show", "main:app.txt") == text
                assert _git(root, f"--git-dir={git_dir}", "rev-list", "--all", "--count") == "1"
                assert _git(root, f"--git-dir={git_dir}", "remote") == ""
                assert "secret plan" not in _git(root, f"--git-dir={git_dir}", "log")
                assert not (Path(git_dir) / "hooks").exists()
                _git(root, f"--git-dir={git_dir}", "fsck", "--strict")
            changed = _git(
                worktree,
                f"--git-dir={config.git_folders['shop']}",
                "--work-tree=shop",
                "status",
                "-s",
            )
            assert changed == "M app.txt"
            holder = Path(config.git_folders["shop"]).parents[1]
            assert holder.parent == temp
            assert stat.S_IMODE(holder.stat().st_mode) == 0o700
        assert list(temp.iterdir()) == []

    async def test_two_sandboxes_never_share_a_folder(
        self, root: Path, worktree: Path, temp: Path
    ) -> None:
        async with (
            inner_git(root, "HEAD", worktree, _BWRAP) as one,
            inner_git(root, "HEAD", worktree, _BWRAP) as two,
        ):
            assert not set(one.git_folders.values()) & set(two.git_folders.values())

    async def test_mount_points_are_removed_and_the_work_is_kept(
        self, root: Path, worktree: Path, temp: Path
    ) -> None:
        async with inner_git(root, "HEAD", worktree, _BWRAP) as config:
            assert len(ready_git_folders(str(worktree), config.git_folders)) == 2
            assert (worktree / "shop" / ".git").is_dir()
        assert not list(worktree.rglob("*/.git"))
        assert _git(worktree, "status", "--porcelain") == ""

    async def test_a_folder_the_revision_lacks_is_left_out(
        self, root: Path, worktree: Path, tmp_path: Path, temp: Path
    ) -> None:
        before = _git(root, "rev-parse", "HEAD")
        _repository(tmp_path / "work" / "later", "later\n")
        refresh_copy(root)
        async with inner_git(root, before, worktree, _BWRAP) as config:
            assert "later" not in config.git_folders
        async with inner_git(root, "HEAD", worktree, _BWRAP) as config:
            assert "later" in config.git_folders

    async def test_their_number_is_limited(
        self, root: Path, worktree: Path, temp: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(module, "MAX_REPOSITORIES", 1)
        async with inner_git(root, "HEAD", worktree, _BWRAP) as config:
            assert list(config.git_folders) == ["shop"]

    @pytest.mark.parametrize("backend", ["seatbelt", "remote"])
    async def test_a_backend_without_mounts_gets_none(
        self, root: Path, worktree: Path, temp: Path, backend: str
    ) -> None:
        async with inner_git(root, "HEAD", worktree, SandboxConfig(backend=backend)) as config:
            assert config.git_folders == {}
        assert list(temp.iterdir()) == []

    async def test_a_project_that_is_a_repository_gets_none(
        self, tmp_path: Path, temp: Path
    ) -> None:
        project = tmp_path / "project"
        _repository(project, "x")
        async with inner_git(project, "HEAD", project, _BWRAP) as config:
            assert config.git_folders == {}

    async def test_work_goes_on_when_they_cannot_be_made(
        self, root: Path, worktree: Path, temp: Path
    ) -> None:
        async with inner_git(root, "no-such-revision", worktree, _BWRAP) as config:
            assert config.git_folders == {}
        assert list(temp.iterdir()) == []

    async def test_an_error_in_the_work_still_deletes_them(
        self, root: Path, worktree: Path, temp: Path
    ) -> None:
        with pytest.raises(RuntimeError, match="stopped"):
            async with inner_git(root, "HEAD", worktree, _BWRAP):
                raise RuntimeError("stopped")
        assert list(temp.iterdir()) == []

    async def test_a_start_cancelled_while_they_are_made_leaves_nothing(
        self, root: Path, worktree: Path, temp: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        making, go_on = threading.Event(), threading.Event()
        build = module._build

        def _slow(*args: Any) -> str:
            making.set()
            go_on.wait(10)
            return build(*args)

        monkeypatch.setattr(module, "_build", _slow)

        async def _start() -> None:
            async with inner_git(root, "HEAD", worktree, _BWRAP):
                pytest.fail("it was cancelled")

        task = asyncio.create_task(_start())
        await asyncio.to_thread(making.wait, 10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert list(temp.iterdir())
        go_on.set()
        async with asyncio.timeout(10):
            while list(temp.iterdir()):
                await asyncio.sleep(0.01)

    async def test_a_link_left_in_them_is_not_followed(
        self, root: Path, worktree: Path, temp: Path, tmp_path: Path
    ) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("keep")
        async with inner_git(root, "HEAD", worktree, _BWRAP) as config:
            (Path(config.git_folders["shop"]) / "link").symlink_to(outside)
        assert (outside / "keep.txt").read_text() == "keep"
        assert list(temp.iterdir()) == []


class _Sandbox:
    """Records what a sandbox is asked to show; its command writes to the git data."""

    def __init__(self, config: SandboxConfig, seen: list[dict[str, str]]) -> None:
        self._config, self._seen = config, seen

    async def start(self, repo_path: str, config: SandboxConfig) -> None:
        assert config is self._config
        self._seen.append(dict(config.git_folders))
        assert len(ready_git_folders(os.path.realpath(repo_path), config.git_folders)) == 2

    async def exec(self, command: str, **_options: object) -> ExecResult:
        folder = Path(self._config.git_folders["shop"])
        assert not (folder / "written").exists()
        (folder / "written").write_text(command)
        return ExecResult(0, "", "")

    async def stop(self) -> None:
        """Nothing runs."""


class TestTickets:
    async def test_the_worker_and_the_check_get_folders_of_their_own(
        self, root: Path, worktree: Path, temp: Path
    ) -> None:
        seen: list[dict[str, str]] = []
        prompts: list[str] = []
        RepoMemoryStore(root).add("Tests need the database.")

        async def _loop(run: Any, _llm: Any, _tools: Any, sandbox: Any, **_kwargs: Any) -> Any:
            prompts.append(run.config.system_prompt)
            await sandbox.exec("work")
            run.state = RunState.COMPLETED
            return run

        def _factory(config: SandboxConfig) -> Any:
            return _Sandbox(config, seen)

        ticket = Ticket(parent_input_id="i", title="t", goal="g", kind=TicketKind.IMPLEMENT)
        worker = SubagentTicketWorker(
            parent_config=AgentConfig(),
            sandbox_config=_BWRAP,
            llm_factory=AsyncMock,
            sandbox_factory=_factory,
            parent_tools=ToolRegistry(),
            react_loop_fn=_loop,
            repo_root=root,
        )
        context = TicketExecutionContext(
            ticket=ticket,
            worktree_path=worktree,
            branch="b",
            base_revision=_git(root, "rev-parse", "HEAD"),
            attempt=1,
            approval_gate=ApprovalGate(mode="auto"),
        )
        assert (await worker(context)).success
        assert "of their own: shop, shop/vendor/lib." in prompts[0]
        # The notes come from the user's folder: this copy of it has none.
        assert "Tests need the database." in prompts[0]
        checked = await verify_patch_independently(
            repo_root=root,
            base_revision=context.base_revision,
            patch="",
            allow_empty=True,
            ticket=ticket,
            verify_command="true",
            sandbox_config=_BWRAP,
            sandbox_factory=_factory,
        )
        assert checked.passed, checked.summary
        assert len(seen) == 2
        assert not set(seen[0].values()) & set(seen[1].values())
        assert not list(worktree.rglob("*/.git"))
        assert list(temp.iterdir()) == []

    async def test_a_read_only_worker_gets_none(self, root: Path, temp: Path) -> None:
        seen: list[SandboxConfig] = []

        class _StopError(Exception):
            pass

        def _factory(config: SandboxConfig) -> Any:
            seen.append(config)
            raise _StopError

        worker = SubagentTicketWorker(
            parent_config=AgentConfig(),
            sandbox_config=_BWRAP,
            llm_factory=AsyncMock,
            sandbox_factory=_factory,
            parent_tools=ToolRegistry(),
            repo_root=root,
        )
        ticket = Ticket(parent_input_id="i", title="t", goal="g", kind=TicketKind.RESEARCH)
        context = TicketExecutionContext(
            ticket=ticket,
            worktree_path=root,
            branch="",
            base_revision="HEAD",
            attempt=1,
            approval_gate=ApprovalGate(mode="auto"),
        )
        with pytest.raises(_StopError):
            await worker(context)
        assert seen[0].git_folders == {}
        assert not list(root.rglob("*/.git"))


class TestPlace:
    def test_no_place_inside_a_workspace(self, temp: Path, tmp_path: Path) -> None:
        state = os.path.realpath(live_workspaces.records_dir().parent)
        assert list(live_workspaces.private_parents([])) == [str(temp), state]
        assert list(live_workspaces.private_parents([str(temp)])) == [state]
        assert str(temp) not in list(live_workspaces.private_parents([str(tmp_path)]))

    @pytest.mark.parametrize("recorded", [False, True])
    async def test_never_in_the_users_folder_or_one_a_sandbox_may_write_later(
        self,
        root: Path,
        worktree: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        recorded: bool,
    ) -> None:
        project = tmp_path / "other" if recorded else tmp_path / "work"
        inside = project / "tmp"
        inside.mkdir(parents=True)
        monkeypatch.setattr(tempfile, "tempdir", str(inside))
        state = tmp_path / "state"
        monkeypatch.setattr(live_workspaces, "records_dir", lambda: state / "sandboxes")
        monkeypatch.setattr(module, "_swept", False)
        if recorded:
            sandbox_can_write(project)
        async with inner_git(root, "HEAD", worktree, _BWRAP) as config:
            assert len(config.git_folders) == 2
            assert all(Path(p).is_relative_to(state) for p in config.git_folders.values())
            assert list(inside.iterdir()) == []

    async def test_none_where_they_could_not_be_deleted(
        self, root: Path, worktree: Path, temp: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(module.shutil.rmtree, "avoids_symlink_attacks", False)
        async with inner_git(root, "HEAD", worktree, _BWRAP) as config:
            assert config.git_folders == {}
        assert list(temp.iterdir()) == []

    async def test_folders_of_a_dead_process_are_deleted_once(
        self, root: Path, worktree: Path, temp: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for name, owner in (("dead", "gone"), ("live", "here")):
            (temp / f"agent-forge-git-{name}").mkdir()
            (temp / f"agent-forge-git-{name}" / "owner").write_text(owner)
        (temp / "agent-forge-git-bare").mkdir()
        (temp / "agent-forge-git-link").symlink_to(temp / "agent-forge-git-dead")
        monkeypatch.setattr(module, "owner_is_gone", lambda owner: owner == "gone")
        async with inner_git(root, "HEAD", worktree, _BWRAP):
            pass
        left = sorted(path.name for path in temp.iterdir())
        assert left == ["agent-forge-git-bare", "agent-forge-git-link", "agent-forge-git-live"]


class TestMountPoints:
    def test_a_link_a_file_or_nothing_is_left_out(self, tmp_path: Path) -> None:
        space, outside = tmp_path / "space", tmp_path / "outside"
        for folder in (space / "good", space / "file", space / "inner-link", outside / "sub"):
            folder.mkdir(parents=True)
        (space / "file" / ".git").write_text("gitdir: elsewhere")
        (space / "inner-link" / ".git").symlink_to(outside)
        (space / "link").symlink_to(outside)
        names = ["good", "file", "inner-link", "link", "link/sub", "missing", "../outside"]
        ready = ready_git_folders(str(space), dict.fromkeys(names, "/source"))
        assert ready == [("good", "/source")]
        assert sorted(path.name for path in outside.rglob("*")) == ["sub"]

    @pytest.mark.parametrize("name", ["", "/a", "a/", "a//b", ".", "../a", "a/.git", "a\nb"])
    def test_unsafe_names(self, name: str) -> None:
        assert not is_folder_name(name)


class TestNote:
    def test_it_says_what_git_shows(self, root: Path) -> None:
        note = describe_repositories(root, ["shop"])
        assert "of their own: shop." in note
        assert "no git data in your sandbox: shop/vendor/lib." in note
        assert describe_repositories(None, []) == ""
