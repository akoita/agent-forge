"""Super-Agent threads: isolated worker runs that a supervisor chat starts and manages.

A *thread* is one Super-Agent ticket. It runs in its own git worktree, is
checked by the configured verify command, and waits for the user to integrate
it. The supervisor session drives threads through tools, and Studio shows the
same threads through REST. Both go through :class:`ThreadService`.

Each thread gets its own background dispatch, limited to the thread's project
input, so a new thread starts at once instead of waiting for running ones.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import subprocess
import time
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.acp.error_catalog import describe_error, strip_cli_advice
from agent_forge.acp.preferences import remembered_model
from agent_forge.acp.protocol import model_providers
from agent_forge.acp.shadow_repo import (
    FolderCopyError,
    is_private_copy,
    refresh_copy,
    user_folder,
)
from agent_forge.acp.super_dispatch import DispatchFn, DispatchRequest, run_admitted_tickets
from agent_forge.acp.thread_apply import ApplyError, apply_change, prepare_resolution
from agent_forge.acp.thread_pr import (
    PullRequestError,
    folder_info,
    open_pull_request,
    pull_current_branch,
    pull_request_state,
)
from agent_forge.agent.run_limits import strip_note
from agent_forge.config import load_config
from agent_forge.orchestration.super_agent import (
    AttentionBudget,
    InvalidTicketTransitionError,
    RiskLevel,
    TicketBudget,
    TicketDraft,
    TicketKind,
    TicketLedger,
    TicketState,
)
from agent_forge.orchestration.super_agent_dispatcher import (
    FOLLOW_UPS_KEY,
    SuperAgentDispatcher,
    TicketExecutionContext,
    WorkerExecutionResult,
    worker_session_id,
)
from agent_forge.orchestration.super_agent_store import (
    build_super_router,
    close_settled_inbox_items,
    keep_ticket_change,
    load_super_ledger,
    resolve_ledger_dir,
    ticket_diff_revisions,
    validate_ticket_id,
)
from agent_forge.orchestration.worktree import WorktreeManager
from agent_forge.token_budget import DEFAULT_THREAD_STEPS, DEFAULT_THREAD_TOKENS
from agent_forge.tools.report_problem import REPORT_PROBLEM_TOOL

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from agent_forge.agent.session import SessionStore
    from agent_forge.config import ForgeConfig
    from agent_forge.orchestration.events import Event
    from agent_forge.orchestration.super_agent import Ticket

    #: Opens a pull request for a branch and returns its URL. Tests pass a fake.
    PullRequestOpener = Callable[..., Awaitable[str]]

_logger = logging.getLogger(__name__)

ThreadStatus = Literal[
    "queued",
    "running",
    "checking",
    "needs_you",
    "ready",
    "conflict",
    "merged",
    "failed",
    "cancelled",
]

_STATUS_BY_STATE: dict[TicketState, ThreadStatus] = {
    TicketState.INTAKE: "queued",
    TicketState.TRIAGED: "queued",
    TicketState.ADMITTED: "queued",
    TicketState.BLOCKED_ON_HUMAN: "needs_you",
    TicketState.DISPATCHED: "running",
    TicketState.VERIFYING: "checking",
    TicketState.READY_FOR_REVIEW: "ready",
    TicketState.CONFLICT: "conflict",
    TicketState.INTEGRATED: "merged",
    TicketState.FAILED: "failed",
    TicketState.CANCELLED: "cancelled",
}

_QUEUED_STATES = frozenset({TicketState.INTAKE, TicketState.TRIAGED, TicketState.ADMITTED})
_NOT_STARTED_DETAIL = "Not running. Choose Let it run to start it."
_NO_CHANGE_DETAIL = "Nothing to change: the work was already done."
_RESOLVE_NOTE = (
    "The user's files changed the same lines as your work, so your change could not be "
    "applied. Your worktree now has the user's current version merged into {files}, with "
    "conflict markers where the lines clash: the 'your files' side is the user's version and "
    "the 'thread' side is yours. A file you added or removed that the user also changed holds "
    "the user's version; your version is in the previous commit. Resolve every clash so both "
    "changes are kept, remove all conflict markers, make sure the code still works, and commit."
)


def _files_phrase(files: list[str]) -> str:
    """``a, b, c`` with at most four names, then ``and N more``."""
    shown = ", ".join(files[:4])
    more = len(files) - 4
    return f"{shown} and {more} more" if more > 0 else shown


_APPLIED_DETAIL = (
    "Applied to your files, not committed. Review the changes and commit them when ready."
)
_PR_MERGED_DETAIL = "Merged on GitHub. Pull to bring it into your branch."
_PULLED_DETAIL = "Merged on GitHub and pulled into your branch."
_FOLDER_TTL_SECONDS = 15.0
_NOT_GIT_DETAIL = (
    "This folder is not a git repository, so there is no branch to merge into or open a "
    "pull request on. Use Apply to my files, or make the folder a git repository."
)
_RESUME_NOTE = (
    "An earlier run of this task stopped at agent-forge's per-run limit ({reason}). "
    "Its work so far is already in this checkout. Check what is done with git diff "
    "HEAD~1 and the files themselves, finish the remaining work, and run the tests."
)
_RETRIED_DETAIL = "Retried as a new thread."
_WORK_LOST_DETAIL = "Its earlier work is no longer in the repository. Choose Let it run to redo it."

_ACTIVE_STATUSES = frozenset({"queued", "running", "checking"})
_MAX_ACTIVITY = 200
_MAX_ARG_CHARS = 90
_THREAD_SOURCE_TAG = "super_thread"
_STALE_DETAIL = "Stopped when Studio closed. Send it a message to run it again."


class ThreadError(Exception):
    """A thread action the current state does not allow, with a user-facing reason."""

    def __init__(self, message: str, *, status_code: int = 409) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass
class _ActivityItem:
    at: float
    kind: Literal["step", "state", "error", "blocked"]
    text: str

    def to_json(self) -> dict[str, Any]:
        return {"at": self.at, "kind": self.kind, "text": self.text}


@dataclass
class _ThreadRuntime:
    """In-memory live state of one thread while Studio runs."""

    activity: deque[_ActivityItem] = field(default_factory=lambda: deque(maxlen=_MAX_ACTIVITY))
    task: asyncio.Task[None] | None = None
    started_at: float | None = None
    finished_at: float | None = None
    current_step: str = ""
    steps: int = 0
    pending_notes: list[str] = field(default_factory=list)
    error: str = ""
    provider: str | None = None
    model: str | None = None
    #: Why the last merge did not happen, or a note about the merge, shown on the thread.
    integration: dict[str, Any] | None = None
    #: The finished run is merging into the current branch right now.
    merging: bool = False
    usage_by_run: dict[str, tuple[int, float]] = field(default_factory=dict)

    @property
    def tokens(self) -> int:
        return sum(tokens for tokens, _cost in self.usage_by_run.values())

    @property
    def cost_usd(self) -> float:
        return sum(cost for _tokens, cost in self.usage_by_run.values())

    def add(self, kind: Literal["step", "state", "error", "blocked"], text: str) -> None:
        last = self.activity[-1] if self.activity else None
        if kind != "step" and last is not None and last.kind == kind and last.text == text:
            # The same note again, such as a repeated blocked merge: refresh it, do not stack it.
            last.at = time.time()
            return
        if (
            kind == "state"
            and last is not None
            and last.kind == "error"
            and text.endswith(last.text)
        ):
            # The run's outcome repeats the error just shown: say it once, as the outcome.
            self.activity[-1] = _ActivityItem(at=time.time(), kind="error", text=text)
            return
        self.activity.append(_ActivityItem(at=time.time(), kind=kind, text=text))


def _short(value: Any, limit: int = _MAX_ARG_CHARS) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def describe_tool_call(name: str, arguments: dict[str, Any]) -> str:
    """Render one worker tool call as a short, readable step."""
    for key in ("command", "path", "pattern", "query", "url", "name"):
        if arguments.get(key):
            return f"{name} {_short(arguments[key])}"
    return name


OnReady = Literal["ask", "merge", "pull_request"]
_ON_READY_VALUES: tuple[str, ...] = ("ask", "merge", "pull_request")
_SETTINGS_FILE = "studio-thread-settings.json"


@dataclass(frozen=True)
class ThreadSettings:
    """Per-workspace defaults for threads, set from Studio and kept across restarts."""

    verify_command: str | None = None
    provider: str | None = None
    model: str | None = None
    #: What to do with a thread's committed branch; None follows the config.
    on_ready: str | None = None


class ThreadService:
    """Start, follow, steer, cancel, and integrate Super-Agent threads.

    Args:
        dispatch_fn: Runs one dispatch. Tests pass a fake; Studio uses real workers.
        config_loader: Loads :class:`ForgeConfig` for defaults such as the verify command.
        session_store: Where worker conversations are stored, read for thread details.
    """

    def __init__(
        self,
        *,
        dispatch_fn: DispatchFn | None = None,
        config_loader: Callable[[], ForgeConfig] | None = None,
        session_store: SessionStore | None = None,
        pr_opener: PullRequestOpener | None = None,
        pr_state_reader: Callable[[str], Awaitable[dict[str, str]]] | None = None,
    ) -> None:
        self._dispatch_fn: DispatchFn = dispatch_fn or run_admitted_tickets
        self._config_loader = config_loader or load_config
        self._session_store = session_store
        self._open_pr: PullRequestOpener = pr_opener or open_pull_request
        self._pr_state = pr_state_reader or pull_request_state
        #: Folder facts (git, remote, branch) with the time they were read.
        self._folder_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        #: The folder last read; summaries check pulled pull requests against it.
        self._last_root: Path | None = None
        self._runtime: dict[str, _ThreadRuntime] = {}
        self._settings: dict[str, ThreadSettings] = {}
        self._changed = asyncio.Event()
        self._lock = asyncio.Lock()
        # One merge at a time: two threads finishing together must not race in the folder.
        self._integrate_lock = asyncio.Lock()
        self._slots: asyncio.Semaphore | None = None
        # Threads already checked for finished work an earlier Studio run lost track of.
        self._recovery_checked: set[str] = set()
        #: Failed threads that were retried as a new thread; they no longer wait for you.
        self._retried: set[str] = set()

    # -- configuration -------------------------------------------------

    def _config(self) -> ForgeConfig | None:
        try:
            return self._config_loader()
        except Exception:  # noqa: BLE001 — a bad config must not break the threads view
            return None

    def _worker_slots(self) -> asyncio.Semaphore:
        if self._slots is None:
            cfg = self._config()
            limit = cfg.super_agent.max_concurrent_workers if cfg is not None else 2
            self._slots = asyncio.Semaphore(max(1, int(limit)))
        return self._slots

    def _settings_file(self, root: Path) -> Path | None:
        cfg = self._config()
        try:
            return resolve_ledger_dir(root, config=cfg) / _SETTINGS_FILE
        except Exception:  # noqa: BLE001 — no place to keep them; they last until restart
            return None

    def _current(self, root: Path) -> ThreadSettings:
        """The settings of *root*: in memory, else saved from an earlier Studio run."""
        key = str(root)
        if key not in self._settings:
            loaded = ThreadSettings()
            path = self._settings_file(root)
            with contextlib.suppress(OSError, ValueError, TypeError):
                data = json.loads(path.read_text(encoding="utf-8")) if path else {}
                on_ready = data.get("on_ready")
                loaded = ThreadSettings(
                    verify_command=data.get("verify_command"),
                    on_ready=on_ready if on_ready in _ON_READY_VALUES else None,
                )
            self._settings[key] = loaded
        return self._settings[key]

    def _save(self, root: Path, settings: ThreadSettings) -> None:
        self._settings[str(root)] = settings
        path = self._settings_file(root)
        if path is None:
            return
        data = {"verify_command": settings.verify_command, "on_ready": settings.on_ready}
        with contextlib.suppress(OSError):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data), encoding="utf-8")

    def on_ready(self, root: Path) -> OnReady:
        """What happens to a thread's committed branch in *root*: ask, merge, or open a PR."""
        chosen = self._current(root).on_ready
        if chosen in _ON_READY_VALUES:
            return chosen  # type: ignore[return-value]
        cfg = self._config()
        return cfg.super_agent.on_thread_ready if cfg is not None else "ask"

    def settings(self, root: Path) -> dict[str, Any]:
        """Return the thread defaults for *root*, with the configured verify command."""
        current = self._current(root)
        cfg = self._config()
        configured = cfg.super_agent.verify_command.strip() if cfg is not None else ""
        return {
            "verify_command": current.verify_command,
            "configured_verify_command": configured,
            "effective_verify_command": (
                current.verify_command if current.verify_command is not None else configured
            ),
            "provider": current.provider or "",
            "model": current.model or "",
            "on_ready": self.on_ready(root),
            "configured_on_ready": cfg.super_agent.on_thread_ready if cfg is not None else "ask",
        }

    def update_settings(
        self,
        root: Path,
        *,
        verify_command: str | None,
        provider: str | None = None,
        model: str | None = None,
        on_ready: str | None = None,
    ) -> dict[str, Any]:
        """Set the thread defaults for *root*. ``verify_command=None`` uses the config.

        ``on_ready=None`` keeps the current choice. The settings are saved with
        the folder's threads, so they outlast a Studio restart.

        Raises:
            ThreadError: *on_ready* is not ask, merge, or pull_request.
        """
        if on_ready is not None and on_ready not in _ON_READY_VALUES:
            raise ThreadError("When a thread is done: choose ask, merge, or pull_request.")
        cleaned = verify_command.strip() if isinstance(verify_command, str) else None
        current = self._current(root)
        self._save(
            root,
            ThreadSettings(
                verify_command=cleaned,
                provider=(provider or "").strip() or None,
                model=(model or "").strip() or None,
                on_ready=current.on_ready if on_ready is None else on_ready,
            ),
        )
        return self.settings(root)

    def set_on_ready(self, root: Path, on_ready: str) -> dict[str, Any]:
        """Change only what happens to finished threads in *root*, keeping other settings."""
        current = self._current(root)
        return self.update_settings(
            root,
            verify_command=current.verify_command,
            provider=current.provider,
            model=current.model,
            on_ready=on_ready,
        )

    # -- reading ---------------------------------------------------------

    def _rt(self, ticket_id: str) -> _ThreadRuntime:
        return self._runtime.setdefault(ticket_id, _ThreadRuntime())

    def _summary(self, ticket: Ticket) -> dict[str, Any]:
        rt = self._runtime.get(ticket.ticket_id)
        live = bool(rt is not None and (rt.merging or (rt.task is not None and not rt.task.done())))
        status = _STATUS_BY_STATE.get(ticket.state, "queued")
        reason = str(ticket.metadata.get("verification_reason") or "")
        detail = ticket.blocked_reason or ticket.verification_summary
        no_change = (
            ticket.state == TicketState.INTEGRATED
            and ticket.metadata.get("integration_status") == "no_changes"
        )
        if status in ("running", "checking") and not live:
            status = "failed"
            detail = _STALE_DETAIL
        landed = str(ticket.metadata.get("integration_status") or "")
        pulled = landed == "pr_merged" and self._in_checkout(
            str(ticket.metadata.get("merged_revision") or "")
        )
        stopped_on_limit = status == "failed" and bool(ticket.metadata.get("stopped_on_limit"))
        if stopped_on_limit and ticket.ticket_id not in self._retried:
            kept = (
                f" Its work so far is committed on {ticket.branch}."
                if ticket.metadata.get("partial_commit") and ticket.branch
                else ""
            )
            detail = (
                f"Stopped at agent-forge's per-run limit ({ticket.blocked_reason}).{kept} "
                "Continue to pick up where it stopped."
            )
        if status == "failed" and ticket.ticket_id in self._retried:
            status = "cancelled"
            detail = _RETRIED_DETAIL
        elif status == "merged":
            detail = _landed_detail(ticket, landed, pulled=pulled)
        elif status == "queued" and not live:
            # Nothing will pick it up on its own, for example after a restart.
            status = "needs_you"
            if ticket.metadata.get("commit_sha"):
                detail = _WORK_LOST_DETAIL
            elif ticket.blocked_reason:
                detail = (
                    f"{_short(ticket.blocked_reason, 160)}. Choose Let it run to redo it on "
                    "your current branch."
                )
            else:
                detail = _NOT_STARTED_DETAIL
        detail = strip_cli_advice(detail) if detail else detail
        if detail:
            # Older threads stored wording from before "integrate" became "merge".
            detail = detail.replace("before you integrate it", "before you merge it")
        return {
            "id": ticket.ticket_id,
            "title": ticket.title,
            "status": status,
            "state": ticket.state.value,
            "kind": ticket.kind.value,
            "checked": status == "ready" and reason not in ("", "unverified"),
            "unchecked": status == "ready" and reason == "unverified",
            # The worker found nothing to change, so nothing was merged.
            "no_change": no_change,
            "detail": _short(detail, 240) if detail else "",
            "current_step": (
                rt.current_step if rt is not None and (status == "running" or rt.merging) else ""
            ),
            "steps": rt.steps if rt is not None else 0,
            "attempts": ticket.attempts,
            "branch": ticket.branch,
            "created_at": ticket.created_at,
            "updated_at": ticket.updated_at,
            "started_at": rt.started_at if rt is not None else None,
            "finished_at": rt.finished_at if rt is not None else None,
            "queued_notes": len(rt.pending_notes) if rt is not None else 0,
            "tokens": rt.tokens if rt is not None else 0,
            "cost_usd": round(rt.cost_usd, 6) if rt is not None else 0.0,
            "swarm_id": str(ticket.metadata.get("swarm_id") or ""),
            "pr_url": str(ticket.metadata.get("pr_url") or ""),
            "pr_state": str(
                ticket.metadata.get("pr_state") or ("open" if ticket.metadata.get("pr_url") else "")
            ),
            # How a merged thread landed: merged, applied (uncommitted edits), or pr_merged.
            "landed": landed if status == "merged" else "",
            # A pull request merged on GitHub that the user's branch does not have yet.
            "needs_pull": landed == "pr_merged" and not pulled,
            "live": live,
            # The change stays viewable after a merge, from refs kept for it.
            "has_diff": bool(ticket.branch)
            or (
                ticket.state == TicketState.INTEGRATED
                and ticket.metadata.get("integration_status") == "merged"
            ),
            # Why a failed thread failed, with the actions that fix it.
            "error": (
                describe_error(ticket.blocked_reason or (rt.error if rt else "")).to_meta()
                if status == "failed" and (ticket.blocked_reason or (rt and rt.error))
                else None
            ),
            "integration": (
                rt.integration
                if rt is not None and rt.integration and status in ("ready", "merged")
                else None
            ),
        }

    def _in_checkout(self, sha: str) -> bool:
        """Whether *sha* is in the current branch of the folder the ticket belongs to."""
        root = self._last_root
        if not sha or root is None:
            return False
        return _git_out(root, "merge-base", "--is-ancestor", sha, "HEAD").returncode == 0

    @staticmethod
    def _is_thread(ticket: Ticket) -> bool:
        return bool(ticket.metadata.get(_THREAD_SOURCE_TAG))

    def _load(self, root: Path) -> TicketLedger:
        self._last_root = root
        ledger, _dir = load_super_ledger(root)
        return ledger

    def _get(self, ledger: TicketLedger, ticket_id: str) -> Ticket:
        try:
            clean = validate_ticket_id(ticket_id)
        except ValueError as exc:
            raise ThreadError(str(exc), status_code=400) from exc
        try:
            return ledger.get_ticket(clean)
        except KeyError as exc:
            raise ThreadError(f"No thread with id {clean}.", status_code=404) from exc

    def list_threads(self, root: Path, *, include_tickets: bool = False) -> list[dict[str, Any]]:
        """Return every thread of *root*, newest first.

        ``include_tickets`` also lists tickets planned outside the supervisor.
        """
        ledger = self._load(root)
        tickets = [t for t in ledger.list_tickets() if include_tickets or self._is_thread(t)]
        tickets = [self._recover_finished_work(root, ledger, t) for t in tickets]
        self._retried.update(
            str(t.metadata["retry_of"]) for t in tickets if t.metadata.get("retry_of")
        )
        tickets.sort(key=lambda t: t.created_at, reverse=True)
        return [self._with_merge_check(root, self._summary(t)) for t in tickets]

    @staticmethod
    def _with_merge_check(root: Path, item: dict[str, Any]) -> dict[str, Any]:
        """Add why Merge would wait now, so Studio can say so before anyone clicks."""
        waiting = item["status"] in ("ready", "conflict") and not item["live"]
        mergeable = waiting and not is_private_copy(root)
        item["merge_blocked"] = _merge_blocker(root, item["branch"]) if mergeable else ""
        return item

    def _recover_finished_work(self, root: Path, ledger: TicketLedger, ticket: Ticket) -> Ticket:
        """Give back a thread whose finished work an earlier Studio version dropped.

        Before blocked merges kept their branch, a merge that failed on local
        edits deleted the thread's branch and sent the thread back to the
        queue, so it showed "Let it run" although its worker had finished. The
        worker's commit is still in the repository, under ``commit_sha``. This
        restores a branch at that commit and makes the thread ready again, or
        merged when the commit is already in the current branch.
        """
        if (
            ticket.ticket_id in self._recovery_checked
            or ticket.state != TicketState.ADMITTED
            or not self._is_thread(ticket)
            or ticket.metadata.get(FOLLOW_UPS_KEY)
        ):
            return ticket
        self._recovery_checked.add(ticket.ticket_id)
        rt = self._runtime.get(ticket.ticket_id)
        if rt is not None and rt.task is not None and not rt.task.done():
            return ticket
        sha = str(ticket.metadata.get("commit_sha") or "")
        if not sha or _git_out(root, "cat-file", "-e", f"{sha}^{{commit}}").returncode != 0:
            return ticket
        merged = _git_out(root, "merge-base", "--is-ancestor", sha, "HEAD").returncode == 0
        branch = ticket.branch or f"agent-forge/super/{ticket.ticket_id}-recovered"
        if not merged:
            exists = _git_out(root, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}")
            if exists.returncode != 0 and _git_out(root, "branch", branch, sha).returncode != 0:
                return ticket
        try:
            # The only path back to review runs through the states the work went through.
            ledger.transition_ticket(ticket.ticket_id, TicketState.DISPATCHED)
            ledger.transition_ticket(ticket.ticket_id, TicketState.VERIFYING)
            ready = ledger.transition_ticket(
                ticket.ticket_id,
                TicketState.READY_FOR_REVIEW,
                branch="" if merged else branch,
                blocked_reason="",
                metadata_update={"recovered": True},
            )
            if merged:
                # Keep its change viewable, as a merge in this version would.
                for name, rev in (("base", f"{sha}^"), ("tip", sha)):
                    _git_out(
                        root,
                        "update-ref",
                        f"refs/agent-forge/tickets/{ticket.ticket_id}/{name}",
                        rev,
                    )
                ready = ledger.transition_ticket(
                    ticket.ticket_id,
                    TicketState.INTEGRATED,
                    metadata_update={"merged_revision": sha, "integration_status": "merged"},
                )
        except (KeyError, InvalidTicketTransitionError) as exc:
            _logger.warning("Could not recover thread %s: %s", ticket.ticket_id, exc)
            return ledger.get_ticket(ticket.ticket_id)
        self._rt(ticket.ticket_id).add(
            "state",
            "Merged earlier; found in your branch."
            if merged
            else "Recovered the finished work from an earlier Studio run.",
        )
        return ready

    def counts(self, threads: list[dict[str, Any]]) -> dict[str, int]:
        """Count threads by status for the live indicators."""
        out: dict[str, int] = {}
        for item in threads:
            out[item["status"]] = out.get(item["status"], 0) + 1
        return out

    def snapshot(self, root: Path) -> dict[str, Any]:
        """Return the threads payload Studio polls."""
        threads = self.list_threads(root)
        return {
            "threads": threads,
            "counts": self.counts(threads),
            "settings": self.settings(root),
            "folder": self.folder(root),
        }

    def folder(self, root: Path, *, fresh: bool = False) -> dict[str, Any]:
        """Whether *root* is a git repo with a GitHub remote, read at most every 15 s."""
        key = str(root)
        cached = self._folder_cache.get(key)
        now = time.monotonic()
        if cached is not None and not fresh and now - cached[0] < _FOLDER_TTL_SECONDS:
            return cached[1]
        info = folder_info(user_folder(root))
        self._folder_cache[key] = (now, info)
        return info

    def detail(self, root: Path, ticket_id: str) -> dict[str, Any]:
        """Return one thread with its goal, steps, and worker conversation."""
        ledger = self._load(root)
        ticket = self._recover_finished_work(root, ledger, self._get(ledger, ticket_id))
        rt = self._runtime.get(ticket.ticket_id)
        return {
            **self._with_merge_check(root, self._summary(ticket)),
            "goal": ticket.goal,
            "follow_ups": list(ticket.metadata.get(FOLLOW_UPS_KEY) or []),
            "pending_notes": list(rt.pending_notes) if rt is not None else [],
            "verification_summary": ticket.verification_summary,
            "blocked_reason": ticket.blocked_reason,
            "activity": [item.to_json() for item in rt.activity] if rt is not None else [],
            "conversation": self._conversation(ticket),
            "problems": self._problems(ticket),
        }

    def _worker_messages(self, ticket: Ticket) -> list[Any]:
        """The latest worker conversation of *ticket*, or none yet."""
        if self._session_store is None or ticket.attempts < 1:
            return []
        try:
            session = self._session_store.load(worker_session_id(ticket.ticket_id, ticket.attempts))
        except Exception:  # noqa: BLE001 — no stored transcript yet
            return []
        return list(session.messages)

    def _problems(self, ticket: Ticket) -> list[dict[str, str]]:
        """Problems the worker reported with ``report_problem`` (#506)."""
        problems: list[dict[str, str]] = []
        for message in self._worker_messages(ticket):
            for call in message.tool_calls or []:
                if call.name != REPORT_PROBLEM_TOOL:
                    continue
                detail = " ".join(str(call.arguments.get("detail") or "").split())
                if detail:
                    kind = str(call.arguments.get("kind") or "other")
                    problems.append({"kind": kind, "detail": detail[:1000]})
        return problems

    def _conversation(self, ticket: Ticket) -> list[dict[str, Any]]:
        """Read the latest worker conversation of *ticket* from the session store."""
        rows: list[dict[str, Any]] = []
        for message in self._worker_messages(ticket):
            role = getattr(message.role, "value", str(message.role))
            if role == "system":
                continue
            if role == "tool":
                text = _short(strip_note(message.content), 400)
                rows.append({"role": "tool", "text": text})
                continue
            if message.content and message.content.strip():
                rows.append({"role": role, "text": message.content.strip()[:4000]})
            for call in message.tool_calls or []:
                rows.append(
                    {"role": "step", "text": describe_tool_call(call.name, dict(call.arguments))}
                )
        return rows

    # -- starting --------------------------------------------------------

    async def start_thread(
        self,
        root: Path,
        *,
        title: str,
        instructions: str,
        kind: str = "implement",
        scope: list[str] | None = None,
        provider: str | None = None,
        model: str | None = None,
        source: str = "supervisor",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create a thread for *instructions* and start its worker.

        ``metadata`` is stored on the thread's ticket, for example the swarm it
        belongs to.

        Raises:
            ThreadError: The title or instructions are empty, or the kind is unknown.
        """
        clean_title = " ".join(title.split())[:120]
        clean_goal = instructions.strip()
        if not clean_title or not clean_goal:
            raise ThreadError("A thread needs a title and instructions.", status_code=400)
        try:
            ticket_kind = TicketKind(kind)
        except ValueError as exc:
            choices = ", ".join(k.value for k in TicketKind)
            raise ThreadError(
                f"Unknown kind {kind!r}. Use one of: {choices}.", status_code=400
            ) from exc
        globs = [g.strip() for g in scope or [] if isinstance(g, str) and g.strip()]
        cfg = self._config()
        # A thread is a whole task, not one chat turn: it gets its own, larger budget.
        budget = (
            TicketBudget(
                max_tokens=cfg.super_agent.thread_max_tokens,
                max_iterations=cfg.super_agent.thread_max_iterations,
            )
            if cfg is not None
            else TicketBudget(max_tokens=DEFAULT_THREAD_TOKENS, max_iterations=DEFAULT_THREAD_STEPS)
        )

        async def _planner(_inp: Any, _ctx: Any, _limit: int) -> list[TicketDraft]:
            return [
                TicketDraft(
                    title=clean_title,
                    goal=clean_goal,
                    kind=ticket_kind,
                    scope_globs=globs,
                    risk_level=RiskLevel.LOW,
                    budget=budget,
                    metadata={
                        **(metadata or {}),
                        _THREAD_SOURCE_TAG: True,
                        "started_by": source,
                    },
                )
            ]

        if is_private_copy(root):
            # A folder that is not a git repository: the thread starts from it as it is now.
            try:
                await asyncio.to_thread(refresh_copy, root)
            except FolderCopyError as exc:
                raise ThreadError(str(exc)) from exc
        async with self._lock:
            ledger = await asyncio.to_thread(self._load, root)
            router = build_super_router(root, ledger, config=self._config(), planner_fn=_planner)
            route = await router.route_input(clean_goal, source="studio")
        if not route.tickets:
            raise ThreadError("The thread could not be created.", status_code=500)
        ticket = route.tickets[0]
        rt = self._rt(ticket.ticket_id)
        rt.add("state", "Thread created")
        if ticket.ticket_id in route.admitted_ids:
            self._launch(root, ticket.ticket_id, route.project_input.input_id, provider, model)
        else:
            rt.add("state", "Waiting for your approval before it runs")
        self._changed.set()
        fresh = self._load(root).get_ticket(ticket.ticket_id)
        return self._summary(fresh)

    def _launch(
        self,
        root: Path,
        ticket_id: str,
        input_id: str,
        provider: str | None,
        model: str | None,
    ) -> None:
        rt = self._rt(ticket_id)
        if rt.task is not None and not rt.task.done():
            return
        settings = self._current(root)
        run_provider, run_model = self._model_for_run(settings, provider, model, rt)
        rt.provider, rt.model = run_provider, run_model
        request = DispatchRequest(
            root=root,
            provider=run_provider,
            model=run_model,
            verify_command=settings.verify_command,
            parent_input_id=input_id,
            event_sink=lambda event: self._on_event(ticket_id, event),
        )
        rt.error = ""
        rt.finished_at = None
        rt.integration = None
        rt.task = asyncio.create_task(self._run(root, ticket_id, request))

    def _model_for_run(
        self,
        settings: ThreadSettings,
        provider: str | None,
        model: str | None,
        rt: _ThreadRuntime,
    ) -> tuple[str | None, str | None]:
        """Pick the model a run uses.

        In order: the model the Super-Agent chat passed for this run, the thread
        setting, the model last picked in Studio, then the one the thread used
        before. A rerun from Studio (Let it run, a message) passes none, so it
        follows the user's current pick rather than an old run's model.
        """
        if provider:
            return provider, model
        if settings.provider:
            return settings.provider, settings.model
        cfg = self._config()
        picked = remembered_model(cfg.providers) if cfg is not None else None
        if picked is not None:
            return picked
        return rt.provider, rt.model

    async def _run(self, root: Path, ticket_id: str, request: DispatchRequest) -> None:
        rt = self._rt(ticket_id)
        try:
            async with self._worker_slots():
                rt.started_at = time.time()
                rt.add("state", "Worker started")
                self._changed.set()
                await self._dispatch_fn(request)
        except asyncio.CancelledError:
            rt.add("state", "Stopped")
            raise
        except Exception as exc:  # noqa: BLE001 — shown on the thread, never raised
            _logger.warning("Super-Agent thread %s failed: %s", ticket_id, exc)
            rt.error = str(exc) or exc.__class__.__name__
            rt.add("error", rt.error)
            await asyncio.to_thread(self._fail_if_stuck, root, ticket_id, rt.error)
        finally:
            rt.finished_at = time.time()
            rt.current_step = ""
            self._changed.set()
        await self._after_run(root, ticket_id)

    def _fail_if_stuck(self, root: Path, ticket_id: str, error: str) -> None:
        ledger = self._load(root)
        with contextlib.suppress(KeyError, InvalidTicketTransitionError):
            ticket = ledger.get_ticket(ticket_id)
            if ticket.state in (TicketState.DISPATCHED, TicketState.VERIFYING):
                ledger.transition_ticket(ticket_id, TicketState.FAILED, blocked_reason=error)
            elif ticket.state == TicketState.ADMITTED:
                ledger.transition_ticket(
                    ticket_id, TicketState.CANCELLED, blocked_reason=f"Could not start: {error}"
                )

    async def _after_run(self, root: Path, ticket_id: str) -> None:
        """Report the outcome, apply queued instructions, then land a ready thread.

        A ready thread's work is committed on its own branch. What happens next
        follows the folder's policy: wait for the user (the default), merge the
        branch, or open a pull request for it.
        """
        rt = self._rt(ticket_id)
        rt.task = None  # this run is over; a follow-up may start the next one
        ledger = await asyncio.to_thread(self._load, root)
        try:
            ticket = ledger.get_ticket(ticket_id)
        except KeyError:
            self._changed.set()
            return
        rt.add("state", _outcome_text(ticket))
        if rt.pending_notes and ticket.state not in (TicketState.CANCELLED,):
            notes, rt.pending_notes = rt.pending_notes, []
            with contextlib.suppress(ThreadError):
                await self.message_thread(root, ticket_id, "\n".join(notes))
        elif (
            ticket.state == TicketState.READY_FOR_REVIEW
            and ticket.branch
            # Swarm members are alternatives; one is chosen, never all merged.
            and not ticket.metadata.get("swarm_id")
        ):
            rt.add("state", f"Committed on branch {ticket.branch}")
            policy: str = self.on_ready(root)
            if is_private_copy(root):
                # No branch or remote to land on: "merge" applies to the folder instead.
                policy = "apply" if policy == "merge" else "ask"
            if policy != "ask":
                rt.merging = True
                rt.current_step = {
                    "merge": "Merging into your branch",
                    "apply": "Applying to your files",
                }.get(policy, "Opening a pull request")
                self._changed.set()
                try:
                    if policy == "merge":
                        await self.integrate_thread(root, ticket_id)
                    elif policy == "apply":
                        await self.apply_thread(root, ticket_id)
                    else:
                        await self.open_thread_pr(root, ticket_id)
                except Exception as exc:  # noqa: BLE001 — shown on the thread, never raised
                    _logger.warning("Landing thread %s failed: %s", ticket_id, exc)
                    rt.add("error", _short(exc, 200))
                finally:
                    rt.merging = False
                    rt.current_step = ""
        self._changed.set()

    async def _on_event(self, ticket_id: str, event: Event) -> None:
        rt = self._rt(ticket_id)
        kind = event.type.value
        data = event.data or {}
        if kind == "tool.called":
            text = describe_tool_call(
                str(data.get("tool_name", "tool")), data.get("arguments") or {}
            )
            rt.current_step = text
            rt.steps += 1
            rt.add("step", text)
        elif kind == "tool.completed" and data.get("has_error"):
            rt.add("error", f"{data.get('tool_name', 'tool')} failed: {_short(data.get('error'))}")
        elif kind == "iteration.started":
            rt.current_step = "Thinking"
        elif kind == "worktree.created":
            rt.add("state", f"Working on branch {data.get('branch', '')}".strip())
        elif kind == "super.ticket.dispatched":
            attempt = data.get("attempt")
            rt.add("state", f"Attempt {attempt}" if attempt else "Running")
        elif kind == "super.ticket.updated" and data.get("state") == TicketState.VERIFYING.value:
            rt.current_step = "Running checks"
            rt.add("state", "Running checks")
        elif kind == "super.ticket.failed":
            rt.add(
                "error", _short(strip_cli_advice(str(data.get("error") or "Worker failed")), 240)
            )
        elif kind == "token.usage":
            meter = data.get("run") or {}
            with contextlib.suppress(TypeError, ValueError):
                rt.usage_by_run[event.run_id] = (
                    int(meter.get("total_tokens") or 0),
                    float(meter.get("cost_usd") or 0.0),
                )
        self._changed.set()

    @property
    def integration_lock(self) -> asyncio.Lock:
        """Held while a branch merges into the user's checkout, one merge at a time."""
        return self._integrate_lock

    def ledger(self, root: Path) -> TicketLedger:
        """Load the ticket ledger of *root*, as the thread views read it."""
        return self._load(root)

    def summary(self, ticket: Ticket) -> dict[str, Any]:
        """Return the thread summary of *ticket*."""
        return self._summary(ticket)

    def usage(self, ticket_id: str) -> tuple[int, float]:
        """Tokens and dollars a thread's workers used while this server ran."""
        rt = self._runtime.get(ticket_id)
        return (rt.tokens, rt.cost_usd) if rt is not None else (0, 0.0)

    def is_live(self, ticket_id: str) -> bool:
        """Whether a worker of this thread is running in this server now."""
        rt = self._runtime.get(ticket_id)
        return bool(rt is not None and rt.task is not None and not rt.task.done())

    def notify_changed(self) -> None:
        """Wake anyone waiting on thread changes, for example after a swarm update."""
        self._changed.set()

    # -- waiting ---------------------------------------------------------

    async def wait(
        self,
        root: Path,
        *,
        ticket_ids: list[str] | None = None,
        timeout_seconds: float = 600.0,
    ) -> list[dict[str, Any]]:
        """Wait until the given threads (or all active ones) stop running, or the timeout.

        Returns:
            The summaries of the awaited threads.
        """
        threads = await asyncio.to_thread(self.list_threads, root)
        wanted = set(ticket_ids or []) or {
            t["id"] for t in threads if t["status"] in _ACTIVE_STATUSES or t["live"]
        }
        if not wanted:
            return threads[:10]
        deadline = time.monotonic() + max(1.0, timeout_seconds)
        while True:
            chosen = [t for t in threads if t["id"] in wanted]
            if not any(t["status"] in _ACTIVE_STATUSES or t["live"] for t in chosen):
                return chosen
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return chosen
            self._changed.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._changed.wait(), timeout=min(remaining, 5.0))
            threads = await asyncio.to_thread(self.list_threads, root)

    # -- steering --------------------------------------------------------

    async def message_thread(
        self, root: Path, ticket_id: str, text: str, *, by_user: bool = True
    ) -> dict[str, Any]:
        """Give a thread a follow-up instruction.

        A thread that has not run yet takes the note at once. A finished one runs
        again with the note, from a fresh worktree. A running one queues it for
        when its attempt ends. A failed, cancelled, or merged thread continues in
        a new thread. A thread waiting for approval runs only when the user sends
        the message (``by_user``); the supervisor's note waits for that approval.

        Raises:
            ThreadError: The text is empty or the thread does not exist.
        """
        note = text.strip()
        if not note:
            raise ThreadError("The message is empty.", status_code=400)
        ledger = await asyncio.to_thread(self._load, root)
        ticket = self._get(ledger, ticket_id)
        rt = self._rt(ticket.ticket_id)
        notes = [*list(ticket.metadata.get(FOLLOW_UPS_KEY) or []), note]

        live = rt.task is not None and not rt.task.done()
        if not live and ticket.state in (TicketState.DISPATCHED, TicketState.VERIFYING):
            ticket = ledger.transition_ticket(
                ticket.ticket_id, TicketState.FAILED, blocked_reason=_STALE_DETAIL
            )
        if live:
            rt.pending_notes.append(note)
            rt.add("state", f"Message queued: {_short(note)}")
            self._changed.set()
            return {**self._summary(ticket), "outcome": "queued"}

        if ticket.state in (TicketState.FAILED, TicketState.CANCELLED, TicketState.INTEGRATED):
            return await self._continue_ended(root, ticket, note)

        update: dict[str, Any] = {FOLLOW_UPS_KEY: notes}
        if ticket.state in (TicketState.READY_FOR_REVIEW, TicketState.CONFLICT):
            # A plain re-run starts over, so an earlier resolution's start no longer holds.
            update.update({"resume_from": "", "apply_base": ""})
            ledger.transition_ticket(
                ticket.ticket_id,
                TicketState.BLOCKED_ON_HUMAN,
                blocked_reason="Re-running with a follow-up instruction.",
                metadata_update=update,
            )
            ticket = ledger.transition_ticket(
                ticket.ticket_id, TicketState.ADMITTED, blocked_reason="", verification_summary=""
            )
        elif ticket.state == TicketState.BLOCKED_ON_HUMAN and not by_user:
            rt.pending_notes.append(note)
            rt.add("state", f"Note saved until you approve: {_short(note)}")
            self._changed.set()
            return {**self._summary(ticket), "outcome": "held"}
        elif ticket.state == TicketState.BLOCKED_ON_HUMAN:
            notes = [*notes[:-1], *rt.pending_notes, note]
            rt.pending_notes.clear()
            update = {FOLLOW_UPS_KEY: notes}
            ledger.transition_ticket(
                ticket.ticket_id, TicketState.ADMITTED, blocked_reason="", metadata_update=update
            )
            self._close_ticket_inbox(ledger, ticket.ticket_id, note)
            ticket = ledger.get_ticket(ticket.ticket_id)
        else:
            ticket = self._annotate(ledger, ticket, update)
        rt.add("state", f"Follow-up: {_short(note)}")
        if ticket.state == TicketState.ADMITTED:
            self._launch(root, ticket.ticket_id, ticket.parent_input_id, None, None)
        self._changed.set()
        return {**self._summary(ledger.get_ticket(ticket.ticket_id)), "outcome": "rerun"}

    async def retry_thread(
        self, root: Path, ticket_id: str, *, model: str | None = None, fresh: bool = False
    ) -> dict[str, Any]:
        """Run a failed or cancelled thread again, as a new thread with the same instructions.

        A thread that a per-run limit stopped continues from its work so far,
        with a fresh budget, unless *fresh* asks to start over.

        Args:
            root: The workspace folder.
            ticket_id: The failed or cancelled thread.
            model: A model to run on, such as one picked from the recovery card.
                Without it, the run uses the model picked in Studio now.
            fresh: Start from the current branch, dropping the stopped run's work.

        Raises:
            ThreadError: The thread did not fail or get cancelled, or the model
                is not configured.
        """
        ledger = await asyncio.to_thread(self._load, root)
        ticket = self._get(ledger, ticket_id)
        if ticket.state not in (TicketState.FAILED, TicketState.CANCELLED):
            raise ThreadError("Only a failed or cancelled thread can be retried.")
        provider: str | None = None
        if model:
            cfg = self._config()
            providers = model_providers(cfg).get(model, []) if cfg is not None else []
            if not providers:
                raise ThreadError(f"The model {model} is not set up in this Studio.")
            provider = providers[0]
        partial = str(ticket.metadata.get("partial_commit") or "")
        resume = bool(ticket.metadata.get("stopped_on_limit")) and not fresh
        instructions = ticket.goal
        metadata: dict[str, Any] = {"retry_of": ticket.ticket_id}
        if resume and partial:
            metadata["resume_from"] = partial
            instructions = (
                f"{ticket.goal}\n\n{_RESUME_NOTE.format(reason=ticket.blocked_reason or 'a limit')}"
            )
        again = await self.start_thread(
            root,
            title=ticket.title,
            instructions=instructions,
            kind=ticket.kind.value,
            scope=list(ticket.scope_globs),
            provider=provider,
            model=model if provider else None,
            source="retry",
            metadata=metadata,
        )
        self._retried.add(ticket.ticket_id)
        self._rt(ticket.ticket_id).add(
            "state",
            "Continued as a new thread from its work so far"
            if resume and partial
            else "Retried as a new thread",
        )
        return {**again, "outcome": "new_thread", "continues": ticket.ticket_id}

    async def _continue_ended(self, root: Path, ticket: Ticket, note: str) -> dict[str, Any]:
        """Start a follow-up thread for an ended *ticket*, carrying its goal as context."""
        context = (
            f"Earlier thread '{ticket.title}' ({ticket.ticket_id}) had this goal:\n{ticket.goal}"
        )
        if ticket.blocked_reason:
            context += f"\nIt ended with: {ticket.blocked_reason}"
        if ticket.state == TicketState.INTEGRATED:
            context += "\nIts changes are already merged."
        follow = await self.start_thread(
            root,
            title=f"{ticket.title} (follow-up)",
            instructions=f"{note}\n\n{context}",
            kind=ticket.kind.value,
            scope=list(ticket.scope_globs),
            source="follow_up",
        )
        self._rt(ticket.ticket_id).add("state", f"Continued in thread {follow['id']}")
        return {**follow, "outcome": "new_thread", "continues": ticket.ticket_id}

    @staticmethod
    def _annotate(ledger: TicketLedger, ticket: Ticket, update: dict[str, Any]) -> Ticket:
        """Add follow-ups to a ticket that has not run yet, without a state change."""
        if ticket.state == TicketState.ADMITTED:
            ledger.transition_ticket(
                ticket.ticket_id, TicketState.BLOCKED_ON_HUMAN, metadata_update=update
            )
            return ledger.transition_ticket(ticket.ticket_id, TicketState.ADMITTED)
        return ticket

    @staticmethod
    def _close_ticket_inbox(ledger: TicketLedger, ticket_id: str, note: str) -> None:
        budget = AttentionBudget()
        for item in ledger.list_inbox(unresolved_only=True):
            if ticket_id in item.ticket_ids:
                with contextlib.suppress(KeyError):
                    budget.resolve_item(ledger, item.item_id, "approve", resolution_note=note)

    async def approve_thread(self, root: Path, ticket_id: str) -> dict[str, Any]:
        """Let a thread that waits for approval run."""
        ledger = await asyncio.to_thread(self._load, root)
        ticket = self._get(ledger, ticket_id)
        rt = self._rt(ticket.ticket_id)
        idle_queued = ticket.state in _QUEUED_STATES and (rt.task is None or rt.task.done())
        if ticket.state != TicketState.BLOCKED_ON_HUMAN and not idle_queued:
            raise ThreadError("This thread is not waiting for approval.")
        if ticket.state == TicketState.BLOCKED_ON_HUMAN:
            notes = [*list(ticket.metadata.get(FOLLOW_UPS_KEY) or []), *rt.pending_notes]
            rt.pending_notes.clear()
            ticket = ledger.transition_ticket(
                ticket.ticket_id,
                TicketState.ADMITTED,
                blocked_reason="",
                metadata_update={FOLLOW_UPS_KEY: notes},
            )
        self._close_ticket_inbox(ledger, ticket.ticket_id, "approved")
        rt.add("state", "Approved to run")
        self._launch(root, ticket.ticket_id, ticket.parent_input_id, None, None)
        self._changed.set()
        return self._summary(ledger.get_ticket(ticket.ticket_id))

    # -- stopping and integrating ---------------------------------------

    async def cancel_thread(self, root: Path, ticket_id: str) -> dict[str, Any]:
        """Stop a thread. A running worker is cancelled; its worktree is removed.

        Raises:
            ThreadError: The thread already finished for good.
        """
        ledger = await asyncio.to_thread(self._load, root)
        ticket = self._get(ledger, ticket_id)
        rt = self._rt(ticket.ticket_id)
        rt.pending_notes.clear()
        task = rt.task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
            ledger = await asyncio.to_thread(self._load, root)
            ticket = ledger.get_ticket(ticket.ticket_id)
        if ticket.state not in (
            TicketState.CANCELLED,
            TicketState.INTEGRATED,
            TicketState.FAILED,
        ):
            try:
                ledger.transition_ticket(
                    ticket.ticket_id, TicketState.CANCELLED, blocked_reason="Cancelled"
                )
            except InvalidTicketTransitionError as exc:
                raise ThreadError(str(exc)) from exc
        elif ticket.state != TicketState.CANCELLED and task is None:
            raise ThreadError(f"This thread already ended ({_STATUS_BY_STATE[ticket.state]}).")
        await asyncio.to_thread(close_settled_inbox_items, ledger)
        rt.add("state", "Cancelled")
        self._changed.set()
        return self._summary(ledger.get_ticket(ticket.ticket_id))

    async def integrate_thread(
        self,
        root: Path,
        ticket_id: str,
        *,
        strategy: Literal["merge", "rebase"] = "merge",
    ) -> dict[str, Any]:
        """Merge a ready thread's branch into the current branch with git.

        Uncommitted changes that the branch does not touch stay as they are.
        Studio never stashes or rewrites them: when they overlap the branch,
        nothing merges, the thread keeps its committed branch, and the result's
        ``integration`` says why.

        Raises:
            ThreadError: The thread is not ready.
        """
        if is_private_copy(root):
            raise ThreadError(_NOT_GIT_DETAIL)
        async with self._integrate_lock:
            return await self._integrate_locked(root, ticket_id, strategy=strategy)

    async def _integrate_locked(
        self,
        root: Path,
        ticket_id: str,
        *,
        strategy: Literal["merge", "rebase"],
    ) -> dict[str, Any]:
        ledger = await asyncio.to_thread(self._load, root)
        ticket = self._get(ledger, ticket_id)
        if ticket.state not in (TicketState.READY_FOR_REVIEW, TicketState.CONFLICT):
            status = _STATUS_BY_STATE.get(ticket.state, ticket.state.value)
            raise ThreadError(f"Only a ready thread can be integrated; this one is {status}.")

        async def _noop(_ctx: TicketExecutionContext) -> WorkerExecutionResult:
            return WorkerExecutionResult(success=False, error="No worker execution configured")

        dispatcher = SuperAgentDispatcher(
            repo_path=root, ledger=ledger, worker_fn=_noop, merge_strategy=strategy
        )
        outcomes = await dispatcher.integrate_ready_tickets(ticket_ids=[ticket.ticket_id])
        await asyncio.to_thread(close_settled_inbox_items, ledger)
        final = ledger.get_ticket(ticket.ticket_id)
        rt = self._rt(ticket.ticket_id)
        integration = outcomes[0].integration if outcomes else None
        blocked: dict[str, Any] | None = None
        if final.state == TicketState.INTEGRATED:
            rt.add("state", "Merged into your branch")
        elif integration is not None and integration.status in ("dirty", "error"):
            # The work is intact and committed on its branch; only the folder blocked the merge.
            blocked = {
                "status": integration.status,
                "detail": _merge_blocked_detail(integration.detail, final.branch),
                "files": list(integration.conflicted_files),
            }
            rt.add("blocked", f"Not merged: {integration.detail}")
        else:
            reason = final.blocked_reason or (integration.detail if integration else "")
            rt.add("error", f"Merge did not complete: {reason or final.state.value}")
        rt.integration = blocked
        self._changed.set()
        return self._summary(final)

    async def open_thread_pr(self, root: Path, ticket_id: str) -> dict[str, Any]:
        """Push a ready thread's branch and open a pull request into the current branch.

        The user's working tree is not touched. The thread stays ready with its
        pull request linked; merging happens on GitHub.

        Raises:
            ThreadError: The thread is not ready, or the pull request could not be opened.
        """
        if is_private_copy(root):
            raise ThreadError(_NOT_GIT_DETAIL)
        async with self._integrate_lock:
            ledger = await asyncio.to_thread(self._load, root)
            ticket = self._get(ledger, ticket_id)
            if ticket.state not in (TicketState.READY_FOR_REVIEW, TicketState.CONFLICT):
                raise ThreadError("Only a thread with committed work can open a pull request.")
            if not ticket.branch:
                raise ThreadError("This thread has no branch to open a pull request for.")
            existing = str(ticket.metadata.get("pr_url") or "")
            if existing:
                return self._summary(ticket)
            rt = self._rt(ticket.ticket_id)
            body = (
                f"{ticket.goal}\n\n---\nOpened by the Agent Forge Super-Agent ({ticket.ticket_id})."
            )
            try:
                url = await self._open_pr(root, branch=ticket.branch, title=ticket.title, body=body)
            except PullRequestError as exc:
                rt.integration = {"status": "error", "detail": str(exc), "files": []}
                rt.add("blocked", f"No pull request: {exc}")
                self._changed.set()
                raise ThreadError(str(exc)) from exc
            ledger.update_ticket_metadata(ticket.ticket_id, {"pr_url": url})
            rt.integration = None
            rt.add("state", f"Opened a pull request: {url}")
            self._changed.set()
            return self._summary(ledger.get_ticket(ticket.ticket_id))

    async def apply_thread(
        self,
        root: Path,
        ticket_id: str,
        *,
        paths: list[str] | None = None,
        markers: bool = False,
    ) -> dict[str, Any]:
        """Apply a thread's change to the user's files as uncommitted edits.

        Each file merges three ways with the user's own edits; nothing is
        written unless every file merges cleanly. With *markers*, clashing
        lines are written with conflict markers for the user to fix instead.
        Applying the whole change marks the thread as landed; applying some
        files leaves it ready.

        Raises:
            ThreadError: The thread has no committed change to apply.
        """
        async with self._integrate_lock:
            ledger = await asyncio.to_thread(self._load, root)
            ticket = self._get(ledger, ticket_id)
            if ticket.state not in (TicketState.READY_FOR_REVIEW, TicketState.CONFLICT):
                status = _STATUS_BY_STATE.get(ticket.state, ticket.state.value)
                raise ThreadError(
                    f"Only a thread with committed work can be applied; this one is {status}."
                )
            revisions = await asyncio.to_thread(self._apply_revisions, root, ticket)
            try:
                result = await asyncio.to_thread(
                    apply_change,
                    user_folder(root),
                    revisions[0],
                    revisions[1],
                    paths=paths,
                    git_cwd=root,
                    markers=markers,
                )
            except ApplyError as exc:
                raise ThreadError(str(exc)) from exc
            rt = self._rt(ticket.ticket_id)
            if result.conflicts:
                files = ", ".join(result.conflicts[:4])
                more = len(result.conflicts) - 4
                files += f" and {more} more" if more > 0 else ""
                rt.integration = {
                    "status": "conflict",
                    "detail": (
                        f"Not applied: your edits to {files} change the same lines as this "
                        "thread. Nothing was written. Let the thread resolve it against your "
                        "files, or apply it with conflict markers and fix them yourself."
                    ),
                    "files": list(result.conflicts),
                }
                rt.add("blocked", f"Not applied: lines clash in {files}")
                self._changed.set()
                return self._summary(ledger.get_ticket(ticket.ticket_id))
            rt.integration = None
            touched = result.applied or result.unchanged
            if paths is not None:
                rt.add("state", f"Applied {', '.join(touched) or 'nothing'} to your files")
                self._changed.set()
                return self._summary(ledger.get_ticket(ticket.ticket_id))
            if ticket.branch:
                await asyncio.to_thread(keep_ticket_change, root, ticket.ticket_id, ticket.branch)
            final = ledger.transition_ticket(
                ticket.ticket_id,
                TicketState.INTEGRATED,
                metadata_update={
                    "integration_status": "applied",
                    "applied_files": touched,
                    "marked_files": list(result.marked),
                },
            )
            await asyncio.to_thread(close_settled_inbox_items, ledger)
            if result.marked:
                rt.add(
                    "state",
                    f"Applied with conflict markers in {_files_phrase(result.marked)}: "
                    "fix the marked lines, then commit",
                )
            else:
                rt.add("state", "Applied to your files, not committed")
            self._changed.set()
            return self._summary(final)

    @staticmethod
    def _apply_revisions(root: Path, ticket: Ticket) -> tuple[str, str]:
        """The (base, tip) to apply: from the user's files after a resolution, else the branch."""
        base = str(ticket.metadata.get("apply_base") or "")
        branch = ticket.branch.strip()
        if (
            base
            and branch
            and _git_out(root, "cat-file", "-e", f"{base}^{{commit}}").returncode == 0
            and _git_out(
                root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"
            ).returncode
            == 0
        ):
            return base, f"refs/heads/{branch}"
        revisions = ticket_diff_revisions(root, ticket)
        if revisions is None:
            raise ThreadError("This thread's change is no longer available to apply.")
        return revisions

    async def resolve_thread(self, root: Path, ticket_id: str) -> dict[str, Any]:
        """Have the thread resolve its clash with the user's current files.

        The thread runs again from its own work, with the user's version of each
        clashing file merged in and conflict markers where lines clash. It
        resolves them in its worktree and commits. Applying it afterwards merges
        cleanly as long as those files do not change again. The user's files
        and index are not touched.

        Raises:
            ThreadError: The thread has no committed change, or nothing clashes.
        """
        async with self._integrate_lock:
            ledger = await asyncio.to_thread(self._load, root)
            ticket = self._get(ledger, ticket_id)
            if ticket.state not in (TicketState.READY_FOR_REVIEW, TicketState.CONFLICT):
                status = _STATUS_BY_STATE.get(ticket.state, ticket.state.value)
                raise ThreadError(
                    f"Only a thread with committed work can be resolved; this one is {status}."
                )
            revisions = await asyncio.to_thread(self._apply_revisions, root, ticket)
            try:
                resolution = await asyncio.to_thread(
                    prepare_resolution, user_folder(root), *revisions, git_cwd=root
                )
            except ApplyError as exc:
                raise ThreadError(str(exc)) from exc
            if resolution is None:
                raise ThreadError(
                    "Nothing clashes with your files any more. Apply to my files works now.",
                    status_code=409,
                )
            # Keep the user's snapshot reachable while the thread works.
            _git_out(
                root,
                "update-ref",
                f"refs/agent-forge/tickets/{ticket.ticket_id}/yours",
                resolution.yours,
            )
            files = _files_phrase(resolution.files)
            note = _RESOLVE_NOTE.format(files=", ".join(resolution.files))
            notes = [*list(ticket.metadata.get(FOLLOW_UPS_KEY) or []), note]
            ledger.transition_ticket(
                ticket.ticket_id,
                TicketState.BLOCKED_ON_HUMAN,
                blocked_reason="Resolving against your files.",
                metadata_update={
                    FOLLOW_UPS_KEY: notes,
                    "resume_from": resolution.marked,
                    "apply_base": resolution.yours,
                },
            )
            ticket = ledger.transition_ticket(
                ticket.ticket_id, TicketState.ADMITTED, blocked_reason="", verification_summary=""
            )
            rt = self._rt(ticket.ticket_id)
            rt.add("state", f"Resolving the clash with your files in {files}")
            self._launch(root, ticket.ticket_id, ticket.parent_input_id, None, None)
            self._changed.set()
            return {**self._summary(ledger.get_ticket(ticket.ticket_id)), "outcome": "resolving"}

    async def refresh_pull_requests(self, root: Path) -> list[dict[str, Any]]:
        """Check open pull requests on GitHub; mark the merged ones as landed.

        Returns:
            The threads whose pull request changed state.
        """
        ledger = await asyncio.to_thread(self._load, root)
        changed: list[dict[str, Any]] = []
        for ticket in ledger.list_tickets():
            url = str(ticket.metadata.get("pr_url") or "")
            if (
                not url
                or not self._is_thread(ticket)
                or ticket.state not in (TicketState.READY_FOR_REVIEW, TicketState.CONFLICT)
            ):
                continue
            try:
                state = await self._pr_state(url)
            except PullRequestError as exc:
                _logger.info("Could not read pull request %s: %s", url, exc)
                continue
            if state["state"] == str(ticket.metadata.get("pr_state") or "open"):
                continue
            if state["state"] == "merged":
                if ticket.branch:
                    await asyncio.to_thread(
                        keep_ticket_change, root, ticket.ticket_id, ticket.branch
                    )
                updated = ledger.transition_ticket(
                    ticket.ticket_id,
                    TicketState.INTEGRATED,
                    metadata_update={
                        "integration_status": "pr_merged",
                        "pr_state": "merged",
                        "merged_revision": state.get("merge_commit", ""),
                    },
                )
                self._rt(ticket.ticket_id).add("state", "Pull request merged on GitHub")
            else:
                updated = ledger.update_ticket_metadata(
                    ticket.ticket_id, {"pr_state": state["state"]}
                )
                self._rt(ticket.ticket_id).add("state", f"Pull request {state['state']}")
            changed.append(self._summary(updated))
        if changed:
            await asyncio.to_thread(close_settled_inbox_items, ledger)
            self._changed.set()
        return changed

    async def pull(self, root: Path) -> str:
        """Fast-forward the user's branch from ``origin``, after a pull request merged.

        Raises:
            ThreadError: Git could not fast-forward; the message says why.
        """
        if is_private_copy(root):
            raise ThreadError(_NOT_GIT_DETAIL)
        async with self._integrate_lock:
            try:
                summary = await asyncio.to_thread(pull_current_branch, root)
            except PullRequestError as exc:
                raise ThreadError(str(exc)) from exc
        self._changed.set()
        return summary

    async def aclose(self) -> None:
        """Cancel running threads, for server shutdown."""
        tasks = [rt.task for rt in self._runtime.values() if rt.task and not rt.task.done()]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(BaseException):
                await task


