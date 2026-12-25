"""Checkpoints and ``/check`` read a copy that running commands cannot change."""

from __future__ import annotations

import os
import subprocess
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from agent_forge import still_copy
from agent_forge.agent import chat_check, inner_repositories, verification
from agent_forge.agent.checkpoint import load_checkpoint, save_checkpoint, tell_lost_changes
from agent_forge.agent.frozen_spec import FrozenSpec, SpecCheck
from agent_forge.agent.models import AgentConfig, AgentRun
from agent_forge.agent.verification import VerificationWorkspace
from agent_forge.config import ForgeConfig
from agent_forge.llm.base import Message, Role, ToolCall
from agent_forge.still_copy import CopyLimitError, copy_files
from agent_forge.testing import init_repo

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path


# --- the copy -----------------------------------------------------------------


@pytest.fixture
def folders(tmp_path: Path) -> tuple[Path, Path]:
    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    target.mkdir()
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere/note.txt").write_text("not in the project")
    return source, target


def _names(folder: Path) -> list[str]:
    return sorted(str(path.relative_to(folder)) for path in folder.rglob("*"))


def test_files_rights_and_links_are_copied(folders: tuple[Path, Path]) -> None:
    source, target = folders
    (source / "src").mkdir()
    (source / "src/run.sh").write_text("#!/bin/sh\n")
    (source / "src/run.sh").chmod(0o4755)
    (source / "link").symlink_to("../elsewhere")
    for hidden in (source / ".GIT", source / "src/.git"):
        hidden.mkdir()
    (source / ".GIT/config").write_text("")
    (source / "src/.git/HEAD").write_text("")
    os.mkfifo(source / "pipe")

    names = [
        "src/run.sh",
        "link",
        ".GIT/config",
        "src/.git/HEAD",
        "pipe",
        "src",
        "missing",
        "link/note.txt",
        "../elsewhere/x",
    ]
    assert copy_files(source, target, names) == ["src/run.sh", "link"]

    assert _names(target) == ["link", "src", "src/run.sh"]
    assert os.readlink(target / "link") == "../elsewhere"
    assert (target / "src/run.sh").stat().st_mode & 0o7777 == 0o755
    (source / "src/run.sh").write_text("changed")
    assert (target / "src/run.sh").read_text() == "#!/bin/sh\n"


def _when_opened(monkeypatch: pytest.MonkeyPatch, name: str, act: Callable[[], None]) -> None:
    """Call *act* once, just before something opens *name*."""
    real_open = os.open
    waiting = [act]

    def _open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if path == name and waiting:
            waiting.pop()()
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", _open)


