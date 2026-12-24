"""Apply a thread's change to the user's files as uncommitted edits.

This is how a thread lands when a merge is not possible or not wanted: the
folder has uncommitted changes, has no remote for a pull request, or is not a
git repository at all. Each file is merged three ways, with the thread's base
version as the common ancestor, the user's current file as "ours", and the
thread's version as "theirs". The user's own edits, staged or not, stay.

Nothing is written unless every file merges cleanly, so a conflict never
leaves the folder half changed. The git index is never touched.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from agent_forge.contained_files import (
    UnsafePathError,
    file_mode,
    read_file,
    remove_file,
    write_file,
)
from agent_forge.host_git import safe_git_argv

_MAX_FILE_BYTES = 5_000_000


class ApplyError(Exception):
    """The change could not be read or written; the message is user-facing."""


@dataclass
class ApplyResult:
    """What applying a thread's change did, or would have done."""

    applied: list[str] = field(default_factory=list)
    """Files written or removed."""
    unchanged: list[str] = field(default_factory=list)
    """Files that already matched the thread's version."""
    conflicts: list[str] = field(default_factory=list)
    """Files whose lines clash with the user's own edits; nothing was written."""
    marked: list[str] = field(default_factory=list)
    """Files written with conflict markers, when markers were asked for."""

    @property
    def ok(self) -> bool:
        """Whether the change was applied (no conflicts)."""
        return not self.conflicts


def _git(cwd: Path, env: dict[str, str] | None, *args: str) -> subprocess.CompletedProcess[bytes]:
    full_env = {**os.environ, **env} if env else None
    return subprocess.run(  # noqa: S603
        safe_git_argv(cwd, *args),
        cwd=cwd,
        env=full_env,
        capture_output=True,
        timeout=60,
        check=False,
    )


def _blob(cwd: Path, env: dict[str, str] | None, rev: str, path: str) -> bytes | None:
    proc = _git(cwd, env, "cat-file", "blob", f"{rev}:{path}")
    return proc.stdout if proc.returncode == 0 else None


def _is_executable(cwd: Path, env: dict[str, str] | None, rev: str, path: str) -> bool:
    proc = _git(cwd, env, "ls-tree", rev, "--", path)
    return proc.returncode == 0 and proc.stdout.startswith(b"100755")


def _changed(cwd: Path, env: dict[str, str] | None, old_rev: str, new_rev: str) -> list[str]:
    proc = _git(cwd, env, "diff", "--name-only", "-z", "--no-renames", old_rev, new_rev, "--")
    if proc.returncode != 0:
        detail = proc.stderr.decode(errors="replace").strip()
        msg = f"Could not read the thread's change: {detail or 'git diff failed'}"
        raise ApplyError(msg)
    return [p for p in proc.stdout.decode(errors="surrogateescape").split("\0") if p]


def changed_files(cwd: Path, old_rev: str, new_rev: str) -> list[str]:
    """Paths that differ between two revisions, relative to the repository."""
    return _changed(cwd, None, old_rev, new_rev)


def _check_rel(rel: str) -> None:
    """Refuse a path that leaves the folder or reaches into a ``.git`` directory.

    Case is ignored for ``.git``, as macOS and Windows disks ignore it.
    """
    path = Path(rel)
    if path.is_absolute() or any(part == ".." or part.lower() == ".git" for part in path.parts):
        msg = f"{rel} is outside the folder."
        raise ApplyError(msg)


def _read_ours(root: Path, rel: str) -> bytes | None:
    try:
        return read_file(root, rel, max_bytes=_MAX_FILE_BYTES)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except UnsafePathError:
        return b"\0<not a regular file>"
    except ValueError:
        return b"\0<too large>"


_LABELS = ("-L", "your files", "-L", "before the thread", "-L", "thread")


