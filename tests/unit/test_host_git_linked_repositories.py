"""Host git stays out of folders that are recorded as links to other repositories."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from agent_forge.acp.session_worktrees import _commit_all
from agent_forge.acp.workspace import WorkspaceBridge
from agent_forge.agent.contracts import _workspace_has_uncommitted_diff
from agent_forge.agent.verification import VerificationWorkspace
from agent_forge.agent.workspace_diff import render_workspace_diff
from agent_forge.host_git import (
    UnsafeGitCommandError,
    forget_git_dirs,
    git_argv,
    linked_repositories,
    new_linked_repositories,
    safe_git_argv,
)
from agent_forge.orchestration import WorktreeError, WorktreeManager, WorktreeState, worktree
from agent_forge.sandbox.base import protected_workspace_paths
from agent_forge.super_agent import shadow_repo
from agent_forge.super_agent.checkout_git import _commit_sync, _status_sync, _unstage_sync
from agent_forge.super_agent.checkout_snapshot import snapshot_checkout
from agent_forge.tools import git_push

_ME = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
_INNER_RUN = "status --porcelain=2"
"""What git's trace shows when it starts git inside a linked repository."""


@pytest.fixture(autouse=True)
def _clean_registry() -> Any:
    forget_git_dirs()
    yield
    forget_git_dirs()


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)  # noqa: S603, S607
    return done.stdout


def _repo(path: Path, link: str = "linked") -> Path:
    """A repository with a file and a folder recorded as a link to another repository."""
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.name", "t")
    _git(path, "config", "user.email", "t@example.invalid")
    (path / "app.txt").write_text("one\n", encoding="utf-8")
    inner = path / link
    inner.mkdir(parents=True)
    _git(inner, "init", "-q", "-b", "main")
    _git(inner, *_ME, "commit", "-q", "--allow-empty", "-m", "inner")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "base")
    # Something for a comparison to find inside the linked repository.
    (inner / "note.txt").write_text("new\n", encoding="utf-8")
    return path


def _trace(argv: list[str], cwd: Path, env: dict[str, str] | None = None) -> str:
    full = {**(env or os.environ), "GIT_TRACE": "1"}
    done = subprocess.run(argv, cwd=cwd, env=full, capture_output=True, text=True, check=False)  # noqa: S603
    return done.stderr


@pytest.mark.parametrize("command", ["status", "diff", "diff-files", "diff-index"])
def test_a_comparison_with_the_work_tree_ignores_linked_repositories(command: str) -> None:
    argv = git_argv(command, "HEAD")
    assert argv[argv.index(command) + 1] == "--ignore-submodules=all"


def test_no_hook_runs_unless_the_user_asked_for_the_command() -> None:
    assert f"core.hooksPath={os.devnull}" in git_argv("commit", "-m", "x")
    assert f"core.hooksPath={os.devnull}" not in git_argv("commit", "-m", "x", user_hooks=True)


@pytest.mark.parametrize(
    "args",
    [
        ("add", "-A"),
        ("commit", "-a", "-m", "x"),
        ("commit", "-am", "x"),
        ("commit", "--all", "-m", "x"),
        ("commit", "-m", "x", "--", "file"),
        ("describe", "--dirty"),
    ],
)
def test_forms_that_cannot_be_made_safe_are_refused(args: tuple[str, ...]) -> None:
    with pytest.raises(UnsafeGitCommandError):
        git_argv(*args)


def test_a_commit_message_is_not_read_as_an_option() -> None:
    assert git_argv("commit", "-m", "-a")[-2:] == ["-m", "-a"]
    assert git_argv("commit", "--no-verify", "-m", "all")[-1] == "all"


@pytest.mark.parametrize("link", ["linked", "su*b", "[a]", ":odd", "deep/in side"])
def test_add_keeps_a_linked_repository_out_whatever_its_name(tmp_path: Path, link: str) -> None:
    repo = _repo(tmp_path / "repo", link)
    (repo / "app.txt").write_text("two\n", encoding="utf-8")
    _git(repo / link, *_ME, "commit", "-q", "--allow-empty", "-m", "moved")

    assert linked_repositories(repo) == [link]
    subprocess.run(safe_git_argv(repo, "add", "-A"), cwd=repo, check=True)  # noqa: S603

    staged = _git(repo, "diff", "--cached", "--name-only", "--ignore-submodules=none")
    assert staged.split() == ["app.txt"]


