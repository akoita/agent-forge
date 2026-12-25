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
import dataclasses
import json
import logging
import time
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.agent.command_names import NAMED_LIKE_COMMAND_KEY, NamedLikeCommand
from agent_forge.agent.run_limits import strip_note
from agent_forge.config import load_config
from agent_forge.error_catalog import describe_error, strip_cli_advice
from agent_forge.git_freshness import BranchFreshness
from agent_forge.model_preference import remembered_model
from agent_forge.orchestration.super_agent import (
    START_SNAPSHOT_KEY,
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
    CHECK_COMMAND_KEY,
    FOLLOW_UPS_KEY,
    worker_session_id,
)
from agent_forge.orchestration.super_agent_kept import kept_work
from agent_forge.orchestration.super_agent_store import (
    build_super_router,
    load_super_ledger,
    resolve_ledger_dir,
    validate_ticket_id,
)
from agent_forge.orchestration.super_agent_work import (
    REPORTED_PROBLEMS_KEY,
    THREAD_NETWORK_MODES,
    USAGE_COMPLETION_TOKENS_KEY,
    USAGE_COST_KEY,
    USAGE_PROMPT_TOKENS_KEY,
    check_timed_out,
    is_unverified,
)
from agent_forge.orchestration.super_spec import ticket_view
from agent_forge.orchestration.team_queue import TeamQueueError, assign, require_may_answer
from agent_forge.private_text import without_secrets
from agent_forge.super_agent.checkout_snapshot import keep_snapshot, snapshot_checkout
from agent_forge.super_agent.ownership import (
    RUNS_ELSEWHERE_DETAIL,
    acts_on_threads,
    runs_elsewhere,
    spawn_holding,
)
from agent_forge.super_agent.shadow_repo import (
    FolderCopyError,
    copy_notes,
    is_private_copy,
    refresh_copy,
    user_folder,
)
from agent_forge.super_agent.super_dispatch import DispatchFn, DispatchRequest, run_admitted_tickets
from agent_forge.super_agent.super_inbox import (
    InboxError,
    _configured_person,
    failed_check_command,
    find_item,
    fix_thread_request,
    inbox_view,
    resolve_item,
)
from agent_forge.super_agent.super_thread_batch import (
    BatchState,
    ThreadBatchMixin,
    check_combined,
    passed_its_check,
)
from agent_forge.super_agent.super_thread_earlier import RESULT_ATTEMPT_KEY, has_earlier_result
from agent_forge.super_agent.super_thread_network import (
    ThreadNetworkMixin,
    host_request_view,
    lacked_network,
)
from agent_forge.super_agent.super_thread_recheck import can_recheck
from agent_forge.super_agent.super_thread_state import (
    _ACTIVE_STATUSES,
    _BUDGET_WAIT_DETAIL,
    _BUDGET_WAIT_KEY,
    _FOLDER_TTL_SECONDS,
    _LIVE_STATES,
    _NOT_STARTED_DETAIL,
    _ON_READY_VALUES,
    _RETRIED_DETAIL,
    _SETTINGS_FILE,
    _STALE_DETAIL,
    _STATUS_BY_STATE,
    _THREAD_SOURCE_TAG,
    _UNSETTLED_STATES,
    _WORK_LOST_DETAIL,
    ANSWER_KINDS,
    CHAT_ID_KEY,
    OnReady,
    ThreadError,
    ThreadSettings,
    ThreadStatus,
    _git_out,
    _host_run_text,
    _landed_detail,
    _merge_blocker,
    _outcome_text,
    _short,
    _ThreadRuntime,
    describe_tool_call,
    looks_like_thread_id,
)
from agent_forge.super_agent.super_thread_steering import ThreadSteeringMixin
from agent_forge.super_agent.super_thread_update import behind_view
from agent_forge.super_agent.thread_pr import (
    folder_info,
    open_pull_request,
    pull_request_state,
)
from agent_forge.token_budget import (
    DEFAULT_SUPER_AGENT_TOKENS,
    DEFAULT_THREAD_STEPS,
    DEFAULT_THREAD_TOKENS,
)
from agent_forge.tools.report_problem import REPORT_PROBLEM_TOOL
from agent_forge.visible_text import one_line

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from agent_forge.agent.frozen_spec import FrozenSpec
    from agent_forge.agent.session import SessionStore
    from agent_forge.config import ForgeConfig
    from agent_forge.orchestration.events import Event
    from agent_forge.orchestration.super_agent import Ticket
    from agent_forge.people import Person
    from agent_forge.super_agent.super_thread_batch import CombinedCheck
    from agent_forge.super_agent.super_thread_state import PullRequestOpener


_logger = logging.getLogger(__name__)


def _limit_detail(ticket: Ticket) -> str:
    """Why a run stopped at the per-run limit, and how to continue it."""
    kept = (
        f" Its work so far is committed on {ticket.branch}."
        if ticket.metadata.get("partial_commit") and ticket.branch
        else ""
    )
    return (
        f"Stopped at agent-forge's per-run limit ({ticket.blocked_reason}).{kept} "
        "Continue to pick up where it stopped."
    )