def _git_out(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )


def _landed_detail(ticket: Ticket, landed: str, *, pulled: bool) -> str:
    """Say how a merged thread's work reached the user."""
    if landed == "no_changes":
        return ticket.verification_summary or _NO_CHANGE_DETAIL
    if landed == "applied":
        marked = [str(f) for f in ticket.metadata.get("marked_files") or []]
        if marked:
            return (
                f"Applied to your files with conflict markers in {_files_phrase(marked)}. "
                "Fix the marked lines, then commit."
            )
        return _APPLIED_DETAIL
    if landed == "pr_merged":
        return _PULLED_DETAIL if pulled else _PR_MERGED_DETAIL
    return "Merged into your branch."


def _merge_blocked_detail(detail: str, branch: str) -> str:
    """Say why a merge waits and that the thread's work is safe on its branch."""
    where = f" on {branch}" if branch else ""
    return f"{detail} The work stays committed{where}; you can also open a pull request."


def _merge_blocker(root: Path, branch: str) -> str:
    """Why merging *branch* now would wait for the user's own changes, or ``""``."""
    if not branch:
        return ""
    try:
        found = WorktreeManager(root).merge_blocker(branch)
    except Exception:  # noqa: BLE001 — the merge itself reports a real problem
        return ""
    return found[0] if found else ""


