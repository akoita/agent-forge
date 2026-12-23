"""Checkpoints, rewind and per-hunk review for ACP sessions (ADR-034, #339, #340).

The server calls :class:`SessionCheckpoints` before each prompt and after each
tool call. Studio lists checkpoints when it needs them and rewinds through two
extension methods, so editors that do not know them see no extra traffic.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.acp.checkpoints import (
    READ_ONLY_TOOLS,
    Checkpoint,
    CheckpointError,
    CheckpointStore,
    git_available,
)
from agent_forge.acp.protocol import (
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    make_error,
    make_response,
)
from agent_forge.acp.staging import STAGED_DIR_KEY, StagingError, create_copy, remove_copy
from agent_forge.host_git import safe_git_argv
from agent_forge.observability import get_logger

if TYPE_CHECKING:
    from agent_forge.acp.server_state import ACPSession

logger = get_logger("acp.checkpoints")

LIST_METHOD = "_agentforge/checkpoints/list"
REWIND_METHOD = "_agentforge/rewind"
DIFF_METHOD = "_agentforge/checkpoints/diff"
ACCEPT_METHOD = "_agentforge/hunks/accept"
REJECT_METHOD = "_agentforge/hunks/reject"
STAGED_METHOD = "_agentforge/staged"
ATTRIBUTION_METHOD = "_agentforge/attribution"
CLEAR_ATTRIBUTION_METHOD = "_agentforge/attribution/clear"

#: Files kept in the store's git directory for the line marks.
ATTRIBUTION_FILE = "attribution.json"
TURN_RESULTS_FILE = "turn-results.json"

REWIND_SCOPES = ("code", "conversation", "both")

SendJson = Callable[[dict[str, Any]], Awaitable[None]]


def _real_folder(session: ACPSession) -> Path | None:
    """The user's folder when the session is staged, else ``None`` (live review)."""
    return Path(session.cwd) if session.staged else None