def _not_started_detail(ticket: Ticket) -> str:
    """What a queued thread that nothing will pick up needs from the user."""
    if ticket.metadata.get("commit_sha"):
        return _WORK_LOST_DETAIL
    if ticket.blocked_reason:
        return (
            f"{_short(ticket.blocked_reason, 160)}. Choose Let it run to redo it on "
            "your current branch."
        )
    return _NOT_STARTED_DETAIL


def _spent(ticket: Ticket, rt: Any) -> tuple[int, float]:
    """Tokens and dollars *ticket* used: this program's count, or the saved one if higher.

    The saved count outlasts a restart. The live one includes the current run.
    """
    saved = ticket.metadata
    tokens = int(saved.get(USAGE_PROMPT_TOKENS_KEY) or 0) + int(
        saved.get(USAGE_COMPLETION_TOKENS_KEY) or 0
    )
    cost = float(saved.get(USAGE_COST_KEY) or 0.0)
    if rt is None:
        return tokens, cost
    return max(tokens, rt.tokens), max(cost, rt.cost_usd)


def _runtime_fields(rt: Any, status: str) -> dict[str, Any]:
    """Live progress and timing; empty when the thread is not running here."""
    if rt is None:
        return {
            "current_step": "",
            "step_progress": "",
            "step_output": "",
            "allowed_hosts": [],
            "declined_hosts": [],
            "steps": 0,
            "started_at": None,
            "finished_at": None,
            "queued_notes": 0,
        }
    working = status in ("running", "checking") or rt.merging
    return {
        "current_step": rt.current_step if working else "",
        "step_progress": rt.step_progress() if working else "",
        "step_output": rt.step_output if working else "",
        "allowed_hosts": list(rt.allowed_hosts) if working else [],
        "declined_hosts": list(rt.declined_hosts) if working else [],
        "steps": rt.steps,
        "started_at": rt.started_at,
        "finished_at": rt.finished_at,
        "queued_notes": len(rt.pending_notes),
    }


#: States whose threads hold their token budget: running, or about to run.
_RESERVING_STATES = frozenset({TicketState.ADMITTED, TicketState.DISPATCHED, TicketState.VERIFYING})


def _note_flattened(rt: Any, data: dict[str, Any]) -> None:
    """Say that folders the work had made repositories were saved as plain files."""
    # The agent chose these names.
    names = [one_line(str(name)) for name in data.get("flattened") or []]
    if names:
        more = f" and {len(names) - 4} more" if len(names) > 4 else ""
        rt.add(
            "state",
            f"The work made a git repository in {', '.join(names[:4])}{more}. Its files were "
            "saved as plain files, without that repository's history.",
        )


def _error_card(ticket: Ticket, rt: Any, status: str) -> dict[str, Any] | None:
    """Why a failed thread failed, with the actions that fix it."""
    if status != "failed":
        return None
    cause = ticket.blocked_reason or (rt.error if rt is not None else "")
    return describe_error(cause).to_meta() if cause else None


