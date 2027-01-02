"""Find what a command left in the project paths that editors and git run files from.

A sandbox mounts :data:`~agent_forge.sandbox.base.PROTECTED_WORKSPACE_PATHS`
read-only when they exist. It cannot do that for one that is missing, because
the mount would create it in the user's folder. So Agent Forge compares these
paths before and after each command, whatever the command says it does.

:class:`ProjectWatch` keeps the comparison of one project folder. All runs in
that folder share it. It only looks and moves files; asking a person is
:mod:`agent_forge.agent.new_protected_files`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import stat
import threading
import weakref
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from agent_forge import contained_files, held_files
from agent_forge.host_git import loose_name, names_git_dir
from agent_forge.linked_folders import linked_git_places
from agent_forge.sandbox.base import PROTECTED_WORKSPACE_PATHS
from agent_forge.sandbox.protected_links import linked_places

if TYPE_CHECKING:
    from collections.abc import Callable, Container, Iterable

    from agent_forge.held_files import HeldFiles

#: What is compared. ``.git/commondir`` makes git read its settings elsewhere.
COMPARED_PATHS: tuple[str, ...] = (*PROTECTED_WORKSPACE_PATHS, ".git/commondir")

#: A protected folder with more files than this is listed as changed each time.
MAX_FILES = 20_000
#: A file up to this size is kept in memory, so an unwanted change can be undone.
_MAX_COPY_BYTES = 1024 * 1024
_MAX_COPIES_BYTES = 32 * 1024 * 1024

#: Agent Forge's own entries at the top of a project.
_OWN_ENTRIES = (held_files.ASIDE_PREFIX, ".agent_forge_rpc_", ".af-")

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_TOP = os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC
_FOLDER = _TOP | _O_NOFOLLOW
_READ = 0o500  # list a folder, and reach what is in it

_T = TypeVar("_T")
_Tree = dict[str, Any]
_Signature = tuple[Any, ...]
_TOO_MANY: _Signature = ("too many files",)
#: Stands for a file whose content is not yet known to be the one a person agreed to.
_UNCONFIRMED: _Signature = ("unconfirmed",)


def _key(name: str, *, top: bool) -> str:
    """*name* as the least strict disk reads it."""
    return ".git" if top and names_git_dir(name) else loose_name(name)


def _table(extra: Iterable[str]) -> _Tree:
    """The compared paths as nested names; an empty dict ends a path."""
    tree: _Tree = {}
    for path in (*COMPARED_PATHS, *extra):
        node = tree
        parts = [part for part in path.split("/") if part and part != "."]
        if not parts or ".." in parts:
            continue
        for depth, part in enumerate(parts):
            key = _key(part, top=depth == 0)
            if key in node and not node[key]:
                break  # a shorter path already covers this one
            node = node.setdefault(key, {})
        else:
            node.clear()
    return tree


@dataclass
class Snapshot:
    """The protected paths of a project at one moment."""

    files: dict[str, _Signature] = field(default_factory=dict)
    folders: set[str] = field(default_factory=set)
    opaque: dict[str, _Signature] = field(default_factory=dict)
    """Folders that could not be read, or hold too many files to compare."""
    unknown: set[str] = field(default_factory=set)
    """Those of them whose content was never seen, so nothing in them counts as new."""
    hidden: set[str] = field(default_factory=set)
    """Every hidden name at the top of the project."""

    def forget(self, path: str, *, itself: bool = True) -> None:
        """Drop what is below *path*, and *path* unless *itself* is false."""
        inside = f"{path}/"
        gone = [p for p in self.files if p.startswith(inside) or (itself and p == path)]
        for name in gone:
            del self.files[name]
        self.folders = {
            p for p in self.folders if not p.startswith(inside) and not (itself and p == path)
        }

    def carry(self, path: str, earlier: Snapshot) -> None:
        """Take what *earlier* knew about the folder *path* instead of what is here."""
        self.forget(path)
        inside = f"{path}/"
        self.files |= {p: s for p, s in earlier.files.items() if f"{p}/".startswith(inside)}
        self.folders |= {p for p in earlier.folders if f"{p}/".startswith(inside)}


class _TooManyFilesError(Exception):
    pass


def _signature(found: os.stat_result) -> _Signature:
    # The change time is set by the system, so a command cannot put it back.
    return (found.st_mode, found.st_size, found.st_mtime_ns, found.st_ctime_ns, found.st_ino)


class _Scan:
    def __init__(self, tree: _Tree, root: Path, leave: Container[str] | None) -> None:
        self.tree = tree
        self.root = root
        self.leave = leave
        self.result = Snapshot()

    def run(self) -> Snapshot:
        with contained_files.owner_rights(self.root, rights=_READ):
            return self._top()

    def _top(self) -> Snapshot:
        top = os.open(self.root, _TOP)
        try:
            names = os.listdir(top)
            self.result.hidden = {
                name for name in names if name.startswith(".") and not name.startswith(_OWN_ENTRIES)
            }
            self._level(top, names, self.tree, "")
        finally:
            os.close(top)
        return self.result

    def _level(self, folder: int, names: list[str], tree: _Tree, parent: str) -> None:
        for name in sorted(names):
            node = tree.get(_key(name, top=not parent))
            if node is None:
                continue
            path = f"{parent}{name}"
            try:
                found = os.stat(name, dir_fd=folder, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISDIR(found.st_mode):
                try:
                    self._folder(name, folder, path, node, found, [0])
                except _TooManyFilesError:
                    self.result.forget(path, itself=False)
                    self.result.opaque[path] = _TOO_MANY
            elif not node or stat.S_ISLNK(found.st_mode) or _key(path, top=True) == ".git":
                # A link stands for what is behind it, and a `.git` file names a folder.
                self.result.files[path] = _signature(found)

    def _folder(
        self,
        name: str,
        folder: int,
        path: str,
        node: _Tree,
        found: os.stat_result,
        count: list[int],
    ) -> None:
        self.result.folders.add(path)
        closed = found.st_mode & _READ != _READ
        if closed and self.leave is not None and path not in self.leave:
            with contained_files.owner_rights(self.root, f"{path}/_", rights=_READ):
                self._inside(name, folder, path, node, found, count)
        else:
            self._inside(name, folder, path, node, found, count)

    def _inside(
        self,
        name: str,
        folder: int,
        path: str,
        node: _Tree,
        found: os.stat_result,
        count: list[int],
    ) -> None:
        try:
            inner = os.open(name, _FOLDER, dir_fd=folder)
            try:
                if node:
                    self._level(inner, os.listdir(inner), node, f"{path}/")
                else:
                    self._everything(inner, f"{path}/", count)
            finally:
                os.close(inner)
        except (OSError, RecursionError):
            self.result.forget(path, itself=False)
            self.result.opaque[path] = ("unreadable", *_signature(found))

    def _everything(self, folder: int, parent: str, count: list[int]) -> None:
        for name in sorted(os.listdir(folder)):
            count[0] += 1
            if count[0] > MAX_FILES:
                raise _TooManyFilesError
            path = f"{parent}{name}"
            try:
                found = os.stat(name, dir_fd=folder, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISDIR(found.st_mode):
                self._folder(name, folder, path, {}, found, count)
            else:
                self.result.files[path] = _signature(found)


def scan(
    root: str | os.PathLike[str], extra: Iterable[str] = (), *, leave: Container[str] | None = None
) -> Snapshot:
    """Read the protected paths of *root*, and those the user added in *extra*.

    A folder that its owner cannot read is opened for a moment when *leave* is
    given and does not name it. Otherwise it is only reported as unreadable.

    Only these paths and one listing of *root* are read, so the cost does not
    grow with the project.
    """
    return _Scan(_table(extra), Path(root), leave).run()


@dataclass
class Found:
    """What one comparison found."""

    changed: list[str] = field(default_factory=list)
    """Created, changed or removed, and left as it is."""
    held: HeldFiles | None = None
    """New or changed files that were moved out."""
    stuck: list[str] = field(default_factory=list)
    """Files that could not be moved out, or whose earlier version could not be put back."""
    hidden: list[str] = field(default_factory=list)
    """Other new hidden entries at the top of the project, for information."""

    def __bool__(self) -> bool:
        return bool(self.changed or self.held or self.stuck or self.hidden)


@dataclass(frozen=True)
class _Copy:
    """What a file or link was, to compare with and to put back."""

    mode: int = 0
    sha256: str = ""
    size: int = 0
    target: str | None = None
    """Where a link points; ``None`` for a file."""
    data: bytes | None = None
    """The content, when it is small enough to keep."""

    def same(self, other: _Copy) -> bool:
        return replace(self, data=None) == replace(other, data=None)

    @property
    def can_be_put_back(self) -> bool:
        return self.target is not None or self.data is not None


def _expected(held: HeldFiles) -> dict[str, _Copy]:
    """The files of *held* as they were shown, by path."""
    out: dict[str, _Copy] = {}
    for item in held.items:
        if item.kind == "link":
            out[item.path] = _Copy(target=item.target)
        elif item.kind == "file":
            data = held_files.content(held, item) if item.size <= _MAX_COPY_BYTES else None
            out[item.path] = _Copy(item.mode, item.sha256, item.size, data=data)
    return out


class ProjectWatch:
    """Compares the protected paths of one project folder over time."""

    def __init__(self, root: Path, extra: tuple[str, ...] = ()) -> None:
        """Take the first picture of *root*; *extra* holds the user's own paths."""
        self.root = root
        self._linked: tuple[str, ...] = ()
        """The places that :meth:`_with_linked` added."""
        self.extra = self._with_linked(extra)
        self._lock = threading.Lock()
        self._active = 0
        self._may_run: set[int] = set()
        self._read_only: dict[int, frozenset[str] | None] = {}
        self._seen = Snapshot()
        self._gone: set[str] = set()
        self._unreplaceable: set[str] = set()
        """Replaced while no copy was kept, so the user's own file cannot be told apart."""
        self._stuck: set[str] = set()
        """What could not be moved out, so every comparison tries again."""
        self._copies: dict[str, tuple[_Signature, _Copy]] = {}
        self._accept_all()

    # -- turns ---------------------------------------------------------------

    def begin(
        self,
        extra: tuple[str, ...],
        *,
        hold: bool,
        sandbox: int = 0,
        read_only: frozenset[str] | None = frozenset(),
    ) -> Found:
        """Start a turn.

        What changed since the last turn is the user's own work and is not
        looked at, unless a command could still run in between.
        """
        with self._lock:
            # While a command can run, what was watched stays: it can change what
            # the project says about these places, and one it made would be lost.
            could_change = self._active or self._may_run
            extra = self._with_linked(extra, self._linked if could_change else ())
            if extra != self.extra:
                self._watch_more(extra)
            self._active += 1
            self._read_only[sandbox] = read_only
            left = held_files.without_record(self.root)
            if self._active == 1 and not self._may_run:
                with contextlib.suppress(OSError):
                    self._accept_all()
                if not self._stuck:
                    return Found(stuck=left)
        found = self.check(hold=hold, sandbox=sandbox, read_only=read_only)
        found.stuck += left
        return found

    def _with_linked(self, extra: tuple[str, ...], known: tuple[str, ...] = ()) -> tuple[str, ...]:
        """*extra*, the ``.git`` of each folder that holds another repository on record,
        what a link at a protected path leads to, and the *known* ones of before.
        """
        now = (*linked_git_places(self.root), *linked_places(self.root, COMPARED_PATHS))
        self._linked = tuple(dict.fromkeys((*known, *now)))
        return tuple(dict.fromkeys((*extra, *self._linked)))

    def _watch_more(self, extra: tuple[str, ...]) -> None:
        """Watch the paths of *extra* as they are now; the others keep their history."""
        now = scan(self.root, extra)
        new = {path for path in (*now.files, *now.folders) if self._root_of(path) is None}
        self._seen.files |= {p: s for p, s in now.files.items() if p in new}
        self._seen.folders |= {p for p in now.folders if p in new}
        self._seen.unknown |= {p for p in now.opaque if p in new}
        self._seen.opaque |= {p: s for p, s in now.opaque.items() if p in new}
        self.extra = extra
        self._refresh_copies()

    def end(self, sandbox: int, *, may_run: bool) -> None:
        """End a turn; *may_run* says that a command in *sandbox* could still be running."""
        with self._lock:
            self._active = max(0, self._active - 1)
            if may_run:
                self._may_run.add(sandbox)
            else:
                self._forget_sandbox(sandbox)

    def stopped(self, sandbox: int, *, hold: bool) -> Found:
        """Compare once more after *sandbox* stopped, when a command could still run in it."""
        if sandbox not in self._may_run:
            return Found()
        found = self.check(hold=hold)
        with self._lock:
            self._forget_sandbox(sandbox)
        return found

    def could_run(self, sandbox: int) -> bool:
        """Whether a command of an earlier turn could still run in *sandbox*."""
        return sandbox in self._may_run

    def _forget_sandbox(self, sandbox: int) -> None:
        self._may_run.discard(sandbox)
        self._read_only.pop(sandbox, None)

    # -- comparing -----------------------------------------------------------

    def check(
        self,
        *,
        hold: bool,
        accepted: Iterable[str] = (),
        run_id: str = "",
        origin: str = "",
        sandbox: int | None = None,
        read_only: frozenset[str] | None = frozenset(),
    ) -> Found:
        """Compare with the last picture, and take a new one.

        Args:
            hold: Move new files out. Otherwise they stay and are only reported.
            accepted: Paths that a person already allowed this tool to write.
            run_id: The run, for the record.
            origin: What ran just before, for the person who decides.
            sandbox: The sandbox the tool ran in, if any.
            read_only: Its :attr:`~agent_forge.sandbox.base.Sandbox.read_only_paths`.
        """
        with self._lock:
            if sandbox is not None:
                self._read_only[sandbox] = read_only
            return self._check(hold, {self._loose(path) for path in accepted}, run_id, origin)

    def _check(self, hold: bool, accepted: set[str], run_id: str, origin: str) -> Found:
        before = self._seen
        try:
            after = self._look()
        except OSError:
            # A folder that is gone holds nothing; one that cannot be read may.
            return Found(changed=["."] if self.root.exists() else [])
        found = Found(changed=self._cannot_compare(before, after))
        units: list[str] = []
        earlier: dict[str, _Copy] = {}
        for path in self._differences(before, after):
            if within := next((p for p in before.unknown if path.startswith(f"{p}/")), ""):
                found.changed += [within] if within not in found.changed else []
                continue
            copy = self._copies[path][1] if path in self._copies else None
            stays = path not in after.files or self._loose(path) in accepted
            # Without the earlier version, moving the file out would lose it.
            lost = path in self._unreplaceable
            if path in before.files and (copy is None or not copy.can_be_put_back):
                lost = True
                if path in after.files:
                    self._unreplaceable.add(path)
            if stays or lost or not hold or self._cannot_be_a_command(path):
                found.changed.append(path)
                continue
            unit = path if path in before.files else self._new_part(path, before)
            if unit not in units:
                units.append(unit)
            if copy is not None and path not in self._gone:
                earlier[path] = copy
        self._remember(before, after)
        self._stuck = set()
        if units:
            found.held, found.stuck = held_files.hold(
                self.root,
                units,
                run_id=run_id,
                origin=origin,
                replaces={path: copy.sha256 for path, copy in earlier.items()},
            )
            self._stuck = set(found.stuck)
            self._move_on(units, before, earlier, found)
        self._refresh_copies()
        named = {path.split("/")[0] for path in (*found.changed, *units)}
        found.hidden = sorted(after.hidden - before.hidden - named)
        return found

    def _look(self, *, new_is_known: bool = False) -> Snapshot:
        """Scan, and keep what was known about folders that cannot be compared now."""
        before = self._seen
        now = scan(self.root, self.extra, leave=None if new_is_known else before.unknown)
        for path, why in now.opaque.items():
            if path in before.folders:
                now.carry(path, before)
                if path in before.unknown:
                    now.unknown.add(path)
            elif new_is_known:
                now.unknown.add(path)
            else:
                now.files[path] = why
        return now

    def _cannot_compare(self, before: Snapshot, after: Snapshot) -> list[str]:
        """Folders that existed before and cannot be compared now, as one entry each."""
        return [
            path
            for path, why in after.opaque.items()
            if path not in after.files and (why == _TOO_MANY or before.opaque.get(path) != why)
        ]

    def _differences(self, before: Snapshot, after: Snapshot) -> list[str]:
        """Paths created, changed or removed."""
        out: list[str] = []
        for path in sorted(before.files.keys() | after.files.keys()):
            old, new = before.files.get(path), after.files.get(path)
            if old == new or (new is None and path in self._gone):
                continue
            if old is None or new is None or not self._same_content(path, new):
                out.append(path)
        return out

    def _remember(self, before: Snapshot, after: Snapshot) -> None:
        """Make *after* the last picture.

        What was removed stays known, so a folder that a command moves away and
        back again is still the user's.
        """
        self._gone = {path for path in before.files if path not in after.files}
        for path in self._gone:
            after.files[path] = before.files[path]
        after.folders |= before.folders
        # Their content was never seen, so it is not new when it can be read.
        after.unknown |= before.unknown
        self._seen = after

    def _accept_all(self) -> None:
        """Take the project as it is now for the user's own work, except what is stuck."""
        now = self._look(new_is_known=True)
        for unit in self._stuck:
            now.carry(unit, self._seen)
            # Closed by a command, so what it holds is not the user's.
            now.unknown = {p for p in now.unknown if not f"{p}/".startswith(f"{unit}/")}
        readable = now.folders - now.opaque.keys()
        self._remember(self._seen, now)
        self._seen.unknown -= readable
        self._refresh_copies()

    def _move_on(
        self, units: list[str], before: Snapshot, earlier: dict[str, _Copy], found: Found
    ) -> None:
        """Forget what was moved out of *units*, and put *earlier* versions back.

        What *before* knew at the same paths stays known: a command can have
        moved it aside, and may move it back. The same picture is kept of what
        is stuck, so the next comparison finds it again.
        """
        for unit in units:
            self._seen.carry(unit, before)
            if unit in self._stuck:
                continue
            inside = f"{unit}/"
            self._gone |= {p for p in before.files if f"{p}/".startswith(inside)}
            if unit not in before.hidden:
                self._seen.hidden.discard(unit)
        for path, copy in earlier.items():
            if path in self._stuck:
                continue
            try:
                with contained_files.owner_rights(self.root, path):
                    if copy.target is not None:
                        contained_files.write_link(self.root, path, copy.target)
                    elif copy.data is not None:
                        contained_files.write_file(self.root, path, copy.data, mode=copy.mode)
            except OSError:
                found.stuck.append(path)
                continue
            self._gone.discard(path)
            self._expect(path, copy)

    def kept(self, expected: dict[str, _Copy]) -> None:
        """Take note that a person had these files put back, so they are not found again.

        Only what was shown counts: other content at the same path is a new change.
        """
        with self._lock:
            for path, copy in expected.items():
                self._expect(path, copy)
                self._seen.folders |= {str(p) for p in Path(path).parents if p.name}
                self._gone.discard(path)
                if (top := path.split("/")[0]).startswith("."):
                    self._seen.hidden.add(top)

    def _expect(self, path: str, copy: _Copy) -> None:
        """Know *path* as *copy*, whatever it holds by now."""
        signature = self._stat(path)
        now = self._read(path, signature) if signature is not None else None
        same = signature is not None and now is not None and now.same(copy)
        self._seen.files[path] = signature if same and signature is not None else _UNCONFIRMED
        self._copies[path] = (self._seen.files[path], now if same and now is not None else copy)

    # -- helpers, under the lock ---------------------------------------------

    def _loose(self, path: str) -> str:
        parts = os.path.normpath(path).split("/")
        return "/".join(_key(part, top=depth == 0) for depth, part in enumerate(parts))

    def _root_of(self, path: str) -> str | None:
        """The table entry *path* lies in, or the part of it that *path* reaches."""
        node, taken = _table(self.extra), []
        for part in self._loose(path).split("/"):
            if part not in node:
                return None
            taken.append(part)
            node = node[part]
            if not node:
                break
        return "/".join(taken)

    def _cannot_be_a_command(self, path: str) -> bool:
        """Whether every sandbox that ran a command here mounts *path* read-only."""
        return all(
            any(f"{path}/".startswith(f"{mounted}/") for mounted in read_only)
            for read_only in self._read_only.values()
            if read_only is not None
        )

    def _new_part(self, path: str, before: Snapshot) -> str:
        """The highest new folder that *path* is in, or *path* itself.

        A shared folder such as ``.agents`` also holds ordinary files, so
        nothing above the protected part is taken. A new ``.git`` is taken whole.
        """
        parts = path.split("/")
        top = _key(parts[0], top=True) == ".git"
        first = 1 if top else len((self._root_of(path) or "").split("/"))
        for depth in range(first, len(parts)):
            folder = "/".join(parts[:depth])
            if folder not in before.folders:
                return folder
        return path

    def _reaching(self, path: str, act: Callable[[], _T]) -> _T:
        """*act* on *path*, also when a command closed a folder on the way."""
        try:
            return act()
        except PermissionError:
            with contained_files.owner_rights(self.root, path, rights=_READ):
                return act()

    def _stat(self, path: str) -> _Signature | None:
        def look() -> _Signature:
            with contained_files.open_parent(self.root, path) as (folder, name):
                return _signature(os.stat(name, dir_fd=folder, follow_symlinks=False))

        try:
            return self._reaching(path, look)
        except OSError:
            return None

    def _read(self, path: str, signature: _Signature, limit: int = _MAX_COPY_BYTES) -> _Copy | None:
        """The file or link at *path*; ``None`` when it is not the one of *signature*."""

        def look() -> _Copy:
            if stat.S_ISLNK(signature[0]):
                with contained_files.open_parent(self.root, path) as (folder, name):
                    return _Copy(target=os.readlink(name, dir_fd=folder))
            data = contained_files.read_file(self.root, path, max_bytes=limit)
            digest = hashlib.sha256(data).hexdigest()
            return _Copy(stat.S_IMODE(signature[0]), digest, len(data), data=data)

        try:
            copy = self._reaching(path, look)
        except (OSError, ValueError):
            return None
        # Read again, because a command may have changed it in between.
        return copy if self._stat(path) == signature else None

    @staticmethod
    def _too_large(signature: _Signature) -> bool:
        return isinstance(signature[1], int) and signature[1] > _MAX_COPY_BYTES

    def _same_content(self, path: str, new: _Signature) -> bool:
        if path not in self._copies or not isinstance(new[0], int):
            return False
        copy = self._copies[path][1]
        now = self._read(path, new, max(copy.size, 1))
        return now is not None and now.same(copy)

    def _refresh_copies(self) -> None:
        """Keep the small files and links as they are now, to undo a change to one."""
        copies: dict[str, tuple[_Signature, _Copy]] = {}
        total = 0
        for path, signature in self._seen.files.items():
            known = self._copies.get(path)
            if known is None or (known[0] != signature and path not in self._gone):
                now = self._read(path, signature) if isinstance(signature[0], int) else None
                if now is not None:
                    known = (signature, now)
                elif known is None or self._too_large(signature):
                    continue
                # Otherwise it cannot be read right now: the earlier copy still counts.
            size = len(known[1].data or b"")
            if total + size <= _MAX_COPIES_BYTES:
                total += size
                copies[path] = known
        self._copies = copies