def test_add_reads_the_links_from_the_index_it_is_given(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo")
    other = tmp_path / "other-index"
    env = {**os.environ, "GIT_INDEX_FILE": str(other)}
    _git(repo, "rm", "-q", "--cached", "linked")
    subprocess.run(["git", "read-tree", "HEAD"], cwd=repo, env=env, check=True)  # noqa: S607

    assert linked_repositories(repo) == []
    assert linked_repositories(repo, env=env) == ["linked"]
    assert ":(exclude,literal,top)linked" in safe_git_argv(repo, "add", "-A", env=env)


def test_git_starts_nothing_inside_a_linked_repository(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo")
    if _INNER_RUN not in _trace(["git", "status"], repo):
        pytest.skip("this git does not look into linked repositories for a plain status")

    for args in (
        ("status", "--porcelain"),
        ("diff", "--stat"),
        ("diff", "HEAD"),
        ("diff-files",),
        ("diff-index", "HEAD"),
        ("add", "-A"),
        ("add", "--update", "--", "."),
    ):
        assert _INNER_RUN not in _trace(safe_git_argv(repo, *args), repo), args


def test_a_commit_with_nothing_staged_starts_nothing_inside(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo")
    if _INNER_RUN not in _trace(["git", "commit", "-m", "x"], repo):
        pytest.skip("this git does not look into linked repositories for an empty commit")

    assert _INNER_RUN not in _trace(safe_git_argv(repo, "commit", "-m", "x"), repo)


def test_a_file_in_the_work_tree_cannot_turn_the_look_back_on(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo")
    if _INNER_RUN not in _trace(["git", "status"], repo):
        pytest.skip("this git does not look into linked repositories for a plain status")
    (repo / ".gitmodules").write_text(
        '[submodule "linked"]\n\tpath = linked\n\turl = ./linked\n\tignore = none\n',
        encoding="utf-8",
    )

    assert _INNER_RUN not in _trace(safe_git_argv(repo, "status", "--porcelain"), repo)
    assert _INNER_RUN not in _trace(safe_git_argv(repo, "diff"), repo)


@pytest.fixture
def stuck(monkeypatch: pytest.MonkeyPatch) -> None:
    """A repository the work made cannot be turned into plain files."""
    monkeypatch.setattr(worktree, "_remove_inner_git", lambda _root, _name: False)


@pytest.fixture
def traced(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Trace every git the code starts, however it starts it, into one file."""
    log = tmp_path / "git-trace.log"
    real = subprocess.Popen.__init__

    def _init(self: Any, args: Any, *rest: Any, **kwargs: Any) -> None:
        if isinstance(args, (list, tuple)) and args and Path(str(args[0])).name == "git":
            kwargs["env"] = {"GIT_TRACE": str(log), **(kwargs.get("env") or os.environ)}
        real(self, args, *rest, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "__init__", _init)
    return log


def _nothing_started_inside(log: Path, *expected: str) -> None:
    text = log.read_text(encoding="utf-8", errors="replace")
    for command in expected:
        assert f" {command}" in text, f"{command} was not traced"
    assert _INNER_RUN not in text


def _says_look_inside(repo: Path) -> None:
    """A work-tree file that asks git to look into the linked repository."""
    (repo / ".gitmodules").write_text(
        '[submodule "linked"]\n\tpath = linked\n\turl = ./linked\n\tignore = none\n',
        encoding="utf-8",
    )


@pytest.mark.asyncio
async def test_a_worktree_run_starts_nothing_inside_a_linked_repository(
    tmp_path: Path, traced: Path
) -> None:
    repo = _repo(tmp_path / "repo")
    manager = WorktreeManager(repo, worktrees_root=tmp_path / "wts")
    lease = await manager.create("run-linked")
    inner = lease.worktree_path / "linked"
    _git(inner, "init", "-q", "-b", "main")
    _git(inner, *_ME, "commit", "-q", "--allow-empty", "-m", "written during the run")
    (inner / "note.txt").write_text("new\n", encoding="utf-8")
    (lease.worktree_path / "app.txt").write_text("two\n", encoding="utf-8")

    assert await manager.has_changes(lease)
    assert "+two" in await manager.capture_diff(lease)
    await manager.finalize("run-linked")

    # An ordinary project with a linked repository still lands, and the link stays.
    assert lease.state == WorktreeState.COMMITTED
    assert lease.flattened == []
    assert _git(repo, "ls-tree", lease.branch, "linked") == _git(repo, "ls-tree", "main", "linked")
    _nothing_started_inside(traced, "status", "add", "commit")


def test_other_host_readers_start_nothing_inside_a_linked_repository(
    tmp_path: Path, traced: Path
) -> None:
    repo = _repo(tmp_path / "repo")
    (repo / "app.txt").write_text("two\n", encoding="utf-8")

    assert _workspace_has_uncommitted_diff(repo)
    assert "+two" in render_workspace_diff(repo)["diff_text"]
    assert snapshot_checkout(repo)

    _nothing_started_inside(traced, "status", "diff", "add")


@pytest.mark.asyncio
@pytest.mark.usefixtures("stuck")
async def test_a_repository_made_during_the_run_stops_the_commit(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo")
    manager = WorktreeManager(repo, worktrees_root=tmp_path / "wts")
    lease = await manager.create("run-new")
    made = lease.worktree_path / "made"
    made.mkdir()
    _git(made, "init", "-q", "-b", "main")
    _git(made, *_ME, "commit", "-q", "--allow-empty", "-m", "x")

    with pytest.raises(
        WorktreeError, match="created a git repository inside the project, in `made`"
    ):
        await manager.finalize("run-new")


def test_a_new_link_is_found_after_staging(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo")
    made = repo / "made"
    made.mkdir()
    _git(made, "init", "-q", "-b", "main")
    _git(made, *_ME, "commit", "-q", "--allow-empty", "-m", "x")
    subprocess.run(safe_git_argv(repo, "add", "-A"), cwd=repo, check=True, capture_output=True)  # noqa: S603

    assert new_linked_repositories(repo) == ["made"]


def test_every_sandbox_shows_the_settings_of_linked_repositories_read_only(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo")
    assert not (repo / ".git" / "modules").exists()

    protected = [rel for _, rel in protected_workspace_paths(str(repo))]

    assert ".git/modules" in protected
    assert (repo / ".git" / "modules").is_dir()


def test_switching_branches_starts_nothing_inside_a_linked_repository(
    tmp_path: Path, traced: Path
) -> None:
    repo = _repo(tmp_path / "repo")
    _git(repo, "branch", "other")
    _says_look_inside(repo)
    if _INNER_RUN not in _trace(["git", "checkout", "other"], repo):
        pytest.skip("this git does not list changes after a checkout")
    _git(repo, "checkout", "-q", "main")

    for command in ("checkout", "switch"):
        argv = safe_git_argv(repo, command, "other")
        assert argv[argv.index(command) + 1] == "--quiet"
        subprocess.run(argv, cwd=repo, check=True, capture_output=True)  # noqa: S603
        _git(repo, "checkout", "-q", "main")

    _nothing_started_inside(traced, "checkout", "switch")


def test_removing_from_the_index_must_be_forced() -> None:
    with pytest.raises(UnsafeGitCommandError):
        git_argv("rm", "--cached", "-r", "--", ".")
    with pytest.raises(UnsafeGitCommandError):
        git_argv("rm", "--cached", "--", "--force")
    assert "--force" in git_argv("rm", "--cached", "--force", "-r", "--", ".")


def test_unstaging_before_the_first_commit_starts_nothing_inside(
    tmp_path: Path, traced: Path
) -> None:
    repo = _repo(tmp_path / "repo")
    _says_look_inside(repo)
    # The state of a repository with no commit, with the link still staged.
    _git(repo, "update-ref", "-d", "HEAD")

    said = _unstage_sync(repo, [])

    assert said.startswith("Unstaged.")
    assert (repo / "app.txt").read_text(encoding="utf-8") == "one\n"
    assert (repo / "linked" / "note.txt").exists()
    _nothing_started_inside(traced, "rm", "status")


def test_the_users_own_checkout_starts_nothing_inside(tmp_path: Path, traced: Path) -> None:
    repo = _repo(tmp_path / "repo")
    _says_look_inside(repo)
    (repo / "app.txt").write_text("two\n", encoding="utf-8")

    assert "app.txt" in _status_sync(repo).text()
    assert _commit_sync(repo, "change", [], True).startswith("Committed on main")

    assert _git(repo, "show", "--stat", "--format=", "HEAD").split()[0] == "app.txt"
    _nothing_started_inside(traced, "status", "add", "diff", "commit")


@pytest.mark.asyncio
async def test_the_editor_view_starts_nothing_inside(tmp_path: Path, traced: Path) -> None:
    repo = _repo(tmp_path / "repo")
    _says_look_inside(repo)
    (repo / "app.txt").write_text("two\n", encoding="utf-8")
    bridge = WorkspaceBridge(repo)

    status = await bridge.git_status()
    await bridge.git_diff()

    assert status["is_repo"]
    assert any("app.txt" in str(entry) for entry in status["entries"])
    _nothing_started_inside(traced, "status", "diff")


def test_a_private_copy_starts_nothing_inside(tmp_path: Path, traced: Path) -> None:
    repo = _repo(tmp_path / "repo")
    _says_look_inside(repo)

    assert shadow_repo.is_git_folder(repo)
    assert "linked" not in shadow_repo._git(repo, "status", "--porcelain")
    shadow_repo._git(repo, "add", "-A")

    _nothing_started_inside(traced, "status", "add")


def test_an_independent_check_starts_nothing_inside(tmp_path: Path, traced: Path) -> None:
    repo = _repo(tmp_path / "repo")
    _says_look_inside(repo)
    _git(repo, "add", ".gitmodules")
    _git(repo, "commit", "-q", "-m", "modules")
    _says_look_inside(repo)

    with VerificationWorkspace(str(repo), "true") as workspace:
        (workspace.workspace / "app.txt").write_text("two\n", encoding="utf-8")
        patch = workspace.capture_patch()

    assert "+two" in patch
    _nothing_started_inside(traced, "clone", "checkout", "add", "diff")


@pytest.mark.asyncio
@pytest.mark.usefixtures("stuck")
async def test_after_a_refusal_the_work_can_be_committed_again(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo")
    manager = WorktreeManager(repo, worktrees_root=tmp_path / "wts")
    lease = await manager.create("run-again")
    made = lease.worktree_path / "made"
    made.mkdir()
    _git(made, "init", "-q", "-b", "main")
    (made / "kept.txt").write_text("kept\n", encoding="utf-8")
    _git(made, "add", "-A")
    _git(made, *_ME, "commit", "-q", "-m", "x")

    with pytest.raises(WorktreeError):
        await manager.finalize("run-again")
    assert "made" not in _git(lease.worktree_path, "ls-files", "--stage")
    shutil.rmtree(made / ".git")
    await manager.finalize("run-again")

    assert lease.state == WorktreeState.COMMITTED
    assert _git(repo, "show", f"{lease.branch}:made/kept.txt") == "kept\n"


def test_a_session_commit_can_be_made_again_after_a_refusal(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo")
    made = repo / "made"
    made.mkdir()
    _git(made, "init", "-q", "-b", "main")
    (made / "kept.txt").write_text("kept\n", encoding="utf-8")
    _git(made, "add", "-A")
    _git(made, *_ME, "commit", "-q", "-m", "x")

    with pytest.raises(WorktreeError):
        _commit_all(repo, "first try")
    shutil.rmtree(made / ".git")

    assert _commit_all(repo, "second try")
    assert _git(repo, "show", "HEAD:made/kept.txt") == "kept\n"


def test_a_push_runs_the_users_own_hook() -> None:
    off = f"core.hooksPath={os.devnull}"
    assert off in safe_git_argv(Path.cwd(), "push", "origin", "main")
    assert off not in safe_git_argv(Path.cwd(), "push", "origin", "main", user_hooks=True)


@pytest.mark.asyncio
async def test_the_push_tool_leaves_the_users_hooks_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, ...]] = []

    async def _exec(*argv: str, **_kwargs: Any) -> Any:
        seen.append(argv)
        raise FileNotFoundError(argv[0])

    monkeypatch.setattr(git_push.asyncio, "create_subprocess_exec", _exec)
    repo = _repo(tmp_path / "repo")
    off = f"core.hooksPath={os.devnull}"

    with pytest.raises(FileNotFoundError):
        await git_push._run_host_git(repo, "remote", "get-url", "origin")
    with pytest.raises(FileNotFoundError):
        await git_push.GitPushTool()._execute_push(repo, ["push", "origin", "main"], None)

    assert off in seen[0]
    assert off not in seen[1]


@pytest.mark.asyncio
@pytest.mark.usefixtures("stuck")
async def test_the_refusal_shows_a_folder_name_on_one_line(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo")
    manager = WorktreeManager(repo, worktrees_root=tmp_path / "wts")
    lease = await manager.create("run-name")
    made = lease.worktree_path / "ma\nde"
    made.mkdir()
    _git(made, "init", "-q", "-b", "main")
    _git(made, *_ME, "commit", "-q", "--allow-empty", "-m", "x")

    with pytest.raises(WorktreeError) as refused:
        await manager.finalize("run-name")

    assert "\n" not in str(refused.value)
