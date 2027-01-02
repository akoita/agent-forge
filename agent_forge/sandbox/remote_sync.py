"""Move a workspace to a remote machine and bring the agent's changes back safely (#294).

Local backends bind-mount the project, so the agent edits the user's files in
place. A remote machine cannot see the host, so :class:`RemoteSandbox` uploads
the project as a tar archive at start and downloads it again at the end.

The archive that comes back was written by code the agent ran, so it is
untrusted. :func:`apply_workspace_archive` only writes regular files,
folders and symlinks that stay inside the project, never follows a symlink
already on the host, never touches a ``.git`` or the protected paths
(:data:`~agent_forge.sandbox.base.PROTECTED_WORKSPACE_PATHS`), and refuses
archives over the size and file limits before it changes anything.
"""

from __future__ import annotations

import io
import os
import posixpath
import stat
import tarfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_forge.host_git import names_git_dir
from agent_forge.llm.errors import SandboxError
from agent_forge.sandbox.base import PROTECTED_WORKSPACE_PATHS, protected_workspace_path
from agent_forge.sandbox.protected_links import holds, lies_in, linked_places

if TYPE_CHECKING:
    from collections.abc import Sequence

#: Largest workspace archive accepted in either direction.
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
#: Most entries accepted in an archive that comes back.
MAX_ARCHIVE_ENTRIES = 100_000
#: Folders whose contents never come back from the machine. ``.git`` is the
#: host's history; letting the agent replace it would let it plant hooks or
#: config (TM-09). Changes are read from the working tree, not from commits.
NEVER_SYNCED: tuple[str, ...] = (".git", *PROTECTED_WORKSPACE_PATHS)


class WorkspaceSyncError(SandboxError):
    """The archive from the remote machine was refused; the host folder is unchanged."""


@dataclass
class SyncReport:
    """What :func:`apply_workspace_archive` changed in the host folder."""

    written: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def _is_never_synced(rel: str, linked: Sequence[str] = ()) -> bool:
    """Return True for any git folder and the protected paths, under any spelling.

    *linked* holds what links at protected paths lead to; it is protected as well.

    A repository inside the project, such as a submodule, has its own ``.git``.

    The remote machine keeps case, so a command there can make ``.GIT/config``.
    Written to a disk that ignores case, that would be the real file.
    """
    parts = posixpath.normpath(rel).split("/")
    return (
        any(map(names_git_dir, parts))
        or bool(protected_workspace_path(rel))
        or lies_in("/".join(parts), linked)
    )


def pack_workspace(repo_path: str | Path, *, max_bytes: int = MAX_ARCHIVE_BYTES) -> bytes:
    """Return a gzip tar of *repo_path*, ``.git`` included, for upload.

    Symlinks are stored as links, never followed, so a link to a host file
    does not upload that file.

    Raises:
        WorkspaceSyncError: The archive would exceed *max_bytes*.
    """
    root = Path(repo_path)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames.sort()
            for name in [*sorted(dirnames), *sorted(filenames)]:
                full = Path(dirpath) / name
                rel = full.relative_to(root).as_posix()
                info = archive.gettarinfo(str(full), arcname=rel)
                if info.isreg():
                    with full.open("rb") as handle:
                        archive.addfile(info, handle)
                elif info.isdir() or info.issym():
                    archive.addfile(info)
                if buffer.tell() > max_bytes:
                    msg = (
                        f"The workspace is larger than {max_bytes // (1024 * 1024)} MiB "
                        "compressed, too large to send to a remote sandbox."
                    )
                    raise WorkspaceSyncError(msg)
    return buffer.getvalue()


def _clean_member_path(name: str) -> str:
    """The member's path relative to the workspace, or raise when it escapes."""
    stripped = name
    while stripped.startswith("./"):
        stripped = stripped[2:]
    stripped = stripped.rstrip("/")
    if name and not name.startswith("/") and posixpath.normpath(stripped or ".") == ".":
        return ""
    normalized = posixpath.normpath(stripped) if stripped else ""
    if (
        not name
        or not normalized
        or name.startswith("/")
        or "\\" in name
        or "\x00" in name
        or normalized == ".."
        or normalized.startswith("../")
    ):
        msg = f"Refused archive entry {name!r}: it points outside the workspace."
        raise WorkspaceSyncError(msg)
    return normalized


