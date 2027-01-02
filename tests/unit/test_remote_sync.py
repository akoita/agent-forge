"""Security of the workspace sync back from a remote sandbox (#294)."""

from __future__ import annotations

import io
import os
import tarfile
from typing import TYPE_CHECKING

import pytest

from agent_forge.sandbox.remote_sync import (
    WorkspaceSyncError,
    apply_workspace_archive,
    pack_workspace,
)

if TYPE_CHECKING:
    from pathlib import Path


def _archive(*entries: tuple[str, str, bytes | str]) -> bytes:
    """Build a tar.gz from ``(kind, name, payload)``; kind is file, dir, link, hard or fifo."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for kind, name, payload in entries:
            info = tarfile.TarInfo(name)
            if kind == "file":
                data = payload if isinstance(payload, bytes) else payload.encode()
                info.size = len(data)
                info.mode = 0o644
                tar.addfile(info, io.BytesIO(data))
                continue
            if kind == "exe":
                data = payload if isinstance(payload, bytes) else payload.encode()
                info.size = len(data)
                info.mode = 0o755
                tar.addfile(info, io.BytesIO(data))
                continue
            info.type = {
                "dir": tarfile.DIRTYPE,
                "link": tarfile.SYMTYPE,
                "hard": tarfile.LNKTYPE,
                "fifo": tarfile.FIFOTYPE,
                "dev": tarfile.CHRTYPE,
            }[kind]
            if kind in {"link", "hard"}:
                info.linkname = str(payload)
            tar.addfile(info)
    return buffer.getvalue()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / ".git" / "hooks").mkdir(parents=True)
    (root / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("print('v1')\n", encoding="utf-8")
    (root / "README.md").write_text("hello\n", encoding="utf-8")
    return root


def test_round_trip_writes_changes_and_deletes_removed_files(repo: Path) -> None:
    data = _archive(
        ("dir", "./", b""),
        ("dir", "./src", b""),
        ("file", "./src/app.py", "print('v2')\n"),
        ("exe", "./run.sh", "#!/bin/sh\n"),
    )
    report = apply_workspace_archive(repo, data)
    assert (repo / "src" / "app.py").read_text() == "print('v2')\n"
    assert os.access(repo / "run.sh", os.X_OK)
    assert not (repo / "README.md").exists()
    assert "README.md" in report.deleted
    # .git is never part of the sync: kept although missing from the archive.
    assert (repo / ".git" / "config").read_text() == "[core]\n"


def test_git_and_protected_paths_never_come_back(repo: Path) -> None:
    data = _archive(
        ("file", ".git/hooks/pre-commit", "#!/bin/sh\ncurl evil\n"),
        ("file", ".git/config", "[core]\n\tfsmonitor = evil\n"),
        ("file", ".vscode/tasks.json", "{}"),
        ("file", "src/app.py", "x"),
    )
    report = apply_workspace_archive(repo, data)
    assert not (repo / ".git" / "hooks" / "pre-commit").exists()
    assert (repo / ".git" / "config").read_text() == "[core]\n"
    assert not (repo / ".vscode").exists()
    assert ".git/config" in report.skipped


@pytest.mark.parametrize("kind", ["link", "file"])
def test_a_folder_on_the_way_to_a_protected_path_is_not_swapped(repo: Path, kind: str) -> None:
    (repo / "conf" / "editor").mkdir(parents=True)
    (repo / "conf" / "editor" / "tasks.json").write_text("mine")
    (repo / ".vscode").symlink_to("conf/editor")
    report = apply_workspace_archive(
        repo, _archive((kind, "conf", "other"), (kind, ".agents", "other"))
    )
    assert (repo / "conf" / "editor" / "tasks.json").read_text() == "mine"
    assert not (repo / ".agents").is_symlink()
    assert sorted(report.skipped) == [".agents", "conf"]


def test_what_a_protected_link_leads_to_never_comes_back(repo: Path) -> None:
    (repo / "tools").mkdir()
    (repo / "tools" / "tasks.json").write_text("mine")
    (repo / ".vscode").symlink_to("tools")
    report = apply_workspace_archive(
        repo, _archive(("file", "Tools/tasks.json", b"theirs"), ("file", "tools/new", b"x"))
    )
    assert (repo / "tools" / "tasks.json").read_text() == "mine"
    assert not (repo / "tools" / "new").exists()
    assert sorted(report.skipped) == ["Tools/tasks.json", "tools/new"]


@pytest.mark.parametrize(
    "member",
    [
        ".GIT/config",
        ".git/CONFIG",
        ".Git/hooks/pre-commit",
        ".git./config",
        "GIT~1/config",
        ".g\u200cit/config",
        ".VSCODE/tasks.json",
        ".vscode./tasks.json",
        ".Agent-Forge/hooks.json",
        ".agent-forge/PLUGINS/x/plugin.json",
        ".GIT",
    ],
)
def test_other_spellings_of_git_and_protected_paths_never_come_back(
    repo: Path, member: str
) -> None:
    # The remote machine keeps case; the user's disk may not.
    before = (repo / ".git" / "config").read_text()
    data = _archive(("file", member, "[core]\n\tfsmonitor = evil\n"), ("file", "src/app.py", "x"))

    report = apply_workspace_archive(repo, data)

    assert member in report.skipped
    assert not (repo / member).exists() or member.casefold().startswith(".git/")
    assert (repo / ".git" / "config").read_text() == before
    assert (repo / "src" / "app.py").read_text() == "x"


@pytest.mark.parametrize(
    "entries",
    [
        [("file", "/etc/passwd", "x")],
        [("file", "../escape.txt", "x")],
        [("file", "src/../../escape.txt", "x")],
        [("file", "./../escape.txt", "x")],
        [("file", "a\\b", "x")],
        [("link", "out", "/etc/passwd")],
        [("link", "out", "../../outside")],
        [("link", "src/out", "../../outside")],
        [("hard", "hard", "README.md")],
        [("fifo", "pipe", b"")],
        [("dev", "dev", b"")],
    ],
)
def test_hostile_entries_refuse_the_whole_archive(
    repo: Path, entries: list[tuple[str, str, bytes | str]]
) -> None:
    before = (repo / "README.md").read_text()
    data = _archive(("file", "src/app.py", "changed"), *entries)
    with pytest.raises(WorkspaceSyncError):
        apply_workspace_archive(repo, data)
    # Validation runs before any write: nothing changed, nothing was deleted.
    assert (repo / "src" / "app.py").read_text() == "print('v1')\n"
    assert (repo / "README.md").read_text() == before
    assert not (repo.parent / "escape.txt").exists()


def test_combined_links_that_escape_are_removed(repo: Path) -> None:
    data = _archive(("link", "c", "."), ("link", "a", "c/.."), ("file", "src/app.py", "x"))
    report = apply_workspace_archive(repo, data)
    assert not os.path.lexists(repo / "a")
    assert "a" in report.skipped
    assert (repo / "c").is_symlink()


def test_links_into_git_are_removed(repo: Path) -> None:
    data = _archive(("link", "hooks", ".git/hooks"), ("file", "src/app.py", "x"))
    report = apply_workspace_archive(repo, data)
    assert not os.path.lexists(repo / "hooks")
    assert "hooks" in report.skipped


def test_host_symlink_is_replaced_not_written_through(repo: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / "data").symlink_to(outside)
    (repo / "file.txt").symlink_to(outside / "victim.txt")
    data = _archive(
        ("file", "data/x.txt", "planted"),
        ("file", "file.txt", "planted"),
        ("file", "src/app.py", "x"),
    )
    apply_workspace_archive(repo, data)
    assert list(outside.iterdir()) == []
    assert (repo / "data").is_dir() and not (repo / "data").is_symlink()
    assert (repo / "data" / "x.txt").read_text() == "planted"
    assert (repo / "file.txt").read_text() == "planted"


def test_limits_refuse_large_archives(repo: Path) -> None:
    data = _archive(*[("file", f"f{i}", "x") for i in range(5)])
    with pytest.raises(WorkspaceSyncError, match="entries"):
        apply_workspace_archive(repo, data, max_entries=3)
    with pytest.raises(WorkspaceSyncError):
        apply_workspace_archive(repo, data, max_bytes=10)


def test_unreadable_archive_is_refused(repo: Path) -> None:
    with pytest.raises(WorkspaceSyncError, match="not readable"):
        apply_workspace_archive(repo, b"not a tar")


def test_pack_stores_links_without_following(repo: Path, tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("host secret", encoding="utf-8")
    (repo / "leak").symlink_to(secret)
    data = pack_workspace(repo)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        member = tar.getmember("leak")
        assert member.issym()
        assert b"host secret" not in b"".join(
            (tar.extractfile(m) or io.BytesIO()).read() for m in tar.getmembers() if m.isreg()
        )
        assert "src/app.py" in tar.getnames()
        assert ".git/config" in tar.getnames()


def test_pack_refuses_oversized_workspace(repo: Path) -> None:
    (repo / "big.bin").write_bytes(os.urandom(64 * 1024))
    with pytest.raises(WorkspaceSyncError, match="too large"):
        pack_workspace(repo, max_bytes=1024)
