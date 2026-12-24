"""Workspace checkpoints for interactive sessions (ADR-034, #339).

The session's host snapshots its folder into a private git object store outside
it, before each turn and after each tool call that changed files. A rewind
restores captured paths byte for byte. The user's own repository, index and
branches are never touched, and folders that are not git repositories work
the same way.
"""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import itertools
import json
import os
import shutil
import subprocess
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from agent_forge.host_git import git_argv
from agent_forge.workspace_history.hunks import file_hunks, is_binary, merge, whole_file_hunk

#: Environment variable that moves the checkpoint store.
CHECKPOINT_DIR_ENV = "AGENT_FORGE_CHECKPOINT_DIR"
_DEFAULT_ROOT = Path.home() / ".agent-forge" / "checkpoints"

#: Files larger than this are not captured, and are listed on the checkpoint.
MAX_FILE_BYTES = 10 * 1024 * 1024
#: Checkpoints older than this are pruned.
MAX_AGE_SECONDS = 14 * 24 * 3600

_REF_PREFIX = "refs/agentforge"
#: Per session, the state the user has reviewed up to (live mode).
_REVIEW_PREFIX = "refs/agentforge-review"
_SYMLINK_MODE = "120000"
_ZERO_OID = "0" * 40
_GIT_TIMEOUT = 120

#: Tools that never change files; no checkpoint is taken after them.
READ_ONLY_TOOLS = frozenset(
    {"read_file", "list_directory", "search_codebase", "git_diff", "search_tools", "shell_poll"}
)


class CheckpointError(RuntimeError):
    """A checkpoint could not be taken or restored."""


@dataclass(frozen=True)
class Checkpoint:
    """One saved state of the workspace."""

    id: str
    session_id: str
    #: 1-based turn the checkpoint belongs to.
    turn: int
    #: ``turn`` (before a prompt), ``edit`` (after a tool call), ``end`` (after a turn)
    #: or ``rewind`` (before a rewind or an undo).
    kind: str
    tree: str
    created_at: float
    tool_call_id: str = ""
    label: str = ""
    skipped: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        """Return the camelCase form Studio uses."""
        return {
            "id": self.id,
            "sessionId": self.session_id,
            "turn": self.turn,
            "kind": self.kind,
            "createdAt": self.created_at,
            "toolCallId": self.tool_call_id,
            "label": self.label,
            "skipped": list(self.skipped),
        }


@dataclass(frozen=True)
class RestoreResult:
    """What a rewind changed in the folder."""

    restored: list[str]
    deleted: list[str]
    #: The checkpoint taken just before, so the rewind can itself be undone.
    undo: Checkpoint | None
    #: Files that changed since, for :meth:`CheckpointStore.revert`; nothing was touched.
    conflicts: list[str] = field(default_factory=list)


def pair_turns(checkpoints: list[Checkpoint]) -> list[tuple[Checkpoint, Checkpoint]]:
    """Each turn that changed files, newest first, from one session's checkpoints, newest first."""
    pairs: list[tuple[Checkpoint, Checkpoint]] = []
    end: Checkpoint | None = None
    for cp in checkpoints:
        if cp.kind == "turn":
            if end is not None and end.tree != cp.tree:
                pairs.append((cp, end))
            end = None
        elif cp.kind == "rewind":
            # Taken between turns, so what follows it is not this turn's work.
            end = None
        elif end is None:
            end = cp
    return pairs


def default_checkpoint_root() -> Path:
    """Return the store root, honouring ``AGENT_FORGE_CHECKPOINT_DIR``."""
    override = os.environ.get(CHECKPOINT_DIR_ENV, "").strip()
    return Path(override).expanduser() if override else _DEFAULT_ROOT


def git_available() -> bool:
    """Whether a ``git`` executable is on ``PATH``."""
    return shutil.which("git") is not None


def _safe_ref_part(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in value)[:80] or "_"


_STORE_LOCKS: dict[Path, threading.Lock] = {}
_STORE_LOCKS_GUARD = threading.Lock()


def _store_lock(git_dir: Path) -> threading.Lock:
    """The one lock for a store folder: two windows on one project share its git index."""
    with _STORE_LOCKS_GUARD:
        return _STORE_LOCKS.setdefault(git_dir, threading.Lock())


