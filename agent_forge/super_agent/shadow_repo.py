"""Threads in a folder that is not a git repository.

Threads need git: each one works in its own worktree and commits on its own
branch. For a plain folder, Studio keeps a private git copy of it in its own
data directory, never inside the folder. The copy is refreshed from the folder
each time a thread starts, so a thread sees the folder as it is now. Its work
reaches the folder through "Apply all"; Merge and pull requests need a
real repository.

The folder itself is only read, never written, by this module.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

from agent_forge.config import USER_CONFIG_DIR
from agent_forge.contained_files import UnsafePathError, read_file
from agent_forge.host_git import remember_git_dir, safe_git_argv

SHADOW_DIR_NAME = "folder-copies"
"""Directory under the user config dir that holds private git copies."""

_EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".next",
        "dist",
        "build",
        ".idea",
        ".DS_Store",
    }
)
#: Version control and tool caches: nobody misses them in a copy, so they are not reported.
_QUIET_DIRS = frozenset(
    {".git", ".hg", ".svn", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
)
_EXCLUDED_SUFFIXES = (".pyc", ".pyo")
_MAX_FILES = 20_000
_MAX_FILE_BYTES = 20_000_000
_IDENTITY = ("-c", "user.name=Agent Forge", "-c", "user.email=agent-forge@localhost")

#: Private copy path -> the user's folder it mirrors.
_FOLDER_OF: dict[Path, Path] = {}

#: Requests run in threads, and only one may create a private copy.
_CREATE_LOCK = threading.Lock()


@dataclass
class CopyNotes:
    """What the last refresh left out of a private copy, so Studio can say so."""

    skipped_dirs: list[str] = field(default_factory=list)
    """Heavy or generated directories, relative to the folder."""
    skipped_files: list[str] = field(default_factory=list)
    """Files over the size limit, and links."""
    repositories: list[str] = field(default_factory=list)
    """Subfolders that are repositories of their own: only their files are copied."""
    too_big: bool = False
    """The folder has too many files, so threads cannot start."""


#: Private copy path -> what its last refresh left out.
_NOTES: dict[Path, CopyNotes] = {}


class FolderCopyError(Exception):
    """The private copy could not be made; the message is user-facing."""


def is_git_folder(path: Path) -> bool:
    """Whether *path* is inside a git working tree."""
    proc = subprocess.run(  # noqa: S603
        safe_git_argv(path, "rev-parse", "--is-inside-work-tree"),
        cwd=path,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0 and proc.stdout.strip() == "true"


def shadow_path(folder: Path, base: Path | None = None) -> Path:
    """Where the private git copy of *folder* lives."""
    resolved = folder.resolve()
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:12]
    return (base or USER_CONFIG_DIR / SHADOW_DIR_NAME) / f"{resolved.name or 'folder'}-{digest}"


def thread_root(folder: Path, *, base: Path | None = None) -> Path:
    """The repository threads use for *folder*: the folder itself, or its private copy.

    The copy is created, empty, the first time; :func:`refresh_copy` fills it.
    """
    resolved = folder.resolve()
    if is_git_folder(resolved):
        return resolved
    shadow = shadow_path(resolved, base)
    with _CREATE_LOCK:
        if not (shadow / ".git").exists():
            shadow.mkdir(parents=True, exist_ok=True)
            _git(shadow, "init", "-q", "-b", "main")
            # Threads commit in this copy, so it needs an identity even when the
            # user has none set globally.
            _git(shadow, "config", "user.name", _IDENTITY[1].split("=", 1)[1])
            _git(shadow, "config", "user.email", _IDENTITY[3].split("=", 1)[1])
            _git(
                shadow,
                *_IDENTITY,
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                "Start of the private copy",
            )
    _FOLDER_OF[shadow] = resolved
    return shadow


def user_folder(root: Path) -> Path:
    """The user's folder for a thread root: itself, unless it is a private copy."""
    return _FOLDER_OF.get(root.resolve(), root)


def is_private_copy(root: Path) -> bool:
    """Whether *root* is a private copy of a folder that is not a git repository."""
    return root.resolve() in _FOLDER_OF


def copy_notes(root: Path) -> CopyNotes | None:
    """What the last refresh of the private copy at *root* left out; ``None`` before one."""
    return _NOTES.get(root.resolve())


def _record_path(root: Path) -> Path:
    """Beside the copy, never in it: sandboxes see the copy's files and git data."""
    return root.with_name(f"{root.name}.repositories.json")


def _record_repositories(root: Path, names: list[str]) -> None:
    """Keep *names* for :func:`repositories_in`, also after a restart."""
    record = _record_path(root)
    draft = record.with_suffix(".tmp")
    try:
        draft.write_text(json.dumps(names), encoding="utf-8")
        draft.replace(record)
    except OSError as exc:
        msg = f"Could not update the private copy of the folder: {exc}"
        raise FolderCopyError(msg) from exc