def _outcome_text(ticket: Ticket) -> str:
    status = _STATUS_BY_STATE.get(ticket.state, "queued")
    if status == "ready":
        reason = str(ticket.metadata.get("verification_reason") or "")
        if reason == "unverified":
            return "Done, unchecked: no check command is set."
        return "Done, checks passed."
    if status == "needs_you":
        return f"Needs you: {ticket.blocked_reason or 'approval required'}"
    if status == "failed":
        if ticket.metadata.get("stopped_on_limit"):
            return f"Stopped at agent-forge's per-run limit: {ticket.blocked_reason}"
        return f"Failed: {strip_cli_advice(ticket.blocked_reason) or 'see steps'}"
    if status == "cancelled":
        return "Cancelled"
    if status == "conflict":
        return "Conflicts with your branch"
    if status == "merged":
        if ticket.metadata.get("integration_status") == "no_changes":
            return "Nothing to change"
        return "Merged"
    return status.capitalize()


_TICKET_ID_RE = re.compile(r"^tkt-[0-9a-f]+$")


def looks_like_thread_id(value: str) -> bool:
    """Whether *value* has the shape of a thread id."""
    return bool(_TICKET_ID_RE.match(value.strip()))


__all__ = [
    "ThreadError",
    "ThreadService",
    "ThreadSettings",
    "ThreadStatus",
    "describe_tool_call",
    "looks_like_thread_id",
]