_stopped: weakref.WeakKeyDictionary[Any, Callable[[], None]] = weakref.WeakKeyDictionary()


def when_stopped(sandbox: object, call: Callable[[], None]) -> None:
    """Have *call* run once *sandbox* has stopped; a later one replaces it."""
    with contextlib.suppress(TypeError):
        _stopped[sandbox] = call


async def sandbox_stopped(sandbox: object) -> None:
    """Look at what the last commands of *sandbox* left. Call it after ``stop()``."""
    call = _stopped.pop(sandbox, None)
    if call is not None:
        await asyncio.to_thread(call)


_watches: dict[str, ProjectWatch] = {}
_watches_lock = threading.Lock()


def watch(root: str | os.PathLike[str], extra: tuple[str, ...] = ()) -> ProjectWatch | None:
    """The one watch of the project folder *root*, or ``None`` when it cannot be read."""
    real = os.path.realpath(root)
    with _watches_lock:
        found = _watches.get(real)
        if found is None:
            try:
                found = ProjectWatch(Path(real), extra)
            except OSError:
                return None
            _watches[real] = found
        return found


def answer(held: HeldFiles, *, keep: bool, into: str | os.PathLike[str] | None = None) -> list[str]:
    """Put *held* back in the project, or delete it for good, as the user decided.

    Returns:
        The paths put back; none after a removal.

    Raises:
        HeldFilesError: The files could not be put back. They are still held.
    """
    if not keep:
        held_files.remove(held)
        return []
    expected = _expected(held)
    kept = held_files.keep(held, into=into)
    with _watches_lock:
        found = _watches.get(os.path.realpath(into or held.project))
    if found is not None:
        # A run in this folder must not ask again.
        found.kept(expected)
    return kept


__all__ = [
    "COMPARED_PATHS",
    "MAX_FILES",
    "Found",
    "ProjectWatch",
    "Snapshot",
    "answer",
    "sandbox_stopped",
    "scan",
    "watch",
    "when_stopped",
]