def _check_link(rel: str, target: str) -> None:
    if not target or target.startswith("/") or "\x00" in target:
        msg = f"Refused symlink {rel!r} -> {target!r}: links must be relative."
        raise WorkspaceSyncError(msg)
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(rel), target))
    if resolved == ".." or resolved.startswith("../"):
        msg = f"Refused symlink {rel!r} -> {target!r}: it points outside the workspace."
        raise WorkspaceSyncError(msg)


def _read_members(
    data: bytes, *, max_bytes: int, max_entries: int
) -> tuple[dict[str, tarfile.TarInfo], tarfile.TarFile]:
    """Validate every member before anything is written; return them by path."""
    if len(data) > max_bytes:
        msg = f"The workspace archive from the remote sandbox is over {max_bytes} bytes."
        raise WorkspaceSyncError(msg)
    try:
        archive = tarfile.open(fileobj=io.BytesIO(data), mode="r:*")  # noqa: SIM115
        members = archive.getmembers()
    except (tarfile.TarError, EOFError, OSError) as exc:
        msg = f"The workspace archive from the remote sandbox is not readable: {exc}"
        raise WorkspaceSyncError(msg) from exc
    if len(members) > max_entries:
        archive.close()
        msg = f"The workspace archive has {len(members)} entries; the limit is {max_entries}."
        raise WorkspaceSyncError(msg)
    total = 0
    by_path: dict[str, tarfile.TarInfo] = {}
    try:
        for member in members:
            rel = _checked_member(member)
            if not rel:
                continue  # the workspace folder itself
            total += member.size if member.isreg() else 0
            by_path[rel] = member
    except WorkspaceSyncError:
        archive.close()
        raise
    if total > max_bytes * 4:
        archive.close()
        msg = "The workspace archive expands to more than the allowed size."
        raise WorkspaceSyncError(msg)
    return by_path, archive


def _checked_member(member: tarfile.TarInfo) -> str:
    """Validate one archive entry; return its path, ``""`` for the workspace folder."""
    rel = _clean_member_path(member.name)
    if not rel:
        if member.isdir():
            return ""
        msg = "Refused archive entry for the workspace root: it is not a folder."
        raise WorkspaceSyncError(msg)
    if member.issym():
        _check_link(rel, member.linkname)
    elif not (member.isreg() or member.isdir()):
        # Hard links, devices and FIFOs are never part of a source tree.
        msg = f"Refused archive entry {rel!r}: only files, folders and symlinks sync back."
        raise WorkspaceSyncError(msg)
    return rel


def _host_files(root: Path, linked: Sequence[str]) -> set[str]:
    found: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir
        dirnames[:] = [
            d for d in dirnames if not _is_never_synced(posixpath.join(rel_dir, d), linked)
        ]
        for name in filenames:
            rel = posixpath.join(rel_dir, name) if rel_dir else name
            if not _is_never_synced(rel, linked):
                found.add(rel)
        for name in dirnames:
            full = Path(dirpath) / name
            if full.is_symlink():
                found.add(posixpath.join(rel_dir, name) if rel_dir else name)
    return found


def _safe_parent(root: Path, rel: str) -> Path:
    """Create *rel*'s parent folders inside *root* without following any symlink."""
    current = root
    for part in Path(rel).parts[:-1]:
        current = current / part
        try:
            mode = os.lstat(current).st_mode
        except FileNotFoundError:
            current.mkdir()
            continue
        if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
            # A symlink or a file where the archive wants a folder: replace it,
            # never write through it.
            current.unlink()
            current.mkdir()
    return current


def _remove(path: Path) -> None:
    mode = os.lstat(path).st_mode
    if stat.S_ISDIR(mode) and not stat.S_ISLNK(mode):
        for child in path.iterdir():
            _remove(child)
        path.rmdir()
    else:
        path.unlink()


