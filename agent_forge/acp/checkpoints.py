"""Workspace checkpoints for interactive sessions (ADR-034, #339).

The bridge snapshots the open folder into a private git object store outside
it, before each turn and after each tool call that changed files. A rewind
restores captured paths byte for byte. The user's own repository, index and
branches are never touched, and folders that are not git repositories work
the same way.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

#: Environment variable that moves the checkpoint store.
CHECKPOINT_DIR_ENV = "AGENT_FORGE_CHECKPOINT_DIR"
_DEFAULT_ROOT = Path.home() / ".agent-forge" / "checkpoints"

#: Files larger than this are not captured, and are listed on the checkpoint.
MAX_FILE_BYTES = 10 * 1024 * 1024
#: Checkpoints older than this are pruned.
MAX_AGE_SECONDS = 14 * 24 * 3600

_REF_PREFIX = "refs/agentforge"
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
    #: ``turn`` (before a prompt), ``edit`` (after a tool call) or ``rewind`` (before a rewind).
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


def default_checkpoint_root() -> Path:
    """Return the store root, honouring ``AGENT_FORGE_CHECKPOINT_DIR``."""
    override = os.environ.get(CHECKPOINT_DIR_ENV, "").strip()
    return Path(override).expanduser() if override else _DEFAULT_ROOT


def git_available() -> bool:
    """Whether a ``git`` executable is on ``PATH``."""
    return shutil.which("git") is not None


def _safe_ref_part(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in value)[:80] or "_"


class CheckpointStore:
    """Snapshots of one workspace folder in a private git store.

    Calls are blocking; run them in a worker thread from async code.
    """

    def __init__(self, workspace: str | Path, root: str | Path | None = None) -> None:
        self.workspace = Path(workspace).resolve()
        digest = hashlib.sha256(str(self.workspace).encode()).hexdigest()[:16]
        base = Path(root) if root is not None else default_checkpoint_root()
        self.git_dir = base / digest
        self._lock = threading.Lock()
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

    def _git(self, *args: str, stdin: bytes | None = None) -> bytes:
        try:
            proc = subprocess.run(  # noqa: S603 - fixed git argv, no shell
                ["git", *args],  # noqa: S607 - git is resolved from PATH on purpose
                cwd=self.workspace,
                env=self._env(),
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
            kind: ``turn``, ``edit`` or ``rewind``.
            tool_call_id: The tool call that produced an ``edit`` checkpoint.
            label: Short text shown in Studio, such as the prompt.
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

    def restore(self, checkpoint_id: str, *, turn: int = 0) -> RestoreResult:
        """Put every captured path back as it was at *checkpoint_id*.

        Paths created since are deleted. Ignored and skipped files are left
        alone. A ``rewind`` checkpoint is taken first so this can be undone.
        """
        target_cp = self.get(checkpoint_id)
        if target_cp is None:
            raise CheckpointError(f"Unknown checkpoint: {checkpoint_id}")
        undo = self.snapshot(
            target_cp.session_id,
            turn=turn or target_cp.turn,
            kind="rewind",
            label=f"Before rewinding to {checkpoint_id[:12]}",
        )
        assert undo is not None  # noqa: S101 - only_if_changed is False
        with self._lock:
            restored: list[str] = []
            deleted: list[str] = []
            for status, path in self._diff(target_cp.tree, undo.tree):
                if status == "A":
                    # Created after the checkpoint.
                    target = self.workspace / path
                    with contextlib.suppress(FileNotFoundError):
                        target.unlink()
                    self._remove_empty_parents(target.parent)
                    deleted.append(path)
                else:
                    restored.append(path)
            if restored:
                self._git(
                    "checkout",
                    "--force",
                    target_cp.id,
                    "--pathspec-from-file=-",
                    "--pathspec-file-nul",
                    stdin=b"\0".join(p.encode() for p in restored),
                )
            return RestoreResult(restored=restored, deleted=deleted, undo=undo)

    # -- internals ----------------------------------------------------------

    def _stage(self) -> list[str]:
        """Bring the private index in line with the folder; return skipped large files."""
        listed = self._git("ls-files", "-z", "--others", "--modified", "--exclude-standard")
        skipped: list[str] = []
        for raw in listed.split(b"\0"):
            if not raw:
                continue
            path = raw.decode(errors="surrogateescape")
            full = self.workspace / path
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
            self._git(*args)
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
        for ref in stale:
            self._git("update-ref", "-d", ref)
        if stale:
            with contextlib.suppress(CheckpointError):
                self._git("gc", "--prune=now", "--quiet")


def checkpoint_summary(checkpoint: Checkpoint) -> dict[str, Any]:
    """Short journal payload for a checkpoint."""
    data = asdict(checkpoint)
    data.pop("skipped", None)
    return data
