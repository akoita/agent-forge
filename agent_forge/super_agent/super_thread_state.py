"""Super-Agent thread state, wording and helpers shared by the thread service and its mixins."""

from __future__ import annotations

import logging
import re
import subprocess
import time
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.agent.open_calls import describe_tool_call as describe_tool_call
from agent_forge.agent.open_calls import shorten
from agent_forge.agent.original_tests import PASSED, OriginalTests
from agent_forge.agent.tool_progress import describe_progress, format_duration
from agent_forge.error_catalog import strip_cli_advice
from agent_forge.host_git import safe_git_argv
from agent_forge.orchestration.super_agent import (
    TicketKind,
    TicketState,
)
from agent_forge.orchestration.super_agent_work import (
    ORIGINAL_TESTS_KEY,
    check_timed_out,
    is_unverified,
)
from agent_forge.orchestration.worktree import WorktreeManager
from agent_forge.private_text import without_secrets

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from agent_forge.agent.frozen_spec import FrozenSpec
    from agent_forge.agent.session import SessionStore
    from agent_forge.config import ForgeConfig
    from agent_forge.connections.github_sign_in import SignInOffer
    from agent_forge.git_freshness import BranchFreshness
    from agent_forge.orchestration.super_agent import Ticket, TicketLedger
    from agent_forge.super_agent.super_dispatch import DispatchFn
    from agent_forge.super_agent.thread_pr_text import PullRequestText

    #: Opens a pull request for a branch and returns its URL. Tests pass a fake.
    PullRequestOpener = Callable[..., Awaitable[str]]

_logger = logging.getLogger(__name__)
_short = shorten