def _merge3(
    cwd: Path, ours: bytes, base: bytes, theirs: bytes, *, markers: bool = False
) -> bytes | None:
    """Merge three versions of a text file.

    Returns ``None`` when lines conflict, unless *markers* asks for the merge
    with conflict markers around the clashing lines.
    """
    if b"\0" in ours or b"\0" in base or b"\0" in theirs:
        return None
    with tempfile.TemporaryDirectory(prefix="af-apply-") as tmp:
        paths = []
        for name, data in (("ours", ours), ("base", base), ("theirs", theirs)):
            p = Path(tmp) / name
            p.write_bytes(data)
            paths.append(str(p))
        proc = _git(cwd, None, "merge-file", "-p", *_LABELS, *paths)
    if proc.returncode == 0 or (markers and 0 < proc.returncode < 128):
        return proc.stdout
    return None


def _write(root: Path, rel: str, data: bytes | None, *, executable: bool) -> None:
    if data is None:
        remove_file(root, rel)
        return
    mode = file_mode(root, rel)
    if mode is None:
        mode = 0o755 if executable else 0o644
    write_file(root, rel, data, mode=mode)


_Outcome = str | tuple[str, bytes | None]


def _resolve(
    cwd: Path,
    base: bytes | None,
    ours: bytes | None,
    theirs: bytes | None,
    *,
    markers: bool = False,
) -> _Outcome:
    """Decide one file: ``unchanged``, ``conflict``, ``("write", data or None to delete)``.

    With *markers*, clashing lines give ``("marked", data)``: the merge with
    conflict markers. A file added or removed on one side still conflicts.
    """
    if ours == theirs:
        return "unchanged"
    if theirs is None:
        # The thread removed it: safe only when the user did not change it.
        return ("write", None) if ours is None or ours == base else "conflict"
    if base is None or ours is None:
        # Added by the thread, or removed by the user: only safe when both are absent.
        return ("write", theirs) if ours is None and base is None else "conflict"
    if ours == base:
        return ("write", theirs)
    merged = _merge3(cwd, ours, base, theirs)
    if merged is not None:
        return ("write", merged)
    if markers:
        marked = _merge3(cwd, ours, base, theirs, markers=True)
        if marked is not None:
            return ("marked", marked)
    return "conflict"


def apply_change(
    root: Path,
    old_rev: str,
    new_rev: str,
    *,
    paths: list[str] | None = None,
    git_cwd: Path | None = None,
    git_env: dict[str, str] | None = None,
    markers: bool = False,
) -> ApplyResult:
    """Apply the change between two revisions to the files under *root*.

    Args:
        root: The user's folder.
        old_rev: The thread's base revision.
        new_rev: The thread's tip revision.
        paths: Only these files, relative to *root*; default: every changed file.
        git_cwd: Where to run git, when the history lives outside *root*.
        git_env: Extra git environment, for a history kept outside *root*.
        markers: Write clashing lines with conflict markers instead of refusing.

    Returns:
        The result. When ``conflicts`` is not empty, nothing was written.
    """
    cwd = git_cwd or root
    changed = _changed(cwd, git_env, old_rev, new_rev)
    if paths is not None:
        wanted = {p.strip() for p in paths if p.strip()}
        changed = [p for p in changed if p in wanted]
    result = ApplyResult()
    plan: list[tuple[str, bytes | None, bool]] = []
    for rel in changed:
        _check_rel(rel)
        theirs = _blob(cwd, git_env, new_rev, rel)
        outcome = _resolve(
            cwd, _blob(cwd, git_env, old_rev, rel), _read_ours(root, rel), theirs, markers=markers
        )
        if outcome == "unchanged":
            result.unchanged.append(rel)
        elif outcome == "conflict":
            result.conflicts.append(rel)
        elif isinstance(outcome, tuple):
            executable = theirs is not None and _is_executable(cwd, git_env, new_rev, rel)
            plan.append((rel, outcome[1], executable))
            if outcome[0] == "marked":
                result.marked.append(rel)
    if result.conflicts:
        result.marked.clear()
        return result
    for rel, data, executable in plan:
        try:
            _write(root, rel, data, executable=executable)
        except UnsafePathError as exc:
            raise ApplyError(f"Could not write {rel}: {exc}") from exc
        result.applied.append(rel)
    return result


