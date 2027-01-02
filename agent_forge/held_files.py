"""Keep new files outside a project until the user decides about them.

An editor or git can run some files of a project on the user's machine. When a
command creates one, Agent Forge moves it here, to ``~/.agent-forge/held``. The
user then puts it back exactly as shown, or removes it. Nothing is deleted
without an answer.

Commands of the same project may still run while files move, so every step
works on open folders and follows no link.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import shutil
import stat
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge import config as _config
from agent_forge import contained_files
from agent_forge.host_git import names_git_dir
from agent_forge.sandbox.base import protected_workspace_path
from agent_forge.visible_text import visible_text

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

#: Folder at the top of the project that files pass through on their way out.
ASIDE_PREFIX = ".agent-forge-held-"
_MANIFEST = "held.json"
_CHUNK = 1024 * 1024
#: More than this is left in the project, under the hidden folder's name.
MAX_HELD_BYTES = 1024 * 1024 * 1024

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_O_PATH = getattr(os, "O_PATH", 0)
_FOLDER = os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC
_FILE = os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK | _O_CLOEXEC


class HeldFilesError(OSError):
    """Held files could not be put back or found; the message says why."""


@dataclass(frozen=True)
class HeldItem:
    """One file, folder or link that was moved out of the project."""

    path: str
    kind: str
    """``file``, ``folder``, ``link`` or ``other`` (a pipe or a socket, which has no content)."""
    mode: int = 0o644
    size: int = 0
    sha256: str = ""
    target: str = ""
    """Where a link points."""
    replaces: str = ""
    """SHA-256 of the earlier version left in the project, when the file was a changed one."""


@dataclass(frozen=True)
class HeldFiles:
    """What one command left, waiting for an answer."""

    id: str
    project: str
    created_at: str
    run_id: str = ""
    origin: str = ""
    """The command or tool that ran just before the files were found."""
    items: list[HeldItem] = field(default_factory=list)
    left_in: str = ""
    """Hidden folder of the project that still holds the files, when they could not be copied."""

    @property
    def paths(self) -> list[str]:
        """The files and links, without the folders around them."""
        return [item.path for item in self.items if item.kind != "folder"]

    @property
    def has_repository(self) -> bool:
        """Whether a whole Git repository is held, with its commits."""
        return any(
            item.kind == "folder" and names_git_dir(item.path.rsplit("/", 1)[-1])
            for item in self.items
        )


def store_dir(project: str | os.PathLike[str]) -> Path:
    """The folder that keeps the held files of *project*."""
    root = os.path.realpath(project)
    digest = hashlib.sha256(root.encode()).hexdigest()[:12]
    return _config.USER_CONFIG_DIR / "held" / f"{Path(root).name or 'folder'}-{digest}"


def _let_in(name: str, folder: int) -> None:
    """Give the owner back the rights to move and read *name*, a file or a folder.

    A folder without them could neither leave the project nor be read. Links
    and other entries are left alone.
    """
    found = os.stat(name, dir_fd=folder, follow_symlinks=False)
    needed = {stat.S_IFDIR: 0o700, stat.S_IFREG: 0o400}.get(stat.S_IFMT(found.st_mode), 0)
    if found.st_mode & needed == needed:
        return
    if not _O_PATH:
        mode = stat.S_IMODE(found.st_mode) | needed
        os.chmod(name, mode, dir_fd=folder, follow_symlinks=False)
        return
    # Linux changes a mode by path only, so name the open entry instead.
    handle = os.open(name, _O_PATH | _O_NOFOLLOW | _O_CLOEXEC, dir_fd=folder)
    try:
        opened = os.fstat(handle).st_mode
        if stat.S_IFMT(opened) == stat.S_IFMT(found.st_mode):
            os.chmod(f"/proc/self/fd/{handle}", stat.S_IMODE(opened) | needed)
    finally:
        os.close(handle)


def _copy_file(name: str, folder: int, blobs: Path, left: int) -> tuple[int, str]:
    """Copy the regular file *name*; returns its size and hash."""
    source = os.open(name, _FILE, dir_fd=folder)
    with os.fdopen(source, "rb") as reader:
        if not stat.S_ISREG(os.fstat(reader.fileno()).st_mode):
            msg = f"{name} is not a regular file."
            raise OSError(msg)
        digest, size = hashlib.sha256(), 0
        partial = blobs / f"{secrets.token_hex(8)}.partial"
        try:
            with partial.open("xb") as writer:
                while chunk := reader.read(_CHUNK):
                    size += len(chunk)
                    if size > left:
                        msg = "The new files are too large to hold."
                        raise OSError(msg)
                    digest.update(chunk)
                    writer.write(chunk)
            partial.replace(blobs / digest.hexdigest())
        finally:
            partial.unlink(missing_ok=True)
    return size, digest.hexdigest()


def _copy_tree(name: str, folder: int, path: str, blobs: Path, items: list[HeldItem]) -> None:
    """Copy *name* and what is below it into *blobs*, adding each entry to *items*."""
    found = os.stat(name, dir_fd=folder, follow_symlinks=False)
    if stat.S_ISLNK(found.st_mode):
        items.append(HeldItem(path, "link", target=os.readlink(name, dir_fd=folder)))
    elif stat.S_ISREG(found.st_mode):
        left = MAX_HELD_BYTES - sum(item.size for item in items)
        _let_in(name, folder)
        size, digest = _copy_file(name, folder, blobs, left)
        # The owner can always read what is put back, and no file changes who runs it.
        mode = found.st_mode & 0o777 | 0o600
        items.append(HeldItem(path, "file", mode, size, digest))
    elif stat.S_ISDIR(found.st_mode):
        items.append(HeldItem(path, "folder", stat.S_IMODE(found.st_mode)))
        _let_in(name, folder)
        inner = os.open(name, _FOLDER, dir_fd=folder)
        try:
            for entry in sorted(os.listdir(inner)):
                _copy_tree(entry, inner, f"{path}/{entry}", blobs, items)
        finally:
            os.close(inner)
    else:
        items.append(HeldItem(path, "other"))


def _move_aside(root: Path, aside: str, paths: Iterable[str]) -> tuple[dict[str, str], list[str]]:
    """Rename each path into the folder *aside*; returns new names by path, and the failures."""
    moved: dict[str, str] = {}
    stuck: list[str] = []
    top = os.open(root, os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC)
    try:
        os.mkdir(aside, 0o700, dir_fd=top)
        target = os.open(aside, _FOLDER, dir_fd=top)
        try:
            for number, path in enumerate(paths):
                try:
                    with (
                        contained_files.owner_rights(root, path),
                        contained_files.open_parent(root, path) as (folder, name),
                    ):
                        _let_in(name, folder)
                        os.rename(name, str(number), src_dir_fd=folder, dst_dir_fd=target)
                except FileNotFoundError:
                    continue  # the command took it away again
                except OSError:
                    stuck.append(path)
                    continue
                moved[path] = str(number)
        finally:
            os.close(target)
    finally:
        os.close(top)
    return moved, stuck


def _remove_aside(root: Path, aside: str) -> None:
    top = os.open(root, os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC)
    try:
        # Works on open folders, so a link swapped in meanwhile is not followed.
        shutil.rmtree(aside, dir_fd=top)
    finally:
        os.close(top)


def hold(
    project: str | os.PathLike[str],
    paths: Iterable[str],
    *,
    run_id: str = "",
    origin: str = "",
    replaces: Mapping[str, str] | None = None,
) -> tuple[HeldFiles | None, list[str]]:
    """Move *paths* out of *project*.

    Args:
        project: The project folder.
        paths: Files, folders or links, relative to it.
        run_id: The run that was active.
        origin: What ran just before.
        replaces: SHA-256 of the earlier version, for a path that existed before.

    Returns:
        What is held (``None`` when nothing was left to move), and the paths
        that could not be moved and are still in the project.
    """
    root = Path(os.path.realpath(project))
    with contained_files.owner_rights(root):
        return _hold(root, list(paths), run_id, origin, replaces or {})


def _hold(
    root: Path, paths: list[str], run_id: str, origin: str, earlier: Mapping[str, str]
) -> tuple[HeldFiles | None, list[str]]:
    held_id = f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
    aside = f"{ASIDE_PREFIX}{secrets.token_hex(8)}"
    try:
        moved, stuck = _move_aside(root, aside, paths)
    except OSError:
        return None, paths
    if not moved:
        with contextlib.suppress(OSError):
            _remove_aside(root, aside)
        return None, stuck
    items: list[HeldItem] = []
    entry = store_dir(root) / held_id
    left_in = ""
    try:
        (entry / "blobs").mkdir(parents=True, mode=0o700)
        top = os.open(root, os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC)
        try:
            source = os.open(aside, _FOLDER, dir_fd=top)
        finally:
            os.close(top)
        try:
            for path, name in moved.items():
                _copy_tree(name, source, path, entry / "blobs", items)
        finally:
            os.close(source)
    except (OSError, RecursionError):
        # The hidden folder keeps everything, under a name no program looks for.
        left_in = aside
        known = {item.path for item in items}
        items += [HeldItem(path, "other") for path in moved if path not in known]
    items = [HeldItem(**{**asdict(item), "replaces": earlier.get(item.path, "")}) for item in items]
    held = HeldFiles(
        held_id, str(root), datetime.now(UTC).isoformat(), run_id, origin, items, left_in
    )
    try:
        entry.mkdir(parents=True, exist_ok=True)
        _write_manifest(entry, held)
    except OSError:
        # Without the list nobody could put the files back, so the copy does not count.
        return HeldFiles(**{**vars(held), "left_in": aside}), stuck
    if not left_in:
        with contextlib.suppress(OSError):
            _remove_aside(root, aside)
    return held, stuck


def _write_manifest(entry: Path, held: HeldFiles) -> None:
    partial = entry / f"{_MANIFEST}.partial"
    partial.write_text(json.dumps(asdict(held), indent=2), encoding="utf-8")
    partial.replace(entry / _MANIFEST)


def _load(entry: Path) -> HeldFiles | None:
    try:
        raw: dict[str, Any] = json.loads((entry / _MANIFEST).read_text(encoding="utf-8"))
        items = [HeldItem(**item) for item in raw.pop("items")]
        return HeldFiles(**raw, items=items)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def list_held(project: str | os.PathLike[str] | None = None) -> list[HeldFiles]:
    """What waits for an answer, oldest first, for *project* or for every project."""
    base = _config.USER_CONFIG_DIR / "held"
    folders = [store_dir(project)] if project is not None else sorted(base.glob("*"))
    found = [_load(entry) for folder in folders for entry in sorted(folder.glob("*"))]
    return sorted((held for held in found if held is not None), key=lambda held: held.id)


def find_held(held_id: str, project: str | os.PathLike[str] | None = None) -> HeldFiles:
    """The held files called *held_id*.

    Raises:
        HeldFilesError: There are none.
    """
    for held in list_held(project):
        if held.id == held_id:
            return held
    msg = f"No held files are called {visible_text(held_id)}."
    raise HeldFilesError(msg)


def _blob(held: HeldFiles, item: HeldItem) -> bytes:
    data = (store_dir(held.project) / held.id / "blobs" / item.sha256).read_bytes()
    if hashlib.sha256(data).hexdigest() != item.sha256:
        msg = f"The held copy of {visible_text(item.path)} has changed, so it was not put back."
        raise HeldFilesError(msg)
    return data


def content(held: HeldFiles, item: HeldItem) -> bytes | None:
    """What the held file *item* holds, or ``None`` when its copy cannot be read."""
    try:
        return _blob(held, item)
    except OSError:
        return None


def without_record(project: str | os.PathLike[str]) -> list[str]:
    """Hidden folders of *project* that a stopped Agent Forge left, with files nobody lists."""
    try:
        names = [name for name in os.listdir(project) if name.startswith(ASIDE_PREFIX)]
    except OSError:
        return []
    known = {held.left_in for held in list_held(project)} if names else set()
    return sorted(name for name in names if name not in known)


def _in_the_way(root: Path, item: HeldItem) -> bool:
    """Whether the project now has something else at the place of *item*."""
    try:
        with (
            contained_files.owner_rights(root, item.path),
            contained_files.open_parent(root, item.path) as (folder, name),
        ):
            found = os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if item.kind == "folder":
        return not stat.S_ISDIR(found.st_mode)
    if item.kind != "file" or not stat.S_ISREG(found.st_mode):
        return True
    try:
        with contained_files.owner_rights(root, item.path):
            now = hashlib.sha256(contained_files.read_file(root, item.path)).hexdigest()
    except OSError:
        return True
    return now not in (item.sha256, item.replaces)


def keep(held: HeldFiles, *, into: str | os.PathLike[str] | None = None) -> list[str]:
    """Put the held files back in their project, as they were shown.

    Args:
        held: What to put back.
        into: Another folder to put them in, such as when a run worked in a
            temporary copy of the project that is gone.

    Returns:
        The paths put back.

    Raises:
        HeldFilesError: Something else is at one of the paths now, or the files
            could not be copied out. Nothing is lost: they stay held.
    """
    if held.left_in:
        msg = f"These files could not be copied. They are in {Path(held.project) / held.left_in}."
        raise HeldFilesError(msg)
    root = Path(held.project if into is None else os.path.realpath(into))
    if not root.is_dir():
        msg = f"The folder {root} is gone. Choose another one with --into."
        raise HeldFilesError(msg)
    blocked = [visible_text(item.path) for item in held.items if _in_the_way(root, item)]
    if blocked:
        msg = f"The project has other files at {', '.join(blocked[:5])}, so nothing was put back."
        raise HeldFilesError(msg)
    contents = {item.path: _blob(held, item) for item in held.items if item.kind == "file"}
    try:
        for item in held.items:
            with contained_files.owner_rights(root, item.path):
                if item.kind == "folder":
                    contained_files.make_folder(root, item.path)
                elif item.kind == "file":
                    contained_files.write_file(root, item.path, contents[item.path], mode=item.mode)
                elif item.kind == "link":
                    contained_files.write_link(root, item.path, item.target)
    except OSError as exc:
        msg = f"The files could not all be put back: {exc}. They are still held."
        raise HeldFilesError(msg) from exc
    shutil.rmtree(store_dir(held.project) / held.id, ignore_errors=True)
    return held.paths


def remove(held: HeldFiles) -> None:
    """Delete the held files for good."""
    if held.left_in.startswith(ASIDE_PREFIX):
        root = Path(held.project)
        with contextlib.suppress(FileNotFoundError), contained_files.owner_rights(root):
            _remove_aside(root, held.left_in)
    shutil.rmtree(store_dir(held.project) / held.id)


_SHOWN_PATHS = 100
_SHOWN_FILES = 30
_SHOWN_CHARS = 4000


def _reading_order(item: HeldItem) -> tuple[bool, int, str]:
    """What a program runs first: a new repository holds many files that none does."""
    runs = bool(protected_workspace_path(item.path)) or item.kind == "link"
    return (not runs, item.path.count("/"), item.path)


def describe(held: HeldFiles) -> dict[str, Any]:
    """Paths and content for the person who decides, as JSON-ready data.

    Keys: ``created_by``, ``paths``, ``content`` by path, and ``not_shown``,
    which says what was left out. All text is made visible, so a file cannot
    hide part of itself.
    """
    shown = sorted(
        (item for item in held.items if item.kind != "folder"),
        key=_reading_order,
    )
    content: dict[str, str] = {}
    left_out: list[str] = []
    for number, item in enumerate(shown[:_SHOWN_PATHS]):
        path = visible_text(item.path)
        if item.kind == "link":
            content[path] = (
                f"(a link to {visible_text(item.target)}; what is there can change later)"
            )
        elif number >= _SHOWN_FILES:
            content[path] = f"(content not shown, {item.size} bytes)"
        elif item.kind == "other" or held.left_in:
            content[path] = "(content not available)"
        else:
            content[path] = _preview(held, item, left_out)
    if len(shown) > _SHOWN_PATHS:
        left_out.append(f"the names of {len(shown) - _SHOWN_PATHS} more files")
    return {
        "created_by": visible_text(held.origin),
        "paths": [visible_text(item.path) for item in shown[:_SHOWN_PATHS]],
        "content": content,
        "not_shown": left_out,
    }


def _preview(held: HeldFiles, item: HeldItem, left_out: list[str]) -> str:
    path = visible_text(item.path)
    try:
        with (store_dir(held.project) / held.id / "blobs" / item.sha256).open("rb") as handle:
            data = handle.read(_SHOWN_CHARS * 4)
    except OSError:
        return "(content not available)"
    if b"\0" in data:
        return f"(not text, {item.size} bytes)"
    text = data.decode("utf-8", errors="replace")
    if len(text) > _SHOWN_CHARS or len(data) < item.size:
        left_out.append(f"the end of {path}")
        text = text[:_SHOWN_CHARS]
    return visible_text(text)


__all__ = [
    "ASIDE_PREFIX",
    "HeldFiles",
    "HeldFilesError",
    "HeldItem",
    "describe",
    "find_held",
    "hold",
    "keep",
    "list_held",
    "remove",
    "store_dir",
]