@pytest.mark.parametrize("kind", ["folder", "file"])
def test_what_is_replaced_during_the_copy_is_left_out(
    folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    source, target = folders
    elsewhere = source.parent / "elsewhere"
    entry = source / "moving"
    if kind == "folder":
        entry.mkdir()
        (entry / "note.txt").write_text("mine")
    else:
        entry.write_text("mine")

    def _replace() -> None:
        entry.rename(source.parent / "before")
        entry.symlink_to(elsewhere if kind == "folder" else elsewhere / "note.txt")

    _when_opened(monkeypatch, "moving", _replace)
    name = "moving/note.txt" if kind == "folder" else "moving"

    assert copy_files(source, target, [name]) == []
    assert entry.is_symlink()
    assert _names(target) == []


def test_a_file_that_grows_is_copied_up_to_its_size_when_opened(
    folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    source, target = folders
    log = source / "log"
    log.write_bytes(b"x" * 100)
    real_read = os.read

    def _read(descriptor: int, count: int) -> bytes:
        with log.open("ab") as more:
            more.write(b"y" * 100)
        return real_read(descriptor, count)

    monkeypatch.setattr(still_copy.os, "read", _read)

    assert copy_files(source, target, ["log"]) == ["log"]
    assert (target / "log").read_bytes() == b"x" * 100


def test_a_sparse_file_over_the_limit_is_not_written_out(folders: tuple[Path, Path]) -> None:
    source, target = folders
    with (source / "sparse").open("wb") as sparse:
        sparse.truncate(1 << 40)

    with pytest.raises(CopyLimitError, match="256 MB"):
        copy_files(source, target, ["sparse"])
    assert _names(target) == []


@pytest.mark.parametrize(
    ("limit", "value"), [("MAX_FILES", 1), ("MAX_BYTES", 5), ("MAX_SECONDS", -1.0)]
)
def test_the_total_is_limited(
    folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, limit: str, value: float
) -> None:
    source, target = folders
    for name in ("a", "b"):
        (source / name).write_text("1234")
    monkeypatch.setattr(still_copy, limit, value)

    with pytest.raises(CopyLimitError):
        copy_files(source, target, ["a", "b"])


# --- checkpoints --------------------------------------------------------------


def _git(folder: Path, *args: str) -> None:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    subprocess.run(["git", *identity, *args], cwd=folder, check=True, capture_output=True)  # noqa: S603, S607


def _project(folder: Path) -> Path:
    repo = init_repo(
        folder,
        {
            ".gitignore": "build/\n*.log\n",
            "edited.txt": "one\n",
            "deleted.txt": "gone\n",
            "moved.txt": "a long enough line to be seen as the same file\n",
            "tool.sh": "#!/bin/sh\n",
            "was_folder/a.txt": "a\n",
            "was_file": "file\n",
            "to_link/b.txt": "b\n",
            "same.txt": "same\n",
        },
    )
    (repo / "build").mkdir()
    (repo / "build/tracked.txt").write_text("first\n")
    _git(repo, "add", "-f", "build/tracked.txt")
    _git(repo, "commit", "-m", "tracked")
    return repo


def _change(root: Path) -> None:
    """Make every kind of change in *root*."""
    (root / "edited.txt").write_text("two\n")
    (root / "deleted.txt").unlink()
    (root / "moved.txt").rename(root / "new name é.txt")
    (root / "tool.sh").chmod(0o755)
    (root / "data.bin").write_bytes(bytes(range(256)))
    (root / "link").symlink_to(root.parent)
    (root / "was_folder/a.txt").unlink()
    (root / "was_folder").rmdir()
    (root / "was_folder").write_text("now a file\n")
    (root / "was_file").unlink()
    (root / "was_file").mkdir()
    (root / "was_file/c.txt").write_text("now a folder\n")
    (root / "to_link").rename(root / "renamed")
    (root / "to_link").symlink_to("renamed")
    (root / "build/tracked.txt").write_text("changed\n")
    (root / "build/made.o").write_text("left out")
    (root / "run.log").write_text("left out")
    (root / "__pycache__").mkdir()
    (root / "__pycache__/x.pyc").write_text("left out")
    # An ignore file that is ignored itself still counts.
    (root / "deep").mkdir()
    (root / "deep/.gitignore").write_text("*\n!kept.log\n")
    (root / "deep/kept.log").write_text("kept by its own rule\n")
    (root / "deep/other").write_text("left out")
    _git(root, "init", "inner")
    (root / "inner/.gitignore").write_text("cache/\n")
    (root / "inner/cache").mkdir()
    (root / "inner/cache/big").write_text("left out")
    (root / "inner/part.txt").write_text("part\n")


@pytest.fixture
def changed(tmp_path: Path) -> Iterator[VerificationWorkspace]:
    with VerificationWorkspace(str(_project(tmp_path / "project")), "true") as workspace:
        _change(workspace.workspace)
        yield workspace


_PARTS = (
    "+two",
    "deleted.txt",
    "new mode 100755",
    "data.bin",
    "+changed",
    "+now a file",
    "+now a folder",
    "+kept by its own rule",
)


def test_a_checkpoint_holds_the_same_change_as_the_final_check(
    changed: VerificationWorkspace,
) -> None:
    patch = changed.capture_patch()

    assert patch == changed._capture_change()[0].decode(errors="surrogateescape")
    for part in (*_PARTS, "inner/part.txt"):
        assert part in patch
    assert "left out" not in patch
    assert "same.txt" not in patch


@pytest.fixture
def live_commands(monkeypatch: pytest.MonkeyPatch) -> Callable[[Path], set[str]]:
    """The git commands that read a folder itself, by the folder."""
    seen: list[tuple[str, str]] = []
    real_git = verification._git

    def _record(directory: Path, *args: str, **kwargs: Any) -> bytes:
        if "--work-tree" in args:
            at = args.index("--work-tree")
            seen.append((args[at + 1], args[at + 2]))
        return real_git(directory, *args, **kwargs)

    monkeypatch.setattr(verification, "_git", _record)
    return lambda folder: {
        command for path, command in seen if path == str(folder) or path.startswith(f"{folder}/")
    }


#: These name files. None of them records what a file holds.
_NAMING = {"ls-files", "check-ignore"}


def test_git_records_a_checkpoint_from_the_copy(
    changed: VerificationWorkspace, live_commands: Callable[[Path], set[str]]
) -> None:
    before = set(changed.workspace.parent.iterdir())
    assert "+two" in changed.capture_patch()

    assert live_commands(changed.workspace) == _NAMING
    assert set(changed.workspace.parent.iterdir()) == before


def test_a_checkpoint_over_the_limit_keeps_the_last_one(
    changed: VerificationWorkspace,
    monkeypatch: pytest.MonkeyPatch,
    live_commands: Callable[[Path], set[str]],
) -> None:
    first = changed.capture_patch()
    (changed.workspace / "edited.txt").write_text("three\n")
    with monkeypatch.context() as patched:
        patched.setattr(still_copy, "MAX_BYTES", 10)
        assert changed.capture_patch() == first
        assert "too large" in changed.not_captured
    assert live_commands(changed.workspace) == _NAMING

    assert "+three" in changed.capture_patch()
    assert changed.not_captured == ""


@pytest.mark.parametrize("command", ["update-index", "read-tree"])
def test_a_git_timeout_leaves_no_lock_behind(
    changed: VerificationWorkspace, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    first = changed.capture_patch()
    (changed.workspace / "edited.txt").write_text("three\n")
    real_git = verification._git

    def _slow(directory: Path, *args: str, **kwargs: Any) -> bytes:
        if command in args:
            (changed._verifier / ".git/index.lock").touch()
            raise subprocess.TimeoutExpired(["git", *args], 30)
        return real_git(directory, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(verification, "_git", _slow)
        assert changed.capture_patch() == first
    assert changed.not_captured == "Git did not finish in 30 seconds."

    assert "+three" in changed.capture_patch()
    assert "+three" in changed._capture_change()[0].decode()


def test_a_resumed_agent_is_told_what_was_lost(tmp_path: Path) -> None:
    messages = [
        Message(role=Role.USER, content="task"),
        Message(role=Role.TOOL, content="wrote a.txt", tool_call_id="c1"),
        Message(role=Role.ASSISTANT, content="", tool_calls=[ToolCall("c2", "read_file", {})]),
    ]
    run = AgentRun(task="task", repo_path=str(tmp_path), config=AgentConfig(), messages=messages)
    save_checkpoint(run, base_revision="r", not_captured="Too large.", base_dir=tmp_path)
    loaded, checkpoint = load_checkpoint(run.id, base_dir=tmp_path)

    tell_lost_changes(loaded, checkpoint.not_captured)
    tell_lost_changes(loaded, checkpoint.not_captured)

    assert [message.role for message in loaded.messages] == [m.role for m in messages]
    told = loaded.messages[1].content
    assert told.startswith("wrote a.txt\n\n[Agent Forge]")
    assert told.count("Too large.") == 1


def test_the_first_checkpoint_of_a_resumed_run_falls_back_to_its_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _project(tmp_path / "project")
    with VerificationWorkspace(str(repo), "true") as workspace:
        (workspace.workspace / "edited.txt").write_text("two\n")
        saved = workspace.capture_patch()
    monkeypatch.setattr(still_copy, "MAX_FILES", 0)

    with VerificationWorkspace(str(repo), "true", initial_patch=saved) as workspace:
        assert workspace.capture_patch() == saved


def test_a_large_repository_inside_does_not_cost_the_rest(
    changed: VerificationWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inner_repositories, "MAX_INNER_BYTES", 1000)
    monkeypatch.setattr(still_copy, "MAX_BYTES", 10_000)
    (changed.workspace / "inner/large").write_bytes(b"x" * 20_000)

    patch = changed.capture_patch()

    for part in _PARTS:
        assert part in patch
    assert "inner/" not in patch


# --- the person's own folder --------------------------------------------------


@pytest.mark.parametrize("commits", [True, False])
def test_a_check_in_place_reads_the_copy_and_finds_the_same(
    tmp_path: Path, live_commands: Callable[[Path], set[str]], commits: bool
) -> None:
    repo = _project(tmp_path / "project")
    if not commits:
        (repo / ".git").rename(tmp_path / "earlier")
        _git(repo, "init")
    _change(repo)

    with VerificationWorkspace(str(repo), "true", in_place=True) as workspace:
        found = workspace._capture_change(live=True)
        assert live_commands(repo) == (_NAMING if not commits else {"ls-files"})
        assert workspace._left_out == (["inner"] if commits else [])
        if commits:
            (repo / "inner").rename(tmp_path / "inner")
        assert found == workspace._capture_change()
        if commits:
            assert all(part in found[0].decode() for part in _PARTS)
        else:
            assert found[0] == b""
            assert (workspace._verifier / "inner/part.txt").read_text() == "part\n"
            assert (workspace._verifier / "deep/kept.log").exists()
            assert not (workspace._verifier / "run.log").exists()


@pytest.mark.parametrize("commits", [True, False])
async def test_the_chat_says_not_checked_and_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, commits: bool
) -> None:
    repo = _project(tmp_path / "project")
    (repo / "edited.txt").write_text("two\n")
    if not commits:
        (repo / ".git").rename(tmp_path / "earlier")
    spec = FrozenSpec(
        "Total", "0" * 64, goal="", non_goals="", checks=(SpecCheck("1", "works", "true"),)
    )
    monkeypatch.setattr(chat_check, "load_frozen_spec", lambda *_a, **_k: spec)
    session = cast("Any", SimpleNamespace(repo_path=str(repo)))

    with monkeypatch.context() as patched:
        patched.setattr(still_copy, "MAX_FILES", 0)
        answer = await chat_check.check_command(session, ForgeConfig(), ["spec.md"])
    assert answer.output.startswith("Not checked. The changes are too large to read safely")

    if not commits:
        real_git = verification._git

        def _slow(directory: Path, *args: str, **kwargs: Any) -> bytes:
            if "ls-files" in args:
                raise subprocess.TimeoutExpired(["git", *args], 30)
            return real_git(directory, *args, **kwargs)

        monkeypatch.setattr(verification, "_git", _slow)
        answer = await chat_check.check_command(session, ForgeConfig(), ["spec.md"])
        assert answer.output == "Not checked. Git did not finish in 30 seconds."