def _commit_tree(
    cwd: Path,
    env: dict[str, str] | None,
    parent: str,
    files: dict[str, bytes | None],
    msg: str,
    *,
    modes: dict[str, bool] | None = None,
) -> str:
    """A commit on *parent* with *files* replaced (``None`` removes one); no checkout.

    *modes* says which files are executable; others keep their mode in *parent*.
    """
    with tempfile.TemporaryDirectory(prefix="af-resolve-") as tmp:
        index_env = {**(env or {}), "GIT_INDEX_FILE": str(Path(tmp) / "index")}

        def run(*args: str, data: bytes | None = None) -> str:
            proc = subprocess.run(  # noqa: S603
                safe_git_argv(cwd, *args),
                cwd=cwd,
                env={**os.environ, **index_env},
                input=data,
                capture_output=True,
                timeout=60,
                check=False,
            )
            if proc.returncode != 0:
                detail = proc.stderr.decode(errors="replace").strip()
                raise ApplyError(f"Could not prepare the resolution: {detail or args[0]}")
            return proc.stdout.decode().strip()

        run("read-tree", parent)
        # Removals first, so a file can become a directory.
        for rel, data in sorted(files.items(), key=lambda item: item[1] is not None):
            if data is None:
                run("update-index", "--force-remove", "--", rel)
                continue
            sha = run("hash-object", "-w", "--stdin", data=data)
            executable = (modes or {}).get(rel, _is_executable(cwd, env, parent, rel))
            mode = "100755" if executable else "100644"
            run("update-index", "--add", "--cacheinfo", f"{mode},{sha},{rel}")
        tree = run("write-tree")
        return run(
            "-c",
            "user.name=Agent Forge",
            "-c",
            "user.email=agent-forge@localhost",
            "commit-tree",
            tree,
            "-p",
            parent,
            "-m",
            msg,
        )


@dataclass
class Resolution:
    """Commits that let a thread resolve its clash with the user's files."""

    yours: str
    """The thread's tip with the clashing files as the user has them now."""
    marked: str
    """The thread's tip with those files merged, conflict markers included."""
    files: list[str]
    """The files that clash."""


def prepare_resolution(
    root: Path,
    old_rev: str,
    new_rev: str,
    *,
    git_cwd: Path | None = None,
) -> Resolution | None:
    """Build the commits a thread needs to resolve a clash with the user's files.

    Nothing in *root* is written and the index is not touched. Both commits sit
    on the thread's tip, so the thread can continue from ``marked``, and
    applying the change from ``yours`` to its new tip later merges cleanly.

    Returns:
        ``None`` when nothing clashes.
    """
    cwd = git_cwd or root
    yours: dict[str, bytes | None] = {}
    marked: dict[str, bytes | None] = {}
    files: list[str] = []
    for rel in _changed(cwd, None, old_rev, new_rev):
        _check_rel(rel)
        ours = _read_ours(root, rel)
        if ours is not None and ours.startswith(b"\0<"):
            continue
        theirs = _blob(cwd, None, new_rev, rel)
        base = _blob(cwd, None, old_rev, rel)
        outcome = _resolve(cwd, base, ours, theirs, markers=True)
        if outcome == "unchanged":
            continue
        yours[rel] = ours
        if outcome == "conflict":
            # Added or removed on one side: the thread sees the user's version and decides.
            files.append(rel)
            marked[rel] = ours
        elif isinstance(outcome, tuple):
            marked[rel] = outcome[1]
            if outcome[0] == "marked":
                files.append(rel)
    if not files:
        return None
    return Resolution(
        yours=_commit_tree(cwd, None, new_rev, yours, "Your files as they are now"),
        marked=_commit_tree(cwd, None, new_rev, marked, "Your files merged, conflicts marked"),
        files=files,
    )


__all__ = [
    "ApplyError",
    "ApplyResult",
    "Resolution",
    "apply_change",
    "changed_files",
    "prepare_resolution",
]
