"""``run --verify`` and ``/check`` with git repositories inside the workspace (#997)."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from agent_forge.agent import inner_repositories
from agent_forge.agent.frozen_spec import describe_outcome
from agent_forge.agent.receipt import _verification
from agent_forge.agent.verification import VerificationWorkspace
from agent_forge.sandbox.base import ExecResult, SandboxConfig

if TYPE_CHECKING:
    from pathlib import Path

_ME = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")


def _git(folder: Path, *args: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["git", *_ME, *args],  # noqa: S607
        cwd=folder,
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _repo(folder: Path, files: dict[str, str], *, commit: bool = True) -> Path:
    _write(folder, files)
    _git(folder, "init", "-q")
    if commit:
        # Recent Git tidies up in the background after a commit, which would
        # change the folder while a test compares it.
        _git(folder, "config", "maintenance.auto", "false")
        _git(folder, "add", "-A")
        _git(folder, "commit", "-qm", "x")
    return folder


class _LooksAtFiles:
    """Stands in for a sandbox: the check passes when *wanted* exists in the checkout."""

    def __init__(self, wanted: str, seen: list[list[str]]) -> None:
        self._wanted = wanted
        self._seen = seen
        self._root: Path

    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        from pathlib import Path

        self._root = Path(repo_path)

    async def exec(self, command: str, **_: object) -> ExecResult:
        files = [str(p.relative_to(self._root)) for p in self._root.rglob("*") if p.is_file()]
        self._seen.append(sorted(name for name in files if not name.startswith(".git/")))
        found = (self._root / self._wanted).is_file()
        return ExecResult(exit_code=0 if found else 1, stdout="", stderr="")

    async def stop(self) -> None: ...

    def describe(self) -> dict[str, str]:
        return {"backend": "stand-in"}


@pytest.mark.asyncio
@pytest.mark.parametrize("commit", [True, False])
async def test_the_check_gets_the_files_of_a_repository_made_during_the_run(
    tmp_path: Path, commit: bool
) -> None:
    repo = _repo(tmp_path / "repo", {"app.txt": "one\n"})
    seen: list[list[str]] = []

    with VerificationWorkspace(str(repo), "true") as workspace:
        made = _repo(workspace.workspace / "lib", {"a b/ü.txt": "kept\n"}, commit=commit)
        config = (made / ".git" / "config").read_bytes()
        result = await workspace.verify(
            SandboxConfig(), None, sandbox_factory=lambda _: _LooksAtFiles("lib/a b/ü.txt", seen)
        )
        # The workspace keeps its repository: only the record has plain files.
        assert (made / ".git" / "config").read_bytes() == config

    assert result.passed
    assert "+kept" in result.patch
    assert "Subproject" not in result.patch
    assert result.notes == []
    assert seen == [["app.txt", "lib/a b/ü.txt"]]


def test_repositories_inside_a_made_one_are_recorded_too(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo", {"app.txt": "one\n"})
    with VerificationWorkspace(str(repo), "true") as workspace:
        _repo(workspace.workspace / "lib/deep/er", {"low.txt": "low\n"})
        _repo(workspace.workspace / "lib", {"top.txt": "top\n"}, commit=False)
        first = workspace.capture_patch()
        assert workspace.capture_patch() == first

    assert "+++ b/lib/deep/er/low.txt" in first
    assert "+++ b/lib/top.txt" in first


def test_ignore_files_of_both_repositories_apply(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo", {".gitignore": "/lib/out/\n*.log\n/skip/\n"})
    with VerificationWorkspace(str(repo), "true") as workspace:
        root = workspace.workspace
        _repo(
            root / "lib",
            {
                ".gitignore": "own/\n",
                "own/x": "x\n",
                "out/x": "x\n",
                "a.log": "x\n",
                "__pycache__/x": "x\n",
                "kept.txt": "x\n",
            },
        )
        _repo(root / "skip", {"x": "x\n"})
        workspace.capture_patch()
        _, statuses = workspace._capture_change()

    assert statuses == {"lib/.gitignore": "A", "lib/kept.txt": "A"}


def test_a_project_folder_turned_into_a_repository_keeps_its_changes(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo", {"src/a.txt": "one\n"})
    with VerificationWorkspace(str(repo), "true") as workspace:
        _repo(workspace.workspace / "src", {"a.txt": "two\n", "b.txt": "new\n"})
        _, statuses = workspace._capture_change()

    assert statuses == {"src/a.txt": "M", "src/b.txt": "A"}


def test_nothing_behind_a_link_is_read(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo", {"app.txt": "one\n"})
    outside = _repo(tmp_path / "outside", {"private.txt": "private\n"})
    with VerificationWorkspace(str(repo), "true") as workspace:
        made = _repo(workspace.workspace / "lib", {"kept.txt": "kept\n"})
        (made / "link").symlink_to(outside)
        (workspace.workspace / "top").symlink_to(outside)
        patch, statuses = workspace._capture_change()

        with pytest.raises(ValueError, match="symbolic link"):
            inner_repositories._stage(
                _raw_git, workspace._verifier, workspace.workspace, ["top/private.txt"]
            )

    assert set(statuses) == {"lib/kept.txt", "lib/link", "top"}
    assert b"private\n" not in patch.replace(str(outside).encode(), b"")


def _raw_git(*args: object, **kwargs: object) -> bytes:
    from agent_forge.agent.verification import _git as run_git

    return run_git(*args, **kwargs)  # type: ignore[arg-type]


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", ["MAX_INNER_REPOSITORIES", "MAX_INNER_FILES", "MAX_INNER_BYTES"])
async def test_too_much_inside_fails_the_check_but_not_a_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    monkeypatch.setattr(inner_repositories, limit, 1)
    repo = _repo(tmp_path / "repo", {"app.txt": "one\n"})
    with VerificationWorkspace(str(repo), "true") as workspace:
        _write(workspace.workspace, {"app.txt": "two\n"})
        _repo(workspace.workspace / "one", {"x": "x\n"})
        _repo(workspace.workspace / "two", {"x": "x\n"})
        saved = workspace.capture_patch()
        result = await workspace.verify(
            SandboxConfig(), None, sandbox_factory=lambda _: _LooksAtFiles("app.txt", [])
        )

    assert "+two" in saved
    assert "one/x" not in saved
    assert not result.passed
    assert "in `one`, `two`, that are too large to record" in result.stderr


def test_a_folder_name_cannot_add_markdown() -> None:
    note = inner_repositories.left_out_note(["a` [x](https://e.example) `b\nc"])
    assert "`a' [x](https://e.example) 'b?c`" in note
    assert note.count("`") == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("commit", [True, False])
async def test_a_repository_in_the_persons_folder_is_left_out_and_named(
    tmp_path: Path, commit: bool
) -> None:
    repo = _repo(tmp_path / "repo", {"app.txt": "one\n"})
    _write(repo, {"new.txt": "new\n"})
    mine = _repo(repo / "mine", {"x": "x\n"}, commit=commit)
    before = {p: p.stat().st_mtime_ns for p in mine.rglob("*")}
    seen: list[list[str]] = []

    with VerificationWorkspace(str(repo), "true", in_place=True) as workspace:
        result = await workspace.verify(
            SandboxConfig(), None, sandbox_factory=lambda _: _LooksAtFiles("new.txt", seen)
        )

    assert result.passed
    assert seen == [["app.txt", "new.txt"]]
    assert result.notes[0].startswith("Not part of the check: `mine`.")
    assert result.notes[0] in describe_outcome(result)
    assert _verification({"notes": result.notes})["notes"] == result.notes
    assert {p: p.stat().st_mtime_ns for p in mine.rglob("*")} == before


@pytest.mark.parametrize("in_place", [True, False])
def test_a_folder_of_repositories_starts_with_all_its_files(tmp_path: Path, in_place: bool) -> None:
    folder = tmp_path / "folder"
    _repo(folder / "api", {"a.txt": "one\n"})
    _repo(folder / "web", {"w.txt": "one\n"}, commit=False)

    with VerificationWorkspace(str(folder), "true", in_place=in_place) as workspace:
        assert (workspace.workspace / "api" / "a.txt").is_file()
        assert workspace.capture_patch() == ""
        _write(workspace.workspace, {"api/a.txt": "two\n", "web/n.txt": "new\n"})
        _, statuses = workspace._capture_change()

    assert statuses == {"api/a.txt": "M", "web/n.txt": "A"}
    assert (folder / "api" / ".git").is_dir()