def apply_workspace_archive(
    repo_path: str | Path,
    data: bytes,
    *,
    max_bytes: int = MAX_ARCHIVE_BYTES,
    max_entries: int = MAX_ARCHIVE_ENTRIES,
) -> SyncReport:
    """Make *repo_path* match the archive, outside ``.git`` and the protected paths.

    Files in the archive are written; files missing from it are deleted. The
    whole archive is validated first, so a refused archive changes nothing.

    Raises:
        WorkspaceSyncError: An entry escapes the workspace, is not a file,
            folder or relative symlink, or a limit is exceeded.
    """
    root = Path(repo_path).resolve()
    members, archive = _read_members(data, max_bytes=max_bytes, max_entries=max_entries)
    report = SyncReport()
    linked = linked_places(root, PROTECTED_WORKSPACE_PATHS)
    with archive:
        for rel in sorted(_host_files(root, linked) - set(members)):
            path = root / rel
            if os.path.lexists(path):
                _remove(path)
                report.deleted.append(rel)
        for rel, member in sorted(members.items()):
            # A file or link in place of a folder on the way would take the place along.
            swaps = not member.isdir() and holds(rel, (*PROTECTED_WORKSPACE_PATHS, *linked))
            if swaps or _is_never_synced(rel, linked) or _would_lose_repository(root / rel, member):
                report.skipped.append(rel)
            elif _apply_member(root, rel, member, archive):
                report.written.append(rel)
    _drop_escaping_links(root, report, linked)
    return report


def _would_lose_repository(target: Path, member: tarfile.TarInfo) -> bool:
    """Whether writing *member* would remove a folder that holds a repository's ``.git``."""
    if member.isdir() or target.is_symlink() or not target.is_dir():
        return False
    return any(
        names_git_dir(name) for _, folders, files in os.walk(target) for name in (*folders, *files)
    )


def _clear_for(target: Path, *, want_dir: bool) -> None:
    """Remove whatever sits at *target* that the new entry cannot reuse safely."""
    if not os.path.lexists(target):
        return
    mode = os.lstat(target).st_mode
    is_real_dir = stat.S_ISDIR(mode) and not stat.S_ISLNK(mode)
    if stat.S_ISLNK(mode) or is_real_dir != want_dir:
        _remove(target)


def _apply_member(root: Path, rel: str, member: tarfile.TarInfo, archive: tarfile.TarFile) -> bool:
    """Write one validated entry under *root*; return True when the host changed."""
    target = _safe_parent(root, rel) / Path(rel).name
    _clear_for(target, want_dir=member.isdir())
    if member.isdir():
        target.mkdir(exist_ok=True)
        return False
    if member.issym():
        os.symlink(member.linkname, target)
        return True
    source = archive.extractfile(member)
    if source is None:  # pragma: no cover - regular members always have data
        return False
    content = source.read()
    executable = bool(member.mode & 0o111)
    if (
        target.exists()
        and target.read_bytes() == content
        and bool(os.lstat(target).st_mode & 0o111) == executable
    ):
        return False
    # O_NOFOLLOW: never write through a link that appeared meanwhile.
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "wb") as handle:
        handle.write(content)
    os.chmod(target, 0o755 if executable else 0o644)
    return True


def _drop_escaping_links(root: Path, report: SyncReport, linked: Sequence[str]) -> None:
    """Remove written symlinks whose real target leaves the workspace or enters ``.git``.

    Each link target was checked on its own, but links can combine (``a ->
    c/..`` with ``c -> .``), so the final tree on disk is the only reliable
    judge. Resolving it with :func:`os.path.realpath` follows every link.
    """
    for rel in list(report.written):
        path = root / rel
        if not path.is_symlink():
            continue
        real = Path(os.path.realpath(path))
        inside = real == root or root in real.parents
        if inside:
            inner = real.relative_to(root).as_posix()
            if inner != "." and _is_never_synced(inner, linked):
                inside = False
        if not inside:
            path.unlink()
            report.written.remove(rel)
            report.skipped.append(rel)