def _user_head(folder: str) -> str:
    """The user's own git HEAD in *folder*, or ``""`` outside a repository."""
    try:
        proc = subprocess.run(  # noqa: S603 - fixed git argv, no shell
            safe_git_argv(folder, "-C", folder, "rev-parse", "--verify", "-q", "HEAD"),
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return proc.stdout.decode(errors="replace").strip() if proc.returncode == 0 else ""


class _AttributionMarks:
    """When each session's line marks were last cleared, kept beside the store."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def read(self) -> dict[str, Any]:
        return _read_json(self.path)

    def since(self, session_id: str, head: str) -> float:
        """Start time of the marks; a new commit since the last look clears them."""
        data = self.read()
        entry = data.get(session_id)
        if not isinstance(entry, dict):
            self.write(session_id, 0.0, head)
            return 0.0
        if head and entry.get("head") and entry.get("head") != head:
            now = time.time()
            self.write(session_id, now, head)
            return now
        if head and not entry.get("head"):
            self.write(session_id, float(entry.get("since", 0.0)), head)
        return float(entry.get("since", 0.0))

    def write(self, session_id: str, since: float, head: str) -> None:
        data = self.read()
        data[session_id] = {"since": since, "head": head}
        _write_json(self.path, data)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def _record_turn_result(path: Path, session_id: str, turn: int, result: dict[str, Any]) -> None:
    """Keep a turn's verification beside the store, so marks can show it after a reload."""
    data = _read_json(path)
    turns = data.get(session_id)
    turns = turns if isinstance(turns, dict) else {}
    turns[str(turn)] = result
    data[session_id] = turns
    _write_json(path, data)


class SessionCheckpoints:
    """Takes checkpoints for sessions and answers the checkpoint methods."""

    def __init__(self, send_json: SendJson, *, enabled: bool | None = None) -> None:
        self._send = send_json
        self._enabled = git_available() if enabled is None else enabled
        self._stores: dict[str, CheckpointStore] = {}

    def store_for(self, cwd: str) -> CheckpointStore | None:
        """The store for a session folder, or ``None`` when git is missing."""
        if not self._enabled or not cwd:
            return None
        store = self._stores.get(cwd)
        if store is None:
            store = CheckpointStore(cwd)
            self._stores[cwd] = store
        return store

    def copy_history(self, source: str, target: str) -> None:
        """Start *target*'s undo history as a copy of *source*'s."""
        origin, copy = self.store_for(source), self.store_for(target)
        if origin is not None and copy is not None and origin.git_dir.is_dir():
            shutil.copytree(origin.git_dir, copy.git_dir, dirs_exist_ok=True)

    def forget(self, cwd: str) -> None:
        """Drop the open store of a folder that is gone."""
        self._stores.pop(cwd, None)

    async def _take(
        self,
        session: ACPSession,
        *,
        turn: int,
        kind: str,
        tool_call_id: str = "",
        label: str = "",
        only_if_changed: bool = False,
    ) -> Checkpoint | None:
        store = self.store_for(session.work_dir)
        if store is None:
            return None
        try:
            checkpoint = await asyncio.to_thread(
                store.snapshot,
                session.session_id,
                turn=turn,
                kind=kind,
                tool_call_id=tool_call_id,
                label=label,
                only_if_changed=only_if_changed,
            )
        except CheckpointError as exc:
            logger.warning("checkpoint_failed", session_id=session.session_id, error=str(exc))
            return None
        return checkpoint

    async def before_turn(self, session: ACPSession, turn: int, prompt: str) -> None:
        """Checkpoint the folder before turn *turn* starts."""
        await self._take(session, turn=turn, kind="turn", label=prompt)

    async def after_turn(
        self, session: ACPSession, turn: int, run_id: str, receipt: dict[str, Any] | None
    ) -> None:
        """Remember the turn's verification result for the line marks."""
        store = self.store_for(session.work_dir)
        if store is None or receipt is None:
            return
        check = receipt.get("verification")
        result = {
            "runId": run_id,
            "verification": (
                {
                    "command": check.get("command", ""),
                    "passed": bool(check.get("passed")),
                    "reason": check.get("reason", ""),
                }
                if isinstance(check, dict)
                else None
            ),
        }
        try:
            await asyncio.to_thread(
                _record_turn_result,
                store.git_dir / TURN_RESULTS_FILE,
                session.session_id,
                turn,
                result,
            )
        except OSError as exc:
            logger.warning("turn_result_failed", session_id=session.session_id, error=str(exc))

    async def after_tool(
        self, session: ACPSession, turn: int, tool_name: str, call_id: str
    ) -> None:
        """Checkpoint after a tool call, when it may have changed files."""
        if tool_name in READ_ONLY_TOOLS:
            return
        await self._take(
            session,
            turn=turn,
            kind="edit",
            tool_call_id=call_id,
            label=tool_name,
            only_if_changed=True,
        )

    async def handle_list(self, req_id: int | str | None, session: ACPSession | None) -> None:
        """Answer ``_agentforge/checkpoints/list``."""
        if session is None:
            await self._send(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown sessionId"))
            return
        store = self.store_for(session.work_dir)
        items = await asyncio.to_thread(store.list_checkpoints, session.session_id) if store else []
        await self._send(
            make_response(
                req_id,
                {"enabled": store is not None, "checkpoints": [cp.to_json() for cp in items]},
            )
        )

    async def handle_diff(self, req_id: int | str | None, session: ACPSession | None) -> None:
        """Answer ``_agentforge/checkpoints/diff``: the hunks not reviewed yet."""
        if session is None:
            await self._send(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown sessionId"))
            return
        store = self.store_for(session.work_dir)
        if store is None:
            await self._send(
                make_response(
                    req_id,
                    {"enabled": False, "staged": False, "baseId": None, "files": [], "turns": []},
                )
            )
            return
        try:
            changes = await asyncio.to_thread(
                store.changes, session.session_id, against=_real_folder(session)
            )
        except CheckpointError as exc:
            await self._send(make_error(req_id, JSONRPC_INVALID_REQUEST, str(exc)))
            return
        await self._send(
            make_response(
                req_id,
                {
                    "enabled": True,
                    "staged": session.staged,
                    "workDir": session.work_dir,
                    "worktree": ({"branch": session.worktree.branch} if session.worktree else None),
                    **changes,
                },
            )
        )

    async def handle_review(
        self,
        req_id: int | str | None,
        params: dict[str, Any],
        session: ACPSession | None,
        *,
        accept: bool,
    ) -> None:
        """Answer ``_agentforge/hunks/accept`` and ``_agentforge/hunks/reject``."""
        if session is None:
            await self._send(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown sessionId"))
            return
        raw = params.get("hunks")
        hunk_ids = (
            [str(h) for h in raw if isinstance(h, str) and h] if isinstance(raw, list) else []
        )
        store = self.store_for(session.work_dir)
        if not hunk_ids or store is None:
            await self._send(make_error(req_id, JSONRPC_INVALID_PARAMS, "Need a list of hunk ids"))
            return
        if (
            not accept
            and session.active_run_task is not None
            and not session.active_run_task.done()
        ):
            await self._send(
                make_error(
                    req_id, JSONRPC_INVALID_REQUEST, "Stop the turn before rejecting changes"
                )
            )
            return
        try:
            result = await asyncio.to_thread(
                store.review,
                session.session_id,
                hunk_ids,
                accept=accept,
                against=_real_folder(session),
            )
        except (CheckpointError, OSError) as exc:
            await self._send(make_error(req_id, JSONRPC_INVALID_REQUEST, str(exc)))
            return
        await self._send(make_response(req_id, result))

    async def handle_staged(
        self,
        req_id: int | str | None,
        params: dict[str, Any],
        session: ACPSession | None,
        persist: Callable[[ACPSession], None],
    ) -> None:
        """Answer ``_agentforge/staged``: turn staged mode on or off for a session.

        Turning it off is refused while staged changes are unreviewed, unless
        ``discard`` is true; the scratch copy is then deleted.
        """
        if session is None or session.dev_session is None:
            await self._send(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown sessionId"))
            return
        if session.active_run_task is not None and not session.active_run_task.done():
            await self._send(
                make_error(req_id, JSONRPC_INVALID_REQUEST, "Stop the turn before switching modes")
            )
            return
        enable = bool(params.get("enabled"))
        if enable and session.worktree is not None:
            await self._send(
                make_error(
                    req_id,
                    JSONRPC_INVALID_REQUEST,
                    "This session already works in its own worktree; merge it to bring changes in.",
                )
            )
            return
        metadata = session.dev_session.metadata
        if enable and not session.staged:
            try:
                copy = await asyncio.to_thread(create_copy, session.cwd, session.session_id)
            except StagingError as exc:
                await self._send(make_error(req_id, JSONRPC_INVALID_REQUEST, str(exc)))
                return
            metadata[STAGED_DIR_KEY] = str(copy)
            persist(session)
        elif not enable and session.staged:
            store = self.store_for(session.work_dir)
            if store is not None and not params.get("discard"):
                pending = await asyncio.to_thread(
                    store.changes, session.session_id, against=_real_folder(session)
                )
                count = sum(len(f["hunks"]) for f in pending["files"])
                if count:
                    await self._send(
                        make_error(
                            req_id,
                            JSONRPC_INVALID_REQUEST,
                            f"{count} staged change{'s' if count != 1 else ''} not reviewed yet."
                            " Accept or reject them, or discard them.",
                        )
                    )
                    return
            copy_path = session.work_dir
            metadata.pop(STAGED_DIR_KEY, None)
            persist(session)
            self._stores.pop(copy_path, None)
            await asyncio.to_thread(remove_copy, copy_path)
        await self._send(
            make_response(req_id, {"staged": session.staged, "workDir": session.work_dir})
        )

    async def handle_attribution(
        self, req_id: int | str | None, params: dict[str, Any], session: ACPSession | None
    ) -> None:
        """Answer ``_agentforge/attribution``: the lines of a file the agent wrote."""
        if session is None:
            await self._send(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown sessionId"))
            return
        rel = str(params.get("path", "")).strip().lstrip("/")
        root = Path(session.cwd).resolve()
        target = (root / rel).resolve()
        if not rel or root not in target.parents:
            await self._send(
                make_error(req_id, JSONRPC_INVALID_PARAMS, "Need a path in the folder")
            )
            return
        # A worktree session's lines are not in this folder until it is merged.
        store = None if session.worktree is not None else self.store_for(session.work_dir)
        if store is None:
            await self._send(make_response(req_id, {"enabled": False, "ranges": [], "turns": []}))
            return

        def _compute() -> dict[str, Any]:
            marks = _AttributionMarks(store.git_dir / ATTRIBUTION_FILE)
            since = marks.since(session.session_id, _user_head(session.cwd))
            try:
                current: bytes | None = target.read_bytes()
            except OSError:
                current = None
            ranges = store.attribution(
                session.session_id,
                target.relative_to(root).as_posix(),
                current=current,
                since=since,
            )
            turns = {
                cp.turn: cp.label
                for cp in store.list_checkpoints(session.session_id)
                if cp.kind == "turn"
            }
            results = _read_json(store.git_dir / TURN_RESULTS_FILE).get(session.session_id)
            results = results if isinstance(results, dict) else {}
            used = sorted({r["turn"] for r in ranges})
            return {
                "enabled": True,
                "ranges": ranges,
                "turns": [
                    {
                        "turn": t,
                        "prompt": turns.get(t, ""),
                        "verification": (results.get(str(t)) or {}).get("verification"),
                    }
                    for t in used
                ],
            }

        try:
            result = await asyncio.to_thread(_compute)
        except CheckpointError as exc:
            await self._send(make_error(req_id, JSONRPC_INVALID_REQUEST, str(exc)))
            return
        await self._send(make_response(req_id, result))

    async def handle_clear_attribution(
        self, req_id: int | str | None, session: ACPSession | None
    ) -> None:
        """Answer ``_agentforge/attribution/clear``: forget the marks so far."""
        if session is None:
            await self._send(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown sessionId"))
            return
        store = self.store_for(session.work_dir)
        if store is not None:
            marks = _AttributionMarks(store.git_dir / ATTRIBUTION_FILE)
            head = await asyncio.to_thread(_user_head, session.cwd)
            await asyncio.to_thread(marks.write, session.session_id, time.time(), head)
        await self._send(make_response(req_id, {"cleared": store is not None}))

    async def handle_rewind(
        self,
        req_id: int | str | None,
        params: dict[str, Any],
        session: ACPSession | None,
        persist: Callable[[ACPSession], None],
    ) -> None:
        """Answer ``_agentforge/rewind``: restore code, cut the conversation, or both."""
        if session is None:
            await self._send(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown sessionId"))
            return
        if session.active_run_task is not None and not session.active_run_task.done():
            await self._send(
                make_error(req_id, JSONRPC_INVALID_REQUEST, "Stop the turn before rewinding")
            )
            return
        scope = str(params.get("scope", "both"))
        checkpoint_id = str(params.get("checkpointId", "")).strip()
        store = self.store_for(session.work_dir)
        if scope not in REWIND_SCOPES or not checkpoint_id or store is None:
            await self._send(
                make_error(req_id, JSONRPC_INVALID_PARAMS, "Need a checkpointId and a scope")
            )
            return
        checkpoint = await asyncio.to_thread(store.get, checkpoint_id)
        if checkpoint is None or checkpoint.session_id != session.session_id:
            await self._send(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown checkpoint"))
            return

        result: dict[str, Any] = {"scope": scope, "checkpointId": checkpoint_id}
        if scope in ("code", "both"):
            try:
                restore = await asyncio.to_thread(store.restore, checkpoint_id)
            except CheckpointError as exc:
                await self._send(make_error(req_id, JSONRPC_INVALID_REQUEST, str(exc)))
                return
            result.update(
                restored=restore.restored,
                deleted=restore.deleted,
                undoCheckpointId=restore.undo.id if restore.undo else None,
            )
        if scope in ("conversation", "both"):
            dev = session.dev_session
            assert dev is not None  # noqa: S101
            # A turn checkpoint is taken before its turn: keep the turns before it.
            cut = dev.rewind_to(checkpoint.turn - 1)
            persist(session)
            result.update(
                turnsKept=len(dev.turns),
                prompt=cut[0].prompt if cut else "",
            )
        await self._send(make_response(req_id, result))