ThreadStatus = Literal[
    "queued",
    "running",
    "checking",
    "needs_you",
    "ready",
    "answered",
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
#: States that a thread passes through while its run is on, or about to start.
_LIVE_STATES = _QUEUED_STATES | {TicketState.DISPATCHED, TicketState.VERIFYING}
#: States a live thread leaves by itself: a ready one may still merge on its own.
_UNSETTLED_STATES = _LIVE_STATES | {TicketState.READY_FOR_REVIEW}
_NOT_STARTED_DETAIL = "Not running. Choose Let it run to start it."
#: Ticket metadata: the Super-Agent chat that started the thread (#741).
CHAT_ID_KEY = "chat_id"
#: Thread kinds whose result is an answer, never a change to land.
ANSWER_KINDS = frozenset({TicketKind.RESEARCH, TicketKind.REVIEW, TicketKind.INVESTIGATE})
#: Ticket metadata: the branch a re-run replaces, deleted once the re-run commits its own.
REPLACED_BRANCH_KEY = "replaced_branch"
#: Ticket metadata: the thread waits for running threads to free the token budget.
_BUDGET_WAIT_KEY = "waits_for_budget"
_BUDGET_WAIT_DETAIL = (
    "Waits for a running thread to finish, then starts on its own. Let it run starts it now."
)
_NO_CHANGE_DETAIL = "Nothing to change: the work was already done."
_RESOLVE_NOTE = (
    "The user's files changed the same lines as your work, so your change could not be "
    "applied. Your worktree now has the user's current version merged into {files}, with "
    "conflict markers where the lines clash: the 'your files' side is the user's version and "
    "the 'thread' side is yours. A file you added or removed that the user also changed holds "
    "the user's version; your version is in the previous commit. Resolve every clash so both "
    "changes are kept, remove all conflict markers, make sure the code still works, and commit."
)


def _host_run_text(files: list[str]) -> str:
    """Why a change that holds *files* does not land by itself."""
    more = f" and {len(files) - 3} more" if len(files) > 3 else ""
    return (
        f"it changes {', '.join(files[:3])}{more}. Your editor or Agent Forge can run what is "
        "there on your computer, so read it before you merge or apply"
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
    "pull request on. Apply its change to your files, or make the folder a git repository."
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
_SLOW_STEP_S = 10.0
"""A step without its own progress says how long it has run from here on."""
_THREAD_SOURCE_TAG = "super_thread"
_STALE_DETAIL = "Stopped when Agent Forge closed. Send it a message to continue."


class ThreadError(Exception):
    """A thread action the current state does not allow, with a user-facing reason."""

    def __init__(self, message: str, *, status_code: int = 409) -> None:
        super().__init__(message)
        self.status_code = status_code


class ThreadSignInError(ThreadError):
    """A pull request waits for the user to sign in to GitHub in one of the offered ways."""

    def __init__(self, message: str, offer: SignInOffer) -> None:
        super().__init__(message)
        self.offer = offer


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
    #: When the current step began, and its latest ``tool.progress`` with the time it came.
    step_since: float | None = None
    progress: dict[str, Any] | None = None
    progress_at: float = 0.0
    steps: int = 0
    pending_notes: list[str] = field(default_factory=list)
    #: A message for this thread came from a run that had read outside text.
    notes_outside: bool = False
    #: The folder's network setting when the run started.
    run_network: str = "off"
    error: str = ""
    provider: str | None = None
    model: str | None = None
    #: Why the last merge did not happen, or a note about the merge, shown on the thread.
    integration: dict[str, Any] | None = None
    # What the user wrote for the pull request, and the commit it describes.
    pr_text: tuple[Any, PullRequestText] | None = None
    #: The finished run is merging into the current branch right now.
    merging: bool = False
    #: Clashes the thread resolved on its own since its work last reached the user's files.
    auto_resolves: int = 0
    #: The thread waited for budget and is about to launch.
    starting: bool = False
    #: Its run ended and what follows is being decided: a queued message, or landing.
    settling: bool = False
    usage_by_run: dict[str, tuple[int, float]] = field(default_factory=dict)
    #: The worker's open request to reach named hosts, shown for the user to answer (ADR-055).
    host_request: dict[str, Any] | None = None
    #: Resolved with the user's answer to :attr:`host_request`.
    host_answer: asyncio.Future[bool] | None = None
    #: Hosts the user allowed, and those they declined, since this attempt started.
    allowed_hosts: list[str] = field(default_factory=list)
    declined_hosts: list[str] = field(default_factory=list)
    #: A host request of this attempt was declined, or nobody answered it in time.
    host_refused: bool = False

    def started_with(self, network: str) -> str:
        """Keep the network setting this run starts with, and return it."""
        self.run_network = network
        return network

    @property
    def can_reach_hosts(self) -> bool:
        """Whether this run started with a network or the user allowed it hosts."""
        return self.run_network != "off" or bool(self.allowed_hosts)

    @property
    def live(self) -> bool:
        """Whether this thread runs, merges, settles or is about to run in this server."""
        running = self.task is not None and not self.task.done()
        return running or self.merging or self.starting or self.settling

    @property
    def tokens(self) -> int:
        return sum(tokens for tokens, _cost in self.usage_by_run.values())

    @property
    def cost_usd(self) -> float:
        return sum(cost for _tokens, cost in self.usage_by_run.values())

    def begin_step(self, text: str) -> None:
        """Make *text* the current step, timed from now."""
        self.current_step = text
        self.step_since = time.time() if text else None
        self.progress = None

    def note_progress(self, kind: str, data: dict[str, Any]) -> bool:
        """Keep a running command's progress until it ends; ``True`` for a progress event."""
        if kind == "tool.completed":
            self.progress = None
        if kind != "tool.progress":
            return False
        self.progress, self.progress_at = dict(data), time.time()
        return True

    def step_progress(self) -> str:
        """How long the current step has run and whether it still moves, in words."""
        if not self.current_step or self.step_since is None:
            return ""
        if self.progress is not None:
            return describe_progress(self.progress, age_seconds=time.time() - self.progress_at)
        elapsed = time.time() - self.step_since
        return f"Running for {format_duration(elapsed)}." if elapsed >= _SLOW_STEP_S else ""

    @property
    def step_output(self) -> str:
        """The last lines the current command printed."""
        return str((self.progress or {}).get("output_tail") or "")

    def drop_unsent_notes(self) -> str:
        """Forget the queued messages of a stopped thread, and say what they were."""
        text, self.pending_notes = "\n".join(self.pending_notes), []
        return f"Not sent: the thread stopped after refused actions. Send it again:\n{text}"

    def new_attempt(self) -> None:
        """Forget what the last attempt was allowed: its sandbox is gone."""
        self.allowed_hosts, self.declined_hosts = [], []
        self.host_refused = False

    def add(self, kind: Literal["step", "state", "error", "blocked"], text: str) -> None:
        if kind in ("error", "blocked"):
            text = without_secrets(text)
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


OnReady = Literal["ask", "apply", "merge", "pull_request"]
_ON_READY_VALUES: tuple[str, ...] = ("ask", "apply", "merge", "pull_request")
_SETTINGS_FILE = "studio-thread-settings.json"


@dataclass(frozen=True)
class ThreadSettings:
    """Per-workspace defaults for threads, set from Studio and kept across restarts."""

    verify_command: str | None = None
    provider: str | None = None
    model: str | None = None
    #: What to do with a thread's committed branch; None follows the config.
    on_ready: str | None = None
    #: Whether the Super-Agent may propose swarms here; None follows the config.
    swarms: bool | None = None
    #: What threads' sandboxes may reach: "off" or "registries"; None follows the config.
    network: str | None = None


def _git_out(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        safe_git_argv(root, *args),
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


def _ready_text(ticket: Ticket) -> str:
    """What a finished thread holds: an answer, or a committed change and its check."""
    if ticket.kind in ANSWER_KINDS:
        return "Answered: read its answer. Nothing was changed."
    if check_timed_out(ticket):
        return "Done, unchecked: its check did not finish in time."
    if is_unverified(ticket):
        return "Done, unchecked: no check command is set."
    compared = OriginalTests.from_record(ticket.metadata.get(ORIGINAL_TESTS_KEY) or None)
    if compared is not None and compared.status != PASSED:
        return f"Done, checks passed. Original tests: {compared.summary()}"
    return "Done, checks passed."


def _outcome_text(ticket: Ticket) -> str:
    status = _STATUS_BY_STATE.get(ticket.state, "queued")
    if status == "ready":
        return _ready_text(ticket)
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


class _ThreadServiceState:
    """State the thread service's mixins share (see ``ThreadService.__init__``)."""

    _dispatch_fn: DispatchFn
    _config_loader: Callable[[], ForgeConfig]
    _session_store: SessionStore | None
    _open_pr: PullRequestOpener
    _pr_state: Callable[[str], Awaitable[dict[str, str]]]
    _folder_cache: dict[str, tuple[float, dict[str, Any]]]
    _last_root: Path | None
    _runtime: dict[str, _ThreadRuntime]
    _settings: dict[str, ThreadSettings]
    _changed: asyncio.Event
    _lock: asyncio.Lock
    _integrate_lock: asyncio.Lock
    _slots: asyncio.Semaphore | None
    _recovery_checked: set[str]
    _retried: set[str]
    _remote_lock: asyncio.Lock
    _remote_checks: dict[str, tuple[float, BranchFreshness]]
    _accepted_old: dict[str, tuple[str, str]]
    _queued_here: set[str]

    if TYPE_CHECKING:

        def _config(self) -> ForgeConfig | None: ...

        def _worker_messages(self, ticket: Ticket) -> list[Any]: ...

        def _rt(self, ticket_id: str) -> _ThreadRuntime: ...

        def _summary(self, ticket: Ticket) -> dict[str, Any]: ...

        def _worker_messages(self, ticket: Ticket) -> list[Any]: ...

        @staticmethod
        def _is_thread(ticket: Ticket) -> bool: ...

        def _load(self, root: Path) -> TicketLedger: ...

        def _get(self, ledger: TicketLedger, ticket_id: str) -> Ticket: ...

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
        ) -> dict[str, Any]: ...

        async def _starting_point(
            self, root: Path, kind: TicketKind, metadata: dict[str, Any] | None
        ) -> dict[str, Any] | None: ...

        def _launch(
            self,
            root: Path,
            ticket_id: str,
            input_id: str,
            provider: str | None,
            model: str | None,
        ) -> None: ...

        @staticmethod
        def _close_ticket_inbox(ledger: TicketLedger, ticket_id: str, note: str) -> None: ...

        async def _start_waiting(self, root: Path) -> None: ...

        def _is_queued_here(self, ticket: Ticket) -> bool: ...

        async def _release_held(self, root: Path) -> int: ...

        async def _drop_thread_branch(self, root: Path, branch: str) -> None: ...