class CheckpointStore:
    """Snapshots of one workspace folder in a private git store.

    Calls are blocking; run them in a worker thread from async code.
    """

    def __init__(self, workspace: str | Path, root: str | Path | None = None) -> None:
        self.workspace = Path(workspace).resolve()
        digest = hashlib.sha256(str(self.workspace).encode()).hexdigest()[:16]
        base = Path(root) if root is not None else default_checkpoint_root()
        self.git_dir = base / digest
        self._lock = _store_lock(self.git_dir)
        self._ready = False
        self._pruned = False

    # -- git plumbing -------------------------------------------------------

    def _env(self) -> dict[str, str]:
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("GIT_") and key not in {"HOME", "XDG_CONFIG_HOME"}
        }
        env.update(
            {
                "GIT_DIR": str(self.git_dir),
                "GIT_WORK_TREE": str(self.workspace),
                "GIT_INDEX_FILE": str(self.git_dir / "agentforge-index"),
                # The user's own git settings (autocrlf, hooks, filters) must not apply.
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "HOME": str(self.git_dir),
                "GIT_AUTHOR_NAME": "Agent Forge",
                "GIT_AUTHOR_EMAIL": "checkpoints@agent-forge.invalid",
                "GIT_COMMITTER_NAME": "Agent Forge",
                "GIT_COMMITTER_EMAIL": "checkpoints@agent-forge.invalid",
                "GIT_TERMINAL_PROMPT": "0",
            }
        )
        return env

    def _git(
        self,
        *args: str,
        stdin: bytes | None = None,
        index: Path | None = None,
        work_tree: Path | None = None,
    ) -> bytes:
        env = self._env()
        if index is not None:
            env["GIT_INDEX_FILE"] = str(index)
        if work_tree is not None:
            env["GIT_WORK_TREE"] = str(work_tree)
        try:
            proc = subprocess.run(  # noqa: S603 - fixed git argv, no shell
                git_argv(*args),
                cwd=work_tree or self.workspace,
                env=env,
                input=stdin,
                capture_output=True,
                timeout=_GIT_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CheckpointError(f"git {args[0]} failed: {exc}") from exc
        if proc.returncode != 0:
            detail = proc.stderr.decode(errors="replace").strip()
            raise CheckpointError(f"git {args[0]} failed: {detail}")
        return proc.stdout

    def _ensure(self) -> None:
        if self._ready:
            return
        if not self.workspace.is_dir():
            raise CheckpointError(f"Workspace folder not found: {self.workspace}")
        if not (self.git_dir / "HEAD").is_file():
            # Imported here: agent_forge.agent loads the terminal chat, which imports this package.
            from agent_forge.agent.persistence import make_private

            if self.git_dir.parent == default_checkpoint_root():
                make_private(self.git_dir.parent)
            self.git_dir.mkdir(parents=True, exist_ok=True)
            self._git("init", "--quiet")
        for key, value in (
            ("core.autocrlf", "false"),
            ("core.safecrlf", "false"),
            ("core.symlinks", "true"),
            ("core.quotepath", "off"),
            ("gc.auto", "0"),
        ):
            self._git("config", key, value)
        info = self.git_dir / "info"
        info.mkdir(exist_ok=True)
        # Byte-for-byte: no end-of-line conversion or filters from the folder's .gitattributes.
        (info / "attributes").write_text(
            "* -text -eol -filter -ident -working-tree-encoding\n", encoding="utf-8"
        )
        self._ready = True

    # -- public API ---------------------------------------------------------

    def snapshot(
        self,
        session_id: str,
        *,
        turn: int,
        kind: str,
        tool_call_id: str = "",
        label: str = "",
        only_if_changed: bool = False,
    ) -> Checkpoint | None:
        """Capture the folder now.

        Args:
            session_id: Session the checkpoint belongs to.
            turn: 1-based turn number.
            kind: ``turn``, ``edit``, ``end`` or ``rewind``.
            tool_call_id: The tool call that produced an ``edit`` checkpoint.
            label: Short text shown to the user, such as the prompt.
            only_if_changed: Return ``None`` when the folder matches the
                session's latest checkpoint.

        Returns:
            The new checkpoint, or ``None`` when nothing changed.
        """
        with self._lock:
            self._ensure()
            self._prune_once()
            skipped = self._stage()
            tree = self._git("write-tree").decode().strip()
            latest = self._latest(session_id)
            if only_if_changed and latest is not None and latest.tree == tree:
                return None
            created = time.time()
            meta = {
                "sessionId": session_id,
                "turn": turn,
                "kind": kind,
                "toolCallId": tool_call_id,
                "label": label[:200],
                "skipped": skipped,
                "createdAt": created,
            }
            message = "agentforge-checkpoint\n\n" + json.dumps(meta, sort_keys=True)
            commit = self._git("commit-tree", tree, stdin=message.encode()).decode().strip()
            seq = f"{int(created * 1000):015d}"
            ref = f"{_REF_PREFIX}/{_safe_ref_part(session_id)}/{seq}-{commit[:12]}"
            self._git("update-ref", ref, commit)
            return Checkpoint(
                id=commit,
                session_id=session_id,
                turn=turn,
                kind=kind,
                tree=tree,
                created_at=created,
                tool_call_id=tool_call_id,
                label=label[:200],
                skipped=skipped,
            )

    def list_checkpoints(self, session_id: str) -> list[Checkpoint]:
        """Checkpoints of *session_id*, newest first."""
        with self._lock:
            if not (self.git_dir / "HEAD").is_file():
                return []
            self._ensure()
            return self._list(session_id)

    def get(self, checkpoint_id: str) -> Checkpoint | None:
        """The checkpoint with this id, or ``None``."""
        with self._lock:
            if not (self.git_dir / "HEAD").is_file():
                return None
            self._ensure()
            return self._read_commit(checkpoint_id)

    def changed_paths(self, checkpoint_id: str) -> list[str]:
        """Paths that differ between the checkpoint and the folder now."""
        with self._lock:
            self._ensure()
            self._stage()
            now = self._git("write-tree").decode().strip()
            target = self._tree_of(checkpoint_id)
            return [path for _status, path in self._diff(target, now)]

    def patch_since(self, checkpoint_id: str) -> str:
        """What changed from the checkpoint to the folder now, as a git patch."""
        with self._lock:
            self._ensure()
            self._stage()
            now = self._git("write-tree").decode().strip()
            patch = self._git(
                "diff-tree",
                "-r",
                "-p",
                "--binary",
                "--no-renames",
                "--no-ext-diff",
                "--no-textconv",
                self._tree_of(checkpoint_id),
                now,
            )
            return patch.decode("utf-8", errors="replace")

    def restore(self, checkpoint_id: str, *, turn: int = 0, session_id: str = "") -> RestoreResult:
        """Put every captured path back as it was at *checkpoint_id*.

        Paths created since are deleted. Ignored and skipped files are left
        alone. A ``rewind`` checkpoint is taken first so this can be undone;
        it belongs to *session_id* when given, else to the checkpoint's session.
        """
        target_cp = self.get(checkpoint_id)
        if target_cp is None:
            raise CheckpointError(f"Unknown checkpoint: {checkpoint_id}")
        undo = self.snapshot(
            session_id or target_cp.session_id,
            turn=turn or target_cp.turn,
            kind="rewind",
            label=f"Before rewinding to {checkpoint_id[:12]}",
        )
        assert undo is not None  # noqa: S101 - only_if_changed is False
        with self._lock:
            restored, deleted = self._put_back(target_cp, self._diff(target_cp.tree, undo.tree))
            return RestoreResult(restored=restored, deleted=deleted, undo=undo)

    def turns_with_changes(self, session_id: str) -> list[tuple[Checkpoint, Checkpoint]]:
        """Each turn that changed files, newest first: its start and end checkpoints."""
        return pair_turns(self.list_checkpoints(session_id))

    def revert(self, start: Checkpoint, end: Checkpoint, *, force: bool = False) -> RestoreResult:
        """Put back only the files that changed between *start* and *end*.

        Refuses, listing ``conflicts``, when one of them no longer is as it was
        at *end*. *force* reverts it anyway.
        """
        with self._lock:
            self._ensure()
            self._stage()
            now = self._git("write-tree").decode().strip()
            changed = self._diff(start.tree, end.tree)
            moved = {path for _status, path in self._diff(end.tree, now)}
            conflicts = sorted(path for _status, path in changed if path in moved)
        if conflicts and not force:
            return RestoreResult(restored=[], deleted=[], undo=None, conflicts=conflicts)
        undo = self.snapshot(
            start.session_id, turn=start.turn, kind="rewind", label=f"Before undoing {start.turn}"
        )
        with self._lock:
            restored, deleted = self._put_back(start, changed)
        return RestoreResult(restored=restored, deleted=deleted, undo=undo)

    def _put_back(
        self, target: Checkpoint, changes: list[tuple[str, str]]
    ) -> tuple[list[str], list[str]]:
        """Restore changed paths from *target*; delete those created after it."""
        restored: list[str] = []
        deleted: list[str] = []
        for status, path in changes:
            if status == "A":
                full = self.workspace / path
                with contextlib.suppress(FileNotFoundError):
                    full.unlink()
                self._remove_empty_parents(full.parent)
                deleted.append(path)
            else:
                restored.append(path)
        if restored:
            self._git(
                "checkout",
                "--force",
                target.id,
                "--pathspec-from-file=-",
                "--pathspec-file-nul",
                stdin=b"\0".join(p.encode(errors="surrogateescape") for p in restored),
            )
        return restored, deleted

    # -- per-hunk review (#340) ---------------------------------------------

    def changes(self, session_id: str, *, against: Path | None = None) -> dict[str, Any]:
        """Files and hunks the user has not reviewed yet.

        Live mode: hunks are the difference between the session's review base
        and this folder now. The review base starts at the session's first
        turn checkpoint and moves forward as hunks are accepted.

        Staged mode (*against* is the user's real folder, and this store's
        folder is the scratch copy): hunks are the difference between the
        real folder and the copy.
        """
        with self._lock:
            if against is None and not (self.git_dir / "HEAD").is_file():
                return {"baseId": None, "files": [], "turns": []}
            self._ensure()
            checkpoints = self._list(session_id)
            base = (
                self._folder_tree(against)
                if against is not None
                else self._review_base(session_id, checkpoints)
            )
            turns = [
                {"turn": cp.turn, "prompt": cp.label}
                for cp in reversed(checkpoints)
                if cp.kind == "turn"
            ]
            if base is None:
                return {"baseId": None, "files": [], "turns": turns}
            self._stage()
            now = self._git("write-tree").decode().strip()
            owner = self._turn_of_paths(checkpoints)
            files = []
            for status, path in self._diff(self._tree_of(base), now):
                old, old_mode = self._blob(base, path)
                new, new_mode = self._blob(now, path)
                if _SYMLINK_MODE in (old_mode, new_mode):
                    hunks = [whole_file_hunk(path, old, new)] if old != new else []
                else:
                    hunks = file_hunks(path, old, new)
                if not hunks:
                    continue
                files.append(
                    {
                        "path": path,
                        "status": {"A": "added", "D": "deleted"}.get(status, "modified"),
                        "binary": len(hunks) == 1 and not hunks[0].lines and old != new,
                        "turn": owner.get(path, 0),
                        "hunks": [hunk.to_json() for hunk in hunks],
                    }
                )
            return {"baseId": None if against else base, "files": files, "turns": turns}

    def review(
        self,
        session_id: str,
        hunk_ids: list[str],
        *,
        accept: bool,
        against: Path | None = None,
    ) -> dict[str, Any]:
        """Accept or reject hunks.

        Live mode: accepting moves the review base; rejecting reverses the
        hunk in this folder. Staged mode (*against* set): accepting writes the
        hunk into the real folder; rejecting reverses it in the scratch copy.

        Returns the ids that were applied and the ``stale`` ids that no
        longer match a hunk (the file changed since the client listed it).
        """
        wanted = set(hunk_ids)
        with self._lock:
            self._ensure()
            checkpoints = self._list(session_id)
            base = (
                self._folder_tree(against)
                if against is not None
                else self._review_base(session_id, checkpoints)
            )
            if base is None:
                return {"applied": [], "stale": sorted(wanted)}
            self._stage()
            now = self._git("write-tree").decode().strip()
            applied: set[str] = set()
            index_lines: list[bytes] = []
            for _status, path in self._diff(self._tree_of(base), now):
                old, old_mode = self._blob(base, path)
                new, new_mode = self._blob(now, path)
                if _SYMLINK_MODE in (old_mode, new_mode):
                    hunks = [whole_file_hunk(path, old, new)]
                    whole = True
                else:
                    hunks = file_hunks(path, old, new)
                    whole = old is None or new is None or is_binary(old) or is_binary(new)
                ids = {h.id for h in hunks}
                chosen = ids & wanted
                if not chosen:
                    continue
                applied |= chosen
                if accept:
                    if whole:
                        merged, mode = new, new_mode
                    else:
                        merged, _ = merge(path, old, new, chosen)
                        mode = new_mode
                    if against is not None:
                        _write_path(against, path, merged, mode)
                    else:
                        index_lines.append(self._index_entry(path, merged, mode))
                elif whole or ids == chosen:
                    self._restore_path(base, path, old)
                else:
                    merged, _ = merge(path, old, new, ids - chosen)
                    target = self.workspace / path
                    target.write_bytes(merged or b"")
            if accept and index_lines:
                self._advance_review_base(session_id, base, index_lines)
            return {"applied": sorted(applied), "stale": sorted(wanted - applied)}

    def _review_base(self, session_id: str, checkpoints: list[Checkpoint]) -> str | None:
        ref = f"{_REVIEW_PREFIX}/{_safe_ref_part(session_id)}"
        out = self._git("for-each-ref", "--format=%(objectname)", ref).decode().strip()
        if out:
            return out
        first_turn = [cp for cp in checkpoints if cp.kind == "turn"]
        return first_turn[-1].id if first_turn else None

    def _blob(self, tree: str, path: str) -> tuple[bytes | None, str]:
        """Content and mode of *path* in *tree*, or ``(None, "")`` when absent."""
        listed = self._git("ls-tree", "-z", tree, "--", path)
        entry = listed.split(b"\0", 1)[0].decode(errors="surrogateescape")
        if not entry:
            return None, ""
        mode, _type, oid = entry.split("\t", 1)[0].split(" ")
        return self._git("cat-file", "blob", oid), mode

    def _index_entry(self, path: str, content: bytes | None, mode: str) -> bytes:
        if content is None:
            return f"0 {_ZERO_OID}\t{path}".encode(errors="surrogateescape")
        oid = self._git("hash-object", "-w", "--stdin", stdin=content).decode().strip()
        return f"{mode or '100644'} {oid}\t{path}".encode(errors="surrogateescape")

    def _advance_review_base(self, session_id: str, base: str, entries: list[bytes]) -> None:
        index = self.git_dir / "agentforge-review-index"
        index.unlink(missing_ok=True)
        try:
            self._git("read-tree", base, index=index)
            info = b"\0".join(entries) + b"\0"
            self._git("update-index", "-z", "--index-info", stdin=info, index=index)
            tree = self._git("write-tree", index=index).decode().strip()
        finally:
            index.unlink(missing_ok=True)
        meta = {"sessionId": session_id, "kind": "review", "createdAt": time.time()}
        message = "agentforge-review\n\n" + json.dumps(meta, sort_keys=True)
        commit = self._git("commit-tree", tree, "-p", base, stdin=message.encode()).decode().strip()
        self._git("update-ref", f"{_REVIEW_PREFIX}/{_safe_ref_part(session_id)}", commit)

    def _folder_tree(self, folder: Path) -> str:
        """Capture *folder* (not this store's folder) as a tree in this store."""
        index = self.git_dir / "agentforge-folder-index"
        self._stage(work_tree=folder, index=index)
        return self._git("write-tree", index=index).decode().strip()

    def _restore_path(self, base: str, path: str, old: bytes | None) -> None:
        """Put *path* back as it is in *base*, or delete it when absent there."""
        target = self.workspace / path
        if old is None:
            with contextlib.suppress(FileNotFoundError):
                target.unlink()
            self._remove_empty_parents(target.parent)
            return
        self._git(
            "checkout",
            "--force",
            base,
            "--pathspec-from-file=-",
            "--pathspec-file-nul",
            stdin=path.encode(errors="surrogateescape"),
        )

    def _turn_of_paths(self, checkpoints: list[Checkpoint]) -> dict[str, int]:
        """The latest turn whose tool calls changed each path."""
        owner: dict[str, int] = {}
        ordered = list(reversed(checkpoints))
        for prev, cp in itertools.pairwise(ordered):
            if cp.kind != "edit":
                continue
            for _status, path in self._diff(prev.tree, cp.tree):
                owner[path] = cp.turn
        return owner

    # -- line attribution (#341) --------------------------------------------

    def attribution(
        self, session_id: str, path: str, *, current: bytes | None, since: float = 0.0
    ) -> list[dict[str, Any]]:
        """Line ranges of *path* the agent wrote, and the tool call that wrote each.

        Walks the session's checkpoints taken after *since*, oldest first.
        Lines an ``edit`` checkpoint introduced are the agent's; lines changed
        at any other point (the user's edits between turns, or in *current*,
        the file as it is now) are not. Ranges are 1-based and inclusive.
        """
        with self._lock:
            if not (self.git_dir / "HEAD").is_file():
                return []
            self._ensure()
            steps = [cp for cp in reversed(self._list(session_id)) if cp.created_at > since]
            if not steps:
                return []
            content, _mode = self._blob(steps[0].tree, path)
            owners: list[tuple[int, str] | None] = [None] * len(_lines(content))
            for cp in steps[1:]:
                new, _mode = self._blob(cp.tree, path)
                owner = (cp.turn, cp.tool_call_id) if cp.kind == "edit" else None
                owners = _carry(content, new, owners, owner)
                content = new
            owners = _carry(content, current, owners, None)
        return _ranges(owners)

    # -- internals ----------------------------------------------------------

    def _stage(self, *, work_tree: Path | None = None, index: Path | None = None) -> list[str]:
        """Bring the private index in line with the folder; return skipped large files."""
        folder = work_tree or self.workspace
        listed = self._git(
            "ls-files",
            "-z",
            "--others",
            "--modified",
            "--exclude-standard",
            index=index,
            work_tree=work_tree,
        )
        skipped: list[str] = []
        for raw in listed.split(b"\0"):
            if not raw:
                continue
            path = raw.decode(errors="surrogateescape")
            full = folder / path
            try:
                if (
                    full.is_file()
                    and not full.is_symlink()
                    and full.stat().st_size > MAX_FILE_BYTES
                ):
                    skipped.append(path)
            except OSError:
                continue
        args = ["add", "-A", "--ignore-errors", "--", "."]
        args.extend(f":(exclude,literal){path}" for path in skipped)
        # --ignore-errors still exits non-zero when a file vanished mid-add;
        # the index then holds everything that could be read.
        with contextlib.suppress(CheckpointError):
            self._git(*args, index=index, work_tree=work_tree)
        return skipped

    def _diff(self, old_tree: str, new_tree: str) -> list[tuple[str, str]]:
        out = self._git(
            "diff-tree", "-r", "-z", "--no-renames", "--name-status", old_tree, new_tree
        )
        parts = [p.decode(errors="surrogateescape") for p in out.split(b"\0") if p]
        return [(parts[i][0], parts[i + 1]) for i in range(0, len(parts) - 1, 2)]

    def _tree_of(self, checkpoint_id: str) -> str:
        return self._git("rev-parse", f"{checkpoint_id}^{{tree}}").decode().strip()

    def _remove_empty_parents(self, folder: Path) -> None:
        while folder != self.workspace and self.workspace in folder.parents:
            try:
                folder.rmdir()
            except OSError:
                return
            folder = folder.parent

    def _read_commit(self, commit: str) -> Checkpoint | None:
        try:
            raw = self._git("cat-file", "commit", commit).decode(errors="replace")
        except CheckpointError:
            return None
        return self._parse(commit, raw)

    @staticmethod
    def _parse(commit: str, raw: str) -> Checkpoint | None:
        header, _, body = raw.partition("\n\n")
        tree = ""
        for line in header.splitlines():
            if line.startswith("tree "):
                tree = line[5:].strip()
        _, _, payload = body.partition("\n\n")
        try:
            meta = json.loads(payload)
        except ValueError:
            return None
        return Checkpoint(
            id=commit,
            session_id=str(meta.get("sessionId", "")),
            turn=int(meta.get("turn", 0)),
            kind=str(meta.get("kind", "")),
            tree=tree,
            created_at=float(meta.get("createdAt", 0.0)),
            tool_call_id=str(meta.get("toolCallId", "")),
            label=str(meta.get("label", "")),
            skipped=[str(p) for p in meta.get("skipped", [])],
        )

    def _list(self, session_id: str) -> list[Checkpoint]:
        prefix = f"{_REF_PREFIX}/{_safe_ref_part(session_id)}/"
        refs = self._git("for-each-ref", "--sort=-refname", "--format=%(objectname)", prefix)
        result = []
        for commit in refs.decode().split():
            cp = self._read_commit(commit)
            if cp is not None and cp.session_id == session_id:
                result.append(cp)
        return result

    def _latest(self, session_id: str) -> Checkpoint | None:
        prefix = f"{_REF_PREFIX}/{_safe_ref_part(session_id)}/"
        out = self._git(
            "for-each-ref", "--sort=-refname", "--count=1", "--format=%(objectname)", prefix
        ).decode()
        commit = out.strip()
        return self._read_commit(commit) if commit else None

    def _prune_once(self) -> None:
        if self._pruned:
            return
        self._pruned = True
        cutoff_ms = int((time.time() - MAX_AGE_SECONDS) * 1000)
        refs = self._git("for-each-ref", "--format=%(refname)", _REF_PREFIX).decode().split()
        stale = [
            ref for ref in refs if int(ref.rsplit("/", 1)[-1].split("-", 1)[0] or 0) < cutoff_ms
        ]
        if stale:
            # They may be the only proof that a session's change was merged (#908).
            from agent_forge.merged_changes import remember_merged_changes

            remember_merged_changes(self.workspace)
        for ref in stale:
            self._git("update-ref", "-d", ref)
        if stale:
            with contextlib.suppress(CheckpointError):
                self._git("gc", "--prune=now", "--quiet")


def _lines(content: bytes | None) -> list[bytes]:
    if content is None or is_binary(content):
        return []
    return content.splitlines(keepends=True)


def _carry(
    old: bytes | None,
    new: bytes | None,
    owners: list[tuple[int, str] | None],
    owner: tuple[int, str] | None,
) -> list[tuple[int, str] | None]:
    """Owners of *new*'s lines: kept where unchanged, *owner* where written."""
    if old == new:
        return owners
    old_lines, new_lines = _lines(old), _lines(new)
    matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
    out: list[tuple[int, str] | None] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            out.extend(owners[i1:i2])
        else:
            out.extend([owner] * (j2 - j1))
    return out


def _ranges(owners: list[tuple[int, str] | None]) -> list[dict[str, Any]]:
    ranges: list[dict[str, Any]] = []
    for line, owner in enumerate(owners, start=1):
        if owner is None:
            continue
        last = ranges[-1] if ranges else None
        if last and last["end"] == line - 1 and (last["turn"], last["toolCallId"]) == owner:
            last["end"] = line
        else:
            ranges.append({"start": line, "end": line, "turn": owner[0], "toolCallId": owner[1]})
    return ranges


def _write_path(folder: Path, path: str, content: bytes | None, mode: str) -> None:
    """Make *path* under *folder* hold *content* (``None`` deletes it)."""
    target = folder / path
    if folder.resolve() not in target.resolve().parents and not target.is_symlink():
        raise CheckpointError(f"Path escapes the folder: {path}")
    if content is None:
        with contextlib.suppress(FileNotFoundError):
            target.unlink()
        parent = target.parent
        while parent != folder and folder in parent.parents:
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() or mode == _SYMLINK_MODE:
        with contextlib.suppress(FileNotFoundError):
            target.unlink()
    if mode == _SYMLINK_MODE:
        os.symlink(os.fsdecode(content), target)
        return
    existed = target.is_file()
    target.write_bytes(content)
    current = target.stat().st_mode & 0o777 if existed else 0o644
    target.chmod(current | 0o111 if mode == "100755" else current & ~0o111)


def checkpoint_summary(checkpoint: Checkpoint) -> dict[str, Any]:
    """Short journal payload for a checkpoint."""
    data = asdict(checkpoint)
    data.pop("skipped", None)
    return data