def repositories_in(root: Path) -> tuple[str, ...]:
    """Subfolders of the private copy at *root* that are repositories in the user's folder.

    The answer is what the last refresh found in the user's folder. It is empty
    for a root that is not a private copy.
    """
    resolved = root.resolve()
    if resolved not in _FOLDER_OF:
        return ()
    try:
        names = json.loads(_record_path(resolved).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    if not isinstance(names, list):
        return ()
    return tuple(name for name in names if isinstance(name, str))


def _is_repository(folder: Path) -> bool:
    """Whether *folder* has git data: a git folder, or a file that names one."""
    marker = folder / ".git"
    if marker.is_symlink():
        return False
    return marker.is_file() or (marker / "HEAD").is_file()


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(  # noqa: S603
        safe_git_argv(cwd, *args),
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        msg = f"Could not update the private copy of the folder: {detail or args[0]}"
        raise FolderCopyError(msg)
    return proc.stdout


def _skip(name: str, *, is_dir: bool) -> bool:
    if is_dir:
        return name in _EXCLUDED_DIRS
    return name in _EXCLUDED_DIRS or name.endswith(_EXCLUDED_SUFFIXES)


def _walk(folder: Path, notes: CopyNotes) -> dict[str, os.stat_result]:
    """Every regular file to copy, by relative path, with its stat.

    What is left out is written to *notes*.
    """
    found: dict[str, os.stat_result] = {}
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames.sort()  # the same order each time
        base = Path(dirpath).relative_to(folder)
        name = base.as_posix()
        if name != "." and name.isprintable() and _is_repository(Path(dirpath)):
            notes.repositories.append(name)
        notes.skipped_dirs += [
            (base / d).as_posix()
            for d in sorted(dirnames)
            if d not in _QUIET_DIRS and _skip(d, is_dir=True)
        ]
        dirnames[:] = [d for d in dirnames if not _skip(d, is_dir=True)]
        for name in filenames:
            if _skip(name, is_dir=False):
                continue
            full = Path(dirpath) / name
            try:
                info = full.lstat()
            except OSError:
                continue
            if not full.is_file() or full.is_symlink() or info.st_size > _MAX_FILE_BYTES:
                notes.skipped_files.append((base / name).as_posix())
                continue
            found[full.relative_to(folder).as_posix()] = info
            if len(found) > _MAX_FILES:
                notes.too_big = True
                msg = (
                    f"This folder has more than {_MAX_FILES:,} files, too many to copy for "
                    "threads. Make it a git repository, or open a smaller folder."
                )
                raise FolderCopyError(msg)
    return found


def refresh_copy(root: Path) -> bool:
    """Bring the private copy at *root* up to date with its folder, and commit.

    Returns:
        Whether anything changed.
    """
    folder = user_folder(root)
    if folder == root:
        return False
    notes = _NOTES[root.resolve()] = CopyNotes()
    wanted = _walk(folder, notes)
    _record_repositories(root.resolve(), notes.repositories)
    existing = {
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if p.is_file() and ".git" not in p.relative_to(root).parts
    }
    for rel in existing - wanted.keys():
        (root / rel).unlink(missing_ok=True)
    for rel, info in wanted.items():
        target = root / rel
        try:
            current = target.stat()
        except OSError:
            current = None
        if (
            current is not None
            and current.st_size == info.st_size
            and current.st_mtime_ns == info.st_mtime_ns
        ):
            continue
        try:
            data = read_file(folder, rel, max_bytes=_MAX_FILE_BYTES)
        except (FileNotFoundError, NotADirectoryError, UnsafePathError, ValueError):
            # It was replaced, by a link for example, since the folder was listed.
            target.unlink(missing_ok=True)
            notes.skipped_files.append(rel)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(stat.S_IMODE(info.st_mode) | stat.S_IWUSR)
        os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
    _git(root, "add", "-A")
    if not _git(root, "status", "--porcelain").strip():
        return False
    _git(root, *_IDENTITY, "commit", "-q", "-m", "Folder as it is now")
    return True


def make_git_repository(folder: Path) -> str:
    """Turn *folder* into a git repository with a first commit of its files.

    Heavy or generated directories such as ``node_modules`` are listed in
    ``.git/info/exclude``, not committed. The user's git identity is used when
    set.

    Returns:
        A one-line summary.

    Raises:
        FolderCopyError: The folder is already a repository, or git failed.
    """
    resolved = folder.resolve()
    if is_git_folder(resolved):
        msg = "This folder is already a git repository."
        raise FolderCopyError(msg)
    _git(resolved, "init", "-q")
    # Agent Forge made this .git itself, on the host: trust it from now on.
    remember_git_dir(resolved, replace=True)
    exclude = resolved / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    lines = sorted(f"{name}/" for name in _EXCLUDED_DIRS if name not in (".git", ".DS_Store"))
    lines += [".DS_Store", "*.pyc", "*.pyo"]
    with exclude.open("a", encoding="utf-8") as handle:
        handle.write("\n# Added by Agent Forge Studio\n" + "\n".join(lines) + "\n")
    _git(resolved, "add", "-A")
    identity = (
        ()
        if subprocess.run(  # noqa: S603
            safe_git_argv(resolved, "config", "user.email"),
            cwd=resolved,
            capture_output=True,
            check=False,
        ).returncode
        == 0
        else _IDENTITY
    )
    _git(resolved, *identity, "commit", "-q", "--allow-empty", "-m", "Initial commit")
    count = len([line for line in _git(resolved, "ls-files").splitlines() if line])
    return f"Made this folder a git repository, with a first commit of {count} files."


__all__ = [
    "CopyNotes",
    "FolderCopyError",
    "copy_notes",
    "is_git_folder",
    "is_private_copy",
    "make_git_repository",
    "refresh_copy",
    "repositories_in",
    "shadow_path",
    "thread_root",
    "user_folder",
]