class ThreadService(ThreadSteeringMixin, ThreadBatchMixin, ThreadNetworkMixin):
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
        combined_check: CombinedCheck | None = None,
    ) -> None:
        self._dispatch_fn: DispatchFn = dispatch_fn or run_admitted_tickets
        self._config_loader = config_loader or load_config
        self._session_store = session_store
        self._open_pr: PullRequestOpener = pr_opener or open_pull_request
        self._pr_state = pr_state_reader or pull_request_state
        self._combined_check = combined_check or check_combined
        #: The last threads applied together, by folder.
        self._batches: dict[str, BatchState] = {}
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
        #: Threads that this program queued for token budget. One left from before a
        #: restart waits for the user instead of starting by surprise (#770).
        self._queued_here: set[str] = set()
        #: Failed threads that were retried as a new thread; they no longer wait for you.
        self._retried: set[str] = set()
        # One question to a folder's remote at a time, shared by threads started together.
        self._remote_lock = asyncio.Lock()
        self._remote_checks: dict[str, tuple[float, BranchFreshness]] = {}
        #: The (local, remote) commits the user chose to start from although behind.
        self._accepted_old: dict[str, tuple[str, str]] = {}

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
                swarms = data.get("swarms")
                network = data.get("network")
                loaded = ThreadSettings(
                    verify_command=data.get("verify_command"),
                    on_ready=on_ready if on_ready in _ON_READY_VALUES else None,
                    swarms=swarms if isinstance(swarms, bool) else None,
                    network=network if network in THREAD_NETWORK_MODES else None,
                )
            self._settings[key] = loaded
        return self._settings[key]

    def _save(self, root: Path, settings: ThreadSettings) -> None:
        self._settings[str(root)] = settings
        path = self._settings_file(root)
        if path is None:
            return
        data = {
            "verify_command": settings.verify_command,
            "on_ready": settings.on_ready,
            "swarms": settings.swarms,
            "network": settings.network,
        }
        with contextlib.suppress(OSError):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data), encoding="utf-8")

    def on_ready(self, root: Path) -> OnReady:
        """What happens to a thread's work in *root*: ask, apply, merge, or open a PR."""
        chosen = self._current(root).on_ready
        if chosen in _ON_READY_VALUES:
            return chosen  # type: ignore[return-value]
        cfg = self._config()
        return cfg.super_agent.on_thread_ready if cfg is not None else "ask"

    def swarms_choice(self, root: Path) -> bool | None:
        """Studio's swarm choice for *root*: on, off, or ``None`` to follow the config."""
        return self._current(root).swarms

    def set_swarms(self, root: Path, enabled: bool | None) -> None:
        """Turn swarms on or off for *root*, kept across restarts. ``None`` follows the config."""
        self._save(root, dataclasses.replace(self._current(root), swarms=enabled))

    def network(self, root: Path) -> str:
        """What threads' sandboxes in *root* may reach: off, or the package registries."""
        chosen = self._current(root).network
        if chosen is not None and chosen in THREAD_NETWORK_MODES:
            return chosen
        cfg = self._config()
        return cfg.super_agent.thread_network if cfg is not None else "off"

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
            "network": self.network(root),
            "configured_network": cfg.super_agent.thread_network if cfg is not None else "off",
        }

    def update_settings(
        self,
        root: Path,
        *,
        verify_command: str | None,
        provider: str | None = None,
        model: str | None = None,
        on_ready: str | None = None,
        network: str | None = None,
    ) -> dict[str, Any]:
        """Set the thread defaults for *root*. ``verify_command=None`` uses the config.

        ``on_ready=None`` and ``network=None`` keep the current choice. The
        settings are saved with the folder's threads, so they outlast a Studio
        restart.

        Raises:
            ThreadError: *on_ready* is not ask, apply, merge, or pull_request, or
                *network* is not off or registries.
        """
        if on_ready is not None and on_ready not in _ON_READY_VALUES:
            raise ThreadError("When a thread is done: choose ask, apply, merge, or pull_request.")
        if network is not None and network not in THREAD_NETWORK_MODES:
            raise ThreadError("Thread network: choose off or registries.")
        cleaned = verify_command.strip() if isinstance(verify_command, str) else None
        current = self._current(root)
        self._save(
            root,
            ThreadSettings(
                verify_command=cleaned,
                provider=(provider or "").strip() or None,
                model=(model or "").strip() or None,
                on_ready=current.on_ready if on_ready is None else on_ready,
                swarms=current.swarms,
                network=current.network if network is None else network,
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

    def _summary(
        self,
        ticket: Ticket,
        *,
        was_live: frozenset[str] = frozenset(),
        elsewhere: bool = False,
    ) -> dict[str, Any]:
        rt = self._runtime.get(ticket.ticket_id)
        live = rt is not None and rt.live
        if ticket.ticket_id in was_live and ticket.state in _UNSETTLED_STATES:
            # Its run or merge ended after *ticket* was read: this state is old,
            # not abandoned or waiting for the user.
            live = True
        runs_there = elsewhere and not live
        elsewhere = elsewhere and not live and ticket.state in _LIVE_STATES
        live = live or elsewhere
        landed = str(ticket.metadata.get("integration_status") or "")
        pulled = landed == "pr_merged" and self._in_checkout(
            str(ticket.metadata.get("merged_revision") or "")
        )
        status, detail = self._status_and_detail(ticket, live=live, landed=landed, pulled=pulled)
        if runs_there and ticket.metadata.get(_BUDGET_WAIT_KEY) and status == "needs_you":
            status, detail = "queued", RUNS_ELSEWHERE_DETAIL
        if elsewhere:
            detail = RUNS_ELSEWHERE_DETAIL
        host_request = host_request_view(rt) if live else None
        if host_request is not None:
            # The worker waits for the user's answer to its network request (ADR-055).
            status = "needs_you"
            detail = f"Asks to reach {', '.join(host_request['hosts'])}: {host_request['reason']}"
        reason = str(ticket.metadata.get("verification_reason") or "")
        tokens, cost_usd = _spent(ticket, rt)
        problems = list(ticket.metadata.get(REPORTED_PROBLEMS_KEY) or [])
        return {
            "id": ticket.ticket_id,
            "title": ticket.title,
            "status": status,
            "state": ticket.state.value,
            "kind": ticket.kind.value,
            "checked": status == "ready" and reason != "" and not is_unverified(ticket),
            "unchecked": status == "ready" and is_unverified(ticket),
            "check_timed_out": status == "ready" and check_timed_out(ticket),
            # The worker found nothing to change, so nothing was merged.
            "no_change": ticket.state == TicketState.INTEGRATED and landed == "no_changes",
            "detail": _short(detail, 240) if detail else "",
            **_runtime_fields(rt, status),
            "tokens": tokens,
            "cost_usd": round(cost_usd, 6),
            "attempts": ticket.attempts,
            "branch": ticket.branch,
            "created_at": ticket.created_at,
            "updated_at": ticket.updated_at,
            "swarm_id": str(ticket.metadata.get("swarm_id") or ""),
            # The chat that started it, so another chat's update leaves it out (#741).
            "chat_id": str(ticket.metadata.get(CHAT_ID_KEY) or ""),
            "pr_url": str(ticket.metadata.get("pr_url") or ""),
            # What the worker reported with report_problem on its last run (#733).
            "problems": problems,
            # The approved spec it is held to, and how its checks did (#971).
            "spec": ticket_view(ticket),
            # It went without a download, and the folder's thread network is still off.
            "lacked_network": not live
            and lacked_network(
                rt,
                status,
                [ticket.verification_summary or "", *(str(p.get("detail")) for p in problems)],
            )
            and self._last_root is not None
            and self.network(self._last_root) == "off",
            "pr_state": str(
                ticket.metadata.get("pr_state") or ("open" if ticket.metadata.get("pr_url") else "")
            ),
            # How a merged thread landed: merged, applied (uncommitted edits), or pr_merged.
            "landed": landed if status == "merged" else "",
            # A pull request merged on GitHub that the user's branch does not have yet.
            "needs_pull": landed == "pr_merged" and not pulled,
            "live": live,
            # It waits for token budget; Let it run starts it now, above the budget.
            "waits_for_budget": status == "queued" and self._is_queued_here(ticket),
            # The worker's open request to reach named hosts, for the user to answer.
            "host_request": host_request,
            # It waits because the user's branch is behind its remote.
            "behind": behind_view(ticket),
            # An earlier run's finished work, which the user can still go back to.
            "earlier_result": has_earlier_result(ticket),
            # Its check failed, but its change is kept: only the check can run again.
            "can_recheck": can_recheck(ticket),
            # The change stays viewable after a merge, from refs kept for it.
            "has_diff": bool(ticket.branch)
            or (ticket.state == TicketState.INTEGRATED and landed == "merged"),
            # Why a failed thread failed, with the actions that fix it.
            "error": _error_card(ticket, rt, status),
            "integration": (
                rt.integration
                if rt is not None and rt.integration and status in ("ready", "merged")
                else None
            ),
        }

    def _status_and_detail(
        self, ticket: Ticket, *, live: bool, landed: str, pulled: bool
    ) -> tuple[str, str]:
        """The card's status and its one-line explanation."""
        status = _STATUS_BY_STATE.get(ticket.state, "queued")
        detail = ticket.blocked_reason or ticket.verification_summary
        if status == "ready" and ticket.kind in ANSWER_KINDS:
            # Its result is an answer: nothing was committed, so nothing lands.
            status = "answered"
        if status in ("running", "checking") and not live:
            status = "failed"
            detail = _STALE_DETAIL
        retried = ticket.ticket_id in self._retried
        if status == "failed" and not retried and ticket.metadata.get("stopped_on_limit"):
            detail = _limit_detail(ticket)
        if status == "failed" and retried:
            status, detail = "cancelled", _RETRIED_DETAIL
        elif status == "merged":
            detail = _landed_detail(ticket, landed, pulled=pulled)
        elif status == "needs_you" and ticket.metadata.get(_BUDGET_WAIT_KEY):
            if self._is_queued_here(ticket):
                status, detail = "queued", _BUDGET_WAIT_DETAIL
            else:
                # Queued before a restart: nothing starts it now but the user.
                detail = _NOT_STARTED_DETAIL
        elif status == "queued" and not live:
            # Nothing will pick it up on its own, for example after a restart.
            status, detail = "needs_you", _not_started_detail(ticket)
        if detail:
            detail = strip_cli_advice(detail)
            # Older threads stored wording from before "integrate" became "merge".
            detail = detail.replace("before you integrate it", "before you merge it")
        return status, detail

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
        # Runs on a worker thread, so a run can end between the two reads.
        was_live = self.live_ids()
        ledger = self._load(root)
        tickets = [t for t in ledger.list_tickets() if include_tickets or self._is_thread(t)]
        elsewhere = runs_elsewhere(root)
        if not elsewhere:
            tickets = [self._recover_finished_work(root, ledger, t) for t in tickets]
        self._retried.update(
            str(t.metadata["retry_of"]) for t in tickets if t.metadata.get("retry_of")
        )
        tickets.sort(key=lambda t: t.created_at, reverse=True)
        return [
            self._with_merge_check(root, self._summary(t, was_live=was_live, elsewhere=elsewhere))
            for t in tickets
        ]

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
            or kept_work(ticket) is not None  # its newest work has a failed check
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
            "inbox": inbox_view(self._load(root), threads),
            "settings": self.settings(root),
            "folder": {**self.folder(root), **self._copy_notes(root)},
            "batch": self.batch_view(root),
        }

    @acts_on_threads
    async def resolve_inbox(
        self,
        root: Path,
        item_id: str,
        decision: Literal["approve", "reject"],
        *,
        person: Person | None = None,
    ) -> None:
        """Answer a Needs you item: approve or reject it, or merge a review bundle (#564).

        Args:
            root: The folder's thread root.
            item_id: The item to answer.
            decision: The answer.
            person: The invited person who answers; ``None`` for the owner (#876).

        Raises:
            ThreadError: The item does not exist, is already resolved, or *person*
                may not answer it.
        """
        note = f"answered in Studio by {person.name}" if person else "answered in Studio"
        async with self._lock:
            ledger = await asyncio.to_thread(self._load, root)
            try:
                require_may_answer(ledger, item_id, person)
                await resolve_item(root, ledger, item_id, decision, note=note)
            except (InboxError, TeamQueueError) as exc:
                raise ThreadError(str(exc), status_code=exc.status_code) from exc
        self._changed.set()

    @acts_on_threads
    async def assign_inbox(
        self, root: Path, item_id: str, owners: list[str], *, person: Person | None = None
    ) -> None:
        """Set who owns a Needs you item; an empty list gives it back to anyone (#876).

        Raises:
            ThreadError: Unknown item, nothing to assign, or *person* may not assign.
        """
        async with self._lock:
            ledger = await asyncio.to_thread(self._load, root)
            try:
                assign(ledger, item_id, owners, by=person, by_name=_configured_person())
            except TeamQueueError as exc:
                raise ThreadError(str(exc), status_code=exc.status_code) from exc
        self._changed.set()

    @acts_on_threads
    async def fix_inbox(self, root: Path, item_id: str) -> dict[str, Any]:
        """Start a thread that fixes a failed whole check, and close its item (#564).

        Raises:
            ThreadError: The item does not exist, is resolved, or is not a failed check.
        """
        ledger = await asyncio.to_thread(self._load, root)
        try:
            item = find_item(ledger, item_id)
            title, instructions = fix_thread_request(item)
        except InboxError as exc:
            raise ThreadError(str(exc), status_code=exc.status_code) from exc
        command = failed_check_command(ledger, item)
        thread = await self.start_thread(
            root,
            title=title,
            instructions=instructions,
            kind="fix",
            source="inbox",
            metadata={CHECK_COMMAND_KEY: command} if command else None,
        )
        async with self._lock:
            ledger = await asyncio.to_thread(self._load, root)
            AttentionBudget().resolve_item(
                ledger, item_id, "approve", resolution_note=f"fix thread {thread['id']}"
            )
        self._changed.set()
        return thread

    @staticmethod
    def _copy_notes(root: Path) -> dict[str, Any]:
        """What the private copy of a folder without git leaves out, for Studio to show."""
        notes = copy_notes(root) if is_private_copy(root) else None
        if notes is None:
            return {}
        skipped = [f"{name}/" for name in notes.skipped_dirs] + notes.skipped_files
        return {
            "skipped": skipped[:50],
            "skipped_count": len(skipped),
            "repositories": notes.repositories[:50],
            "repositories_count": len(notes.repositories),
            "too_big": notes.too_big,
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
        # Runs on a worker thread, so a run can end between the two reads.
        was_live = self.live_ids()
        ledger = self._load(root)
        ticket = self._get(ledger, ticket_id)
        elsewhere = runs_elsewhere(root)
        if not elsewhere:
            ticket = self._recover_finished_work(root, ledger, ticket)
        rt = self._runtime.get(ticket.ticket_id)
        return {
            **self._with_merge_check(
                root, self._summary(ticket, was_live=was_live, elsewhere=elsewhere)
            ),
            "goal": ticket.goal,
            "follow_ups": list(ticket.metadata.get(FOLLOW_UPS_KEY) or []),
            "pending_notes": list(rt.pending_notes) if rt is not None else [],
            "verification_summary": ticket.verification_summary,
            # The end of a failed check's output, so the thread shows why it failed.
            "check_output": str(ticket.metadata.get("check_output") or ""),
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
            attempt = int(ticket.metadata.get(RESULT_ATTEMPT_KEY) or ticket.attempts)
            session = self._session_store.load(worker_session_id(ticket.ticket_id, attempt))
        except Exception:  # noqa: BLE001 — no stored transcript yet
            return []
        return list(session.messages)

    def _record_problems(self, root: Path, ticket: Ticket) -> Ticket:
        """Keep the problems the last run's worker reported on its ticket (#733).

        The card, the Super-Agent's update and ``read_thread`` then show them
        without reading the worker's conversation again.
        """
        problems = self._problems(ticket)
        if problems == list(ticket.metadata.get(REPORTED_PROBLEMS_KEY) or []):
            return ticket
        try:
            return self._load(root).update_ticket_metadata(
                ticket.ticket_id, {REPORTED_PROBLEMS_KEY: problems}
            )
        except (KeyError, OSError) as exc:
            _logger.warning("Could not record problems for %s: %s", ticket.ticket_id, exc)
            return ticket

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

    @acts_on_threads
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
        spec: FrozenSpec | None = None,
    ) -> dict[str, Any]:
        """Create a thread for *instructions* and start its worker.

        ``metadata`` is stored on the thread's ticket, for example the swarm it
        belongs to. *spec* is an approved change spec: its checks decide the
        thread's work, in the form they were approved (#971).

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

        # A thread resuming earlier work keeps its start, whatever the remote has now.
        resuming = bool((metadata or {}).get("resume_from"))
        remote = BranchFreshness() if resuming else await self._ask_remote(root)
        waits = self._must_wait(root, remote, ticket_kind, metadata)
        if not waits:
            metadata = await self._starting_point(root, ticket_kind, metadata)
        async with self._lock:
            ledger = await asyncio.to_thread(self._load, root)
            router = build_super_router(root, ledger, config=self._config(), planner_fn=_planner)
            route = await router.route_input(clean_goal, source="studio", spec=spec)
        if not route.tickets:
            raise ThreadError("The thread could not be created.", status_code=500)
        ticket = route.tickets[0]
        snapshot = str(ticket.metadata.get(START_SNAPSHOT_KEY) or "")
        if snapshot:
            await asyncio.to_thread(keep_snapshot, root, ticket.ticket_id, snapshot)
        rt = self._rt(ticket.ticket_id)
        rt.add("state", "Thread created")
        if snapshot:
            rt.add("state", "Starts from your files as they are now, uncommitted edits included")
        if remote.sentence() and not waits:
            rt.add("state", remote.sentence())
        rt.provider, rt.model = provider, model
        admitted = ticket.ticket_id in route.admitted_ids
        await self._begin(root, ticket, admitted=admitted, waits_for=remote if waits else None)
        self._changed.set()
        fresh = self._load(root).get_ticket(ticket.ticket_id)
        return {**self._summary(fresh), "start_note": "" if waits else remote.sentence()}

    async def _begin(
        self, root: Path, ticket: Ticket, *, admitted: bool, waits_for: BranchFreshness | None
    ) -> None:
        """Launch a new thread, or make it wait: for an answer, for budget, or for approval."""
        rt = self._rt(ticket.ticket_id)
        for_budget = ticket.metadata.get("admission_category") == "budget_limit"
        if not admitted and not for_budget:
            rt.add("state", "Waiting for your approval before it runs")
            if waits_for is not None:
                # One question is enough: the approval already asks before it starts.
                rt.add("state", waits_for.sentence())
                await self._start_from_now(root, ticket)
            return
        if admitted and waits_for is None:
            input_id = ticket.parent_input_id
            self._launch(root, ticket.ticket_id, input_id, rt.provider, rt.model)
            return
        ledger = await asyncio.to_thread(self._load, root)
        if waits_for is not None:
            self._close_ticket_inbox(ledger, ticket.ticket_id, "waits for the user's branch")
            self._hold(ledger, ledger.get_ticket(ticket.ticket_id), waits_for)
            return
        # Running threads hold the token budget; this one starts when one ends.
        self._close_ticket_inbox(ledger, ticket.ticket_id, "waits for a running thread")
        ledger.transition_ticket(
            ticket.ticket_id,
            TicketState.BLOCKED_ON_HUMAN,
            metadata_update={_BUDGET_WAIT_KEY: True},
        )
        rt.add("state", _BUDGET_WAIT_DETAIL)
        self._queued_here.add(ticket.ticket_id)
        # Threads that wait for a person hold no budget: it may fit already.
        await self._start_waiting(root)

    async def _starting_point(
        self, root: Path, kind: TicketKind, metadata: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """Prepare where a new thread starts: the user's files as they are now.

        A folder that is not a git repository refreshes its private copy. In a
        git repository with uncommitted edits, a thread that works in its own
        worktree starts from a snapshot of them (#633), unless finished threads
        merge or open a pull request on their own. Read-only threads read
        the folder itself, and a thread resuming earlier work keeps its start.

        Raises:
            ThreadError: The private copy could not be refreshed.
        """
        if is_private_copy(root):
            try:
                await asyncio.to_thread(refresh_copy, root)
            except FolderCopyError as exc:
                raise ThreadError(str(exc)) from exc
            return metadata
        if kind in (TicketKind.RESEARCH, TicketKind.REVIEW) or (metadata or {}).get("resume_from"):
            return metadata
        if self.on_ready(root) in ("merge", "pull_request"):
            # Threads that merge or open a pull request on their own build on the
            # last commit: that is what lands, without the user's uncommitted edits.
            return metadata
        snapshot = await asyncio.to_thread(snapshot_checkout, root)
        return {**(metadata or {}), START_SNAPSHOT_KEY: snapshot} if snapshot else metadata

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
            # Read when each thread is checked: a command saved mid-run applies (petstore).
            verify_command=lambda: self._current(root).verify_command,
            network=rt.started_with(self.network(root)),
            parent_input_id=input_id,
            event_sink=lambda event: self._on_event(ticket_id, event),
            host_approver=self.host_approver(ticket_id),
        )
        rt.error = ""
        rt.finished_at = None
        rt.integration = None
        rt.task = spawn_holding(root, self._run(root, ticket_id, request))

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
            rt.error = without_secrets(str(exc)) or exc.__class__.__name__
            rt.add("error", rt.error)
            await asyncio.to_thread(self._fail_if_stuck, root, ticket_id, rt.error)
        finally:
            rt.finished_at = time.time()
            rt.begin_step("")
            self._changed.set()
        await self._after_run(root, ticket_id)
        await self._start_waiting(root)

    async def _start_waiting(self, root: Path) -> None:
        """Start threads that wait for token budget, oldest first, while it lasts.

        A thread reserves its whole token budget while it runs or is about to.
        When the folder's total is reserved, a new thread waits instead of
        asking the user, and starts here once a running thread ends. Threads
        that wait for a person hold no budget here: they are re-admitted when
        the person lets them run (petstore dogfood, run 2).
        """
        cfg = self._config()
        limit = cfg.super_agent.max_total_tokens if cfg is not None else DEFAULT_SUPER_AGENT_TOKENS
        async with self._lock:
            ledger = await asyncio.to_thread(self._load, root)
            tickets = ledger.list_tickets()
            # Only threads that run here reserve: one left over from before a
            # restart, or run by another Studio, must not hold the queue (run 3).
            reserved = sum(
                t.budget.max_tokens
                for t in tickets
                if t.state in _RESERVING_STATES and self._runs_here(t.ticket_id)
            )
            waiting = sorted(
                (t for t in tickets if self._is_queued_here(t)),
                key=lambda t: t.created_at,
            )
            started: list[Ticket] = []
            for ticket in waiting:
                # Nothing running: the oldest waiting thread always starts.
                if reserved and reserved + ticket.budget.max_tokens > limit:
                    break
                reserved += ticket.budget.max_tokens
                rt = self._rt(ticket.ticket_id)
                rt.starting = True
                given = list(ticket.metadata.get(FOLLOW_UPS_KEY) or [])
                notes, rt.pending_notes = [*given, *rt.pending_notes], []
                started.append(
                    ledger.transition_ticket(
                        ticket.ticket_id,
                        TicketState.ADMITTED,
                        blocked_reason="",
                        metadata_update={_BUDGET_WAIT_KEY: False, FOLLOW_UPS_KEY: notes},
                    )
                )
        for ticket in started:
            rt = self._rt(ticket.ticket_id)
            rt.add("state", "Starts now")
            try:
                self._launch(root, ticket.ticket_id, ticket.parent_input_id, rt.provider, rt.model)
            finally:
                rt.starting = False
        if started:
            self._changed.set()

    def _is_queued_here(self, ticket: Ticket) -> bool:
        """Whether *ticket* waits for token budget and this program will start it."""
        return (
            ticket.state == TicketState.BLOCKED_ON_HUMAN
            and bool(ticket.metadata.get(_BUDGET_WAIT_KEY))
            and ticket.ticket_id in self._queued_here
        )

    def _runs_here(self, ticket_id: str) -> bool:
        """Whether this Studio runs the thread's worker now."""
        rt = self._runtime.get(ticket_id)
        return rt is not None and rt.task is not None and not rt.task.done()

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
        follows the folder's policy: wait for the user (the default), apply the
        change, merge the branch, or open a pull request for it.
        """
        rt = self._rt(ticket_id)
        # Still live until this is over: between the end of the run and the start of
        # a merge, a reader would otherwise see a finished thread that nothing follows.
        rt.settling = True
        rt.task = None  # this run is over; a follow-up may start the next one
        try:
            await self._settle_run(root, ticket_id, rt)
        finally:
            rt.settling = False
            self._changed.set()

    async def _settle_run(self, root: Path, ticket_id: str, rt: _ThreadRuntime) -> None:
        ledger = await asyncio.to_thread(self._load, root)
        try:
            ticket = ledger.get_ticket(ticket_id)
        except KeyError:
            return
        rt.add("state", _outcome_text(ticket))
        async with self._lock:
            ticket = await asyncio.to_thread(self._record_problems, root, ticket)
        ticket = await self._drop_replaced_branch(root, ledger, ticket)
        for problem in ticket.metadata.get(REPORTED_PROBLEMS_KEY) or []:
            rt.add("error", f"The worker reported a problem: {problem['detail']}")
        if rt.pending_notes and ticket.metadata.get("stopped_on_refusals"):
            rt.pending_notes = []
            rt.add("state", "Not sent: the thread stopped after refused actions. Send it again.")
        elif rt.pending_notes and ticket.state not in (TicketState.CANCELLED,):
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
            await self._land_finished(root, ticket)

    def _landing_policy(self, root: Path, ticket: Ticket) -> str:
        """The folder's policy, or ``ask`` when this thread's work must wait for the user."""
        rt = self._rt(ticket.ticket_id)
        policy: str = self.on_ready(root)
        if is_private_copy(root) and policy != "apply":
            # No branch or remote to land on: "merge" applies to the folder instead.
            policy = "apply_one" if policy == "merge" else "ask"
        if policy == "apply" and not passed_its_check(ticket):
            rt.add("state", "Waits for you: only work that passed its check applies by itself")
            return "ask"
        alike = NamedLikeCommand.from_record(ticket.metadata.get(NAMED_LIKE_COMMAND_KEY) or None)
        if policy not in ("ask", "pull_request") and alike is not None and alike.waits_for_person:
            rt.add("state", "Waits for you: it adds files named like a word of its check command")
            return "ask"
        if policy not in ("ask", "pull_request") and check_timed_out(ticket):
            rt.add("state", "Waits for you: its check did not finish in time")
            return "ask"
        return policy

    async def _land_finished(self, root: Path, ticket: Ticket) -> None:
        """Do what the folder's policy says with a thread that just committed its work."""
        ticket_id, rt = ticket.ticket_id, self._rt(ticket.ticket_id)
        policy = self._landing_policy(root, ticket)
        if policy in ("merge", "apply", "apply_one"):
            try:
                files = await self.host_run_files(root, [ticket_id])
            except ThreadError as exc:
                rt.add("error", str(exc))
                return
            if files:
                rt.add("state", f"Waits for you: {_host_run_text(files)}")
                return
        if policy == "ask":
            return
        rt.merging = True
        rt.begin_step(
            {
                "merge": "Merging into your branch",
                "apply": "Applying to your files",
                "apply_one": "Applying to your files",
            }.get(policy, "Opening a pull request")
        )
        self._changed.set()
        try:
            if policy == "merge":
                await self.integrate_thread(root, ticket_id)
            elif policy == "apply":
                await self._apply_finished(root, ticket_id)
            elif policy == "apply_one":
                await self.apply_thread(root, ticket_id)
            else:
                await self.open_thread_pr(root, ticket_id)
        except Exception as exc:  # noqa: BLE001 — shown on the thread, never raised
            _logger.warning("Landing thread %s failed: %s", ticket_id, exc)
            rt.add("error", _short(exc, 200))
        finally:
            rt.merging = False
            rt.begin_step("")

    async def _apply_finished(self, root: Path, ticket_id: str) -> None:
        """Apply one thread that just finished, for the folder's "apply as they finish"."""
        batch = await self.apply_threads(root, [ticket_id], automatic=True)
        if batch.get("state") == "failed":
            rt = self._rt(ticket_id)
            rt.integration = {"status": "error", "detail": batch["detail"], "files": []}
            rt.add("blocked", batch["detail"])

    async def _on_event(self, ticket_id: str, event: Event) -> None:
        rt = self._rt(ticket_id)
        kind = event.type.value
        data = event.data or {}
        if rt.note_progress(kind, data):
            return  # clients poll it; it is no change that someone waits for
        _note_flattened(rt, data)  # only the end of a worktree carries it
        if kind == "tool.called":
            text = describe_tool_call(
                str(data.get("tool_name", "tool")), data.get("arguments") or {}
            )
            rt.begin_step(text)
            rt.steps += 1
            rt.add("step", text)
        elif kind == "tool.completed" and data.get("has_error"):
            reason = data.get("error") or f"exit code {data.get('exit_code', '?')}"
            rt.add("error", f"{data.get('tool_name', 'tool')} failed: {_short(reason)}")
        elif kind == "iteration.started":
            rt.begin_step("Thinking")
        elif kind == "worktree.created":
            rt.add("state", f"Working on branch {data.get('branch', '')}".strip())
        elif kind == "super.ticket.dispatched":
            rt.new_attempt()
            attempt = data.get("attempt")
            rt.add("state", f"Attempt {attempt}" if attempt else "Running")
        elif kind == "super.ticket.updated" and data.get("state") == TicketState.VERIFYING.value:
            rt.begin_step("Running checks")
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

    def summary(self, ticket: Ticket, *, was_live: frozenset[str] = frozenset()) -> dict[str, Any]:
        """Return the thread summary of *ticket*.

        Pass the :meth:`live_ids` taken before *ticket* was read, so a run that
        ended since then does not make the thread look abandoned.
        """
        return self._summary(ticket, was_live=was_live)

    def live_ids(self) -> frozenset[str]:
        """Threads that run, merge or are about to run in this server now."""
        return frozenset(tid for tid, rt in list(self._runtime.items()) if rt.live)

    def usage(self, ticket_id: str) -> tuple[int, float]:
        """Tokens and dollars a thread's workers used while this server ran."""
        rt = self._runtime.get(ticket_id)
        return (rt.tokens, rt.cost_usd) if rt is not None else (0, 0.0)

    def is_live(self, ticket_id: str) -> bool:
        """Whether a worker of this thread is running in this server now."""
        rt = self._runtime.get(ticket_id)
        return bool(rt is not None and rt.task is not None and not rt.task.done())

    @property
    def live_count(self) -> int:
        """Threads that run, merge or are about to run in this server."""
        return sum(rt.live for rt in self._runtime.values())

    def notify_changed(self) -> None:
        """Wake anyone waiting on thread changes, for example after a swarm update."""
        self._changed.set()

    # -- waiting ---------------------------------------------------------

    async def changed(self, *, timeout_seconds: float) -> bool:
        """Wait for any thread to change. ``False`` when none did in time."""
        self._changed.clear()
        try:
            # Not ``wait_for``: on Python 3.11 it can lose a cancel that arrives
            # while it winds down, and the caller then never stops.
            async with asyncio.timeout(timeout_seconds):
                await self._changed.wait()
        except TimeoutError:
            return False
        return True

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
        # Cleared before each read, so a change during the read wakes the wait below.
        self._changed.clear()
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
            with contextlib.suppress(TimeoutError):
                # Not wait_for: Python 3.11's swallows a cancellation that arrives just
                # as the event is set, so a cancelled wait would go on.
                async with asyncio.timeout(min(remaining, 5.0)):
                    await self._changed.wait()
            self._changed.clear()
            threads = await asyncio.to_thread(self.list_threads, root)

    async def aclose(self) -> None:
        """Cancel running threads, for server shutdown."""
        tasks = [rt.task for rt in self._runtime.values() if rt.task and not rt.task.done()]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(BaseException):
                await task


__all__ = [
    "ThreadError",
    "ThreadService",
    "ThreadSettings",
    "ThreadStatus",
    "describe_tool_call",
    "looks_like_thread_id",
]
