"""Approvals that can wait: pause a run at an action and take the answer later (ADR-081).

A :class:`WaitingGate` asks nobody while the run works. It saves the action, pauses
the run and lets the program end. Later, maybe in another process, the run resumes
with an :class:`ApprovalAnswer` and goes through the same checks again.

Rules, all fail closed:

- An answer names the digest of the action that was shown. The digest is computed
  again from the call about to run, so a changed action is a new question.
- An answer works once. A marker file, created exclusively, is written before the action.
- An approval expires. A refusal is accepted at any time.
- An answer replaces only the person. Hooks, ``deny`` and read-only modes still refuse.
- If the program ended after the approval was used and before a result was saved, the
  action is not repeated: the model is told that its outcome is unknown.
- Only a call of the run itself can wait. Calls inside a subagent or a Code Mode
  script are refused, because their parent call could not continue halfway.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from agent_forge.agent import persistence
from agent_forge.agent.approvals import ApprovalDecision, ApprovalGate, ApprovalRequest
from agent_forge.agent.loop_journal import _emit, _transition_and_journal
from agent_forge.agent.models import RunState
from agent_forge.orchestration.events import EventBus, EventType
from agent_forge.visible_text import one_line, visible_text

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from agent_forge.agent.journal import RunJournal
    from agent_forge.agent.models import AgentRun

RECORD_VERSION = 1
RECORD_FILENAME = "waiting-approval.json"
DEFAULT_LIFETIME = timedelta(hours=24)

_RUN_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_OUTCOME_UNKNOWN = (
    "This action was approved earlier, and the program ended before its result was saved. "
    "It may have run. It was not repeated. Check what happened before you ask for it again."
)


class WaitingApprovalError(ValueError):
    """The run cannot be resumed, or the answer does not fit what the run waits for."""


@dataclass(frozen=True)
class WaitingApproval:
    """An action a paused run waits to do.

    Attributes:
        run_id: The paused run.
        tool_name: The tool it wants to call.
        arguments: The exact arguments, after any hook changed them.
        category: The kind of action.
        reason: Why it needs a person.
        rule: The policy rule that matched.
        private_details: Private details in the text that would be sent out.
        digest: Names exactly this action and this question. Send it back with the answer.
        asked_at: When the run paused, in ISO 8601.
        expires_at: When an approval is no longer accepted, in ISO 8601.
    """

    run_id: str
    tool_name: str
    arguments: dict[str, Any]
    category: str
    reason: str
    rule: str
    private_details: tuple[str, ...]
    digest: str
    asked_at: str
    expires_at: str

    @property
    def expired(self) -> bool:
        """Whether it is too late to approve."""
        return datetime.now(UTC) >= datetime.fromisoformat(self.expires_at)

    def describe(self) -> str:
        """The whole action as plain text, with hidden characters made visible."""
        lines = [f"Tool: {one_line(self.tool_name)}", f"Why: {one_line(self.reason)}"]
        for name, value in self.arguments.items():
            text = value if isinstance(value, str) else json.dumps(value, default=str)
            shown = visible_text(text).replace("\n", "\n  | ")
            lines.append(f"{one_line(name)}: {shown}")
        lines += [f"Private: {one_line(detail)}" for detail in self.private_details]
        lines.append(f"Approve before: {self.expires_at}")
        return "\n".join(lines)


@dataclass(frozen=True)
class ApprovalAnswer:
    """A person's answer to a :class:`WaitingApproval`.

    Attributes:
        approved: ``True`` to allow the action, ``False`` to refuse it.
        digest: The digest of the action the person was shown.
        answered_by: Who answered, for the record. Your app must have checked it.
        note: What to tell the agent about a refusal.
    """

    approved: bool
    digest: str
    answered_by: str
    note: str = ""

    def __post_init__(self) -> None:
        """Refuse an answer that only looks like a yes, such as the text ``"false"``."""
        if not isinstance(self.approved, bool):
            msg = "approved must be True or False"
            raise TypeError(msg)
        if not isinstance(self.answered_by, str) or not self.answered_by.strip():
            msg = "answered_by must say who answered"
            raise ValueError(msg)


@dataclass(frozen=True)
class WaitingRecord:
    """What is saved beside the run: the question, its call and the caller's own notes."""

    approval: WaitingApproval
    call_key: str
    nonce: str
    context: dict[str, Any] = field(default_factory=dict)
    version: int = RECORD_VERSION


class ApprovalNeededError(Exception):
    """Raised inside the loop to pause the run at a call that needs a person."""

    def __init__(self, approval: WaitingApproval) -> None:
        """Keep what the run waits for."""
        super().__init__(f"Waiting for approval of '{approval.tool_name}'")
        self.approval = approval


@dataclass(frozen=True)
class _Call:
    """The run's own tool call that is being judged now."""

    run: AgentRun
    key: str
    tool: object
    journal: RunJournal


_judged_call: ContextVar[_Call | None] = ContextVar("agent_forge_judged_call", default=None)


@contextmanager
def judging_call(run: AgentRun, key: str, tool: object, journal: RunJournal) -> Iterator[None]:
    """Mark the call that the loop is judging, the only kind that can wait."""
    token = _judged_call.set(_Call(run, key, tool, journal))
    try:
        yield
    finally:
        _judged_call.reset(token)


def _run_dir(run_id: str) -> Path:
    if not isinstance(run_id, str) or not _RUN_ID_RE.fullmatch(run_id):
        msg = "That is not a run id."
        raise WaitingApprovalError(msg)
    return persistence._default_runs_dir() / run_id


def _marker(run_id: str, digest: str) -> Path:
    return _run_dir(run_id) / f"approval-{digest}.used"


def _digest(run: AgentRun, call_key: str, nonce: str, request: ApprovalRequest, tool: Any) -> str:
    """SHA-256 of everything that makes this action what it is."""
    shape = {
        "version": RECORD_VERSION,
        "run": run.id,
        "folder": run.repo_path,
        "call": call_key,
        "nonce": nonce,
        "tool": request.tool_name,
        # A tool that changed since the question is another tool.
        "tool_description": getattr(tool, "description", ""),
        "tool_parameters": getattr(tool, "parameters", {}),
        "arguments": request.arguments,
        "categories": sorted(request.categories),
        "reason": request.reason,
    }
    text = json.dumps(shape, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def read_record(run_id: str) -> WaitingRecord | None:
    """The last question *run_id* paused on, answered or not.

    Raises:
        WaitingApprovalError: The record cannot be read by this version.
    """
    path = _run_dir(run_id) / RECORD_FILENAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        msg = f"The saved approval of run '{run_id}' cannot be read."
        raise WaitingApprovalError(msg) from exc
    if not isinstance(data, dict) or data.get("version") != RECORD_VERSION:
        msg = f"The saved approval of run '{run_id}' comes from another version of Agent Forge."
        raise WaitingApprovalError(msg)
    try:
        saved = dict(data["approval"])
        saved["private_details"] = tuple(saved["private_details"])
        return WaitingRecord(**{**data, "approval": WaitingApproval(**saved)})
    except (KeyError, TypeError, ValueError) as exc:
        msg = f"The saved approval of run '{run_id}' is incomplete."
        raise WaitingApprovalError(msg) from exc


def used_answer(record: WaitingRecord) -> dict[str, Any] | None:
    """The answer already used for *record*, or ``None`` when it is still open."""
    path = _marker(record.approval.run_id, record.approval.digest)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        # Cut off while it was written: the answer counts as used, as an approval.
        return {"approved": True}
    return data if isinstance(data, dict) else {"approved": True}


def waiting_approval(run_id: str) -> WaitingApproval | None:
    """What the paused run *run_id* waits for, or ``None`` when it waits for no answer.

    Raises:
        WaitingApprovalError: *run_id* is not a run id, or its record cannot be read.
    """
    record = read_record(run_id)
    if record is None or used_answer(record) is not None:
        return None
    try:
        meta = json.loads((_run_dir(run_id) / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    open_states = (RunState.PAUSED.value, RunState.RUNNING.value)
    return record.approval if meta.get("state") in open_states else None


def check_answer(record: WaitingRecord, answer: ApprovalAnswer) -> None:
    """Refuse *answer* unless it fits *record*, is the first one and is in time.

    Raises:
        WaitingApprovalError: It does not.
    """
    if not hmac.compare_digest(
        answer.digest.encode("utf-8", "replace"), record.approval.digest.encode()
    ):
        msg = "This answer is for another action. Show the person the current one and ask again."
        raise WaitingApprovalError(msg)
    if used_answer(record) is not None:
        msg = "This action was already answered. An answer works once."
        raise WaitingApprovalError(msg)
    if answer.approved and record.approval.expired:
        msg = (
            f"This approval expired at {record.approval.expires_at}. "
            "Resume the run without an answer to ask again."
        )
        raise WaitingApprovalError(msg)


def _use(record: WaitingRecord, answer: ApprovalAnswer, journal: RunJournal, step: int) -> None:
    """Mark *answer* as used, on disk, before the action can run."""
    check_answer(record, answer)
    entry = {
        "digest": record.approval.digest,
        "tool_name": record.approval.tool_name,
        "approved": answer.approved,
        "answered_by": answer.answered_by,
        "note": answer.note,
        "answered_at": datetime.now(UTC).isoformat(),
    }
    path = _marker(record.approval.run_id, record.approval.digest)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        msg = "This action was already answered. An answer works once."
        raise WaitingApprovalError(msg) from exc
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    _sync_folder(path.parent)
    journal.append("approval_answered", entry, iteration=step)


def _sync_folder(folder: Path) -> None:
    """Make a new file's name survive a power cut, where the system allows it."""
    if os.name == "nt":  # pragma: no cover - folders cannot be synced there
        return
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class WaitingGate(ApprovalGate):
    """An approval gate whose person answers later, after the program may have ended."""

    def __init__(
        self,
        run_id: str,
        *,
        mode: str = "prompt",
        lifetime: timedelta = DEFAULT_LIFETIME,
        context: dict[str, Any] | None = None,
        record: WaitingRecord | None = None,
        answer: ApprovalAnswer | None = None,
    ) -> None:
        """Create the gate of one run.

        Args:
            run_id: The run whose calls can wait.
            mode: ``auto``, ``prompt`` or ``deny``, as for any gate.
            lifetime: How long an approval is accepted after the question.
            context: The caller's own notes, saved with each question.
            record: The question the run paused on, when it resumes.
            answer: The answer to *record*.
        """
        super().__init__(mode=mode, callback=self._ask)
        self.run_id = run_id
        self._lifetime = lifetime
        self._context = dict(context or {})
        self._record = record
        self._answer = answer
        #: What the run waits for now.
        self.waiting: WaitingApproval | None = None

    def _own_call(self) -> _Call | None:
        call = _judged_call.get()
        return call if call is not None and call.run.id == self.run_id else None

    def can_ask(self, category: str) -> bool:
        """Only a call of the run itself can wait for a person."""
        return self._own_call() is not None and super().can_ask(category)

    async def evaluate(
        self, tool_name: str, arguments: dict[str, Any], *, tool: Any = None
    ) -> tuple[ApprovalRequest | None, ApprovalDecision | None]:
        """Evaluate a call, unless an earlier process already used its answer."""
        call, record = self._own_call(), self._record
        if call is not None and record is not None and record.call_key == call.key:
            used = used_answer(record)
            if used is not None:
                shown = record.approval
                request = ApprovalRequest(
                    tool_name=tool_name,
                    arguments=arguments,
                    category=shown.category,
                    reason=shown.reason,
                )
                if used.get("approved") is False:
                    return request, _refusal(str(used.get("note") or ""))
                return request, ApprovalDecision(
                    approved=False, decided_by="policy:outcome_unknown", reason=_OUTCOME_UNKNOWN
                )
        return await super().evaluate(tool_name, arguments, tool=tool)

    async def decide(self, request: ApprovalRequest, *, tool: Any = None) -> ApprovalDecision:
        """Decide by a rule, by the saved answer, or pause the run to ask."""
        decision = self.settled(request, tool=tool)
        if decision is not None:
            return decision
        if await self._ask(request):
            return ApprovalDecision(approved=True, decided_by="human")
        return _refusal(self._answer.note if self._answer is not None else "")

    async def _ask(self, request: ApprovalRequest) -> bool:
        call = self._own_call()
        if call is None:
            return False
        record, answer = self._record, self._answer
        if record is not None and answer is not None and record.call_key == call.key:
            digest = _digest(call.run, call.key, record.nonce, request, call.tool)
            too_late = answer.approved and record.approval.expired
            if hmac.compare_digest(digest, record.approval.digest) and not too_late:
                _use(record, answer, call.journal, call.run.iterations)
                return answer.approved
        self.waiting = self._save(call, request)
        raise ApprovalNeededError(self.waiting)

    def _save(self, call: _Call, request: ApprovalRequest) -> WaitingApproval:
        nonce = secrets.token_hex(16)
        now = datetime.now(UTC)
        approval = WaitingApproval(
            run_id=call.run.id,
            tool_name=request.tool_name,
            arguments=json.loads(json.dumps(request.arguments, default=str)),
            category=request.category,
            reason=request.reason,
            rule=request.rule,
            private_details=tuple(
                detail.label if detail.is_secret else f"{detail.label}: {detail.text}"
                for detail in request.private_details
            ),
            digest=_digest(call.run, call.key, nonce, request, call.tool),
            asked_at=now.isoformat(),
            expires_at=(now + self._lifetime).isoformat(),
        )
        record = WaitingRecord(approval, call.key, nonce, self._context)
        folder = _run_dir(call.run.id)
        persistence.make_private(folder)
        persistence._atomic_write_text(
            folder / RECORD_FILENAME, json.dumps(asdict(record), indent=2) + "\n"
        )
        return approval


def _refusal(note: str) -> ApprovalDecision:
    reason = "Denied by operator." + (f" {note.strip()}" if note.strip() else "")
    return ApprovalDecision(approved=False, decided_by="human", reason=reason)


async def pause_for_approval(
    run: AgentRun,
    needed: ApprovalNeededError,
    journal: RunJournal,
    event_bus: EventBus | None,
    lifecycle_bus: EventBus | None,
    *,
    spent_usd: float,
) -> None:
    """Pause *run* at the call that needs a person, and say so."""
    approval = needed.approval
    shown = {
        "tool_name": approval.tool_name,
        "category": approval.category,
        "reason": approval.reason,
        "digest": approval.digest,
        "expires_at": approval.expires_at,
        "iteration": run.iterations,
    }
    journal.append("approval_waiting", shown, iteration=run.iterations)
    reason = str(needed)
    _transition_and_journal(run, RunState.PAUSED, journal, reason=reason)
    run.error = reason
    run.earlier_cost_usd = spent_usd
    await _emit(event_bus, EventType.APPROVAL_REQUESTED, run.id, {**shown, "waiting": True})
    await _emit(
        lifecycle_bus,
        EventType.RUN_PAUSED,
        run.id,
        {"iteration": run.iterations, "reason": reason},
    )


_active_runs: set[str] = set()
_active_guard = threading.Lock()


@contextmanager
def only_runner(run_id: str) -> Iterator[None]:
    """Let one program, and one task in it, work on *run_id* at a time.

    Raises:
        WaitingApprovalError: The run is being worked on.
    """
    from agent_forge.orchestration.folder_lock import FolderBusyError, hold_folder

    folder = _run_dir(run_id)
    busy = f"Run '{run_id}' is working now."
    with _active_guard:
        if run_id in _active_runs:
            raise WaitingApprovalError(busy)
        _active_runs.add(run_id)
    try:
        try:
            persistence.make_private(folder)
            hold = hold_folder(folder)
        except FolderBusyError as exc:
            raise WaitingApprovalError(busy) from exc
        try:
            yield
        finally:
            hold.release()
    finally:
        with _active_guard:
            _active_runs.discard(run_id)


def load_waiting_run(run_id: str, journal: RunJournal) -> tuple[AgentRun, WaitingRecord]:
    """Load a run that stopped for an approval, with what its journal adds.

    Raises:
        WaitingApprovalError: There is no such run, it never waited, or it has ended.
    """
    from agent_forge.agent.journal import reconcile_run_from_journal

    folder = _run_dir(run_id)
    record = read_record(run_id)
    if record is None or not (folder / "run.json").is_file():
        msg = f"Run '{run_id}' is not waiting for an approval."
        raise WaitingApprovalError(msg)
    run = persistence.load_run(run_id)
    if journal.path.exists():
        reconcile_run_from_journal(run, journal.path)
    if run.state not in (RunState.PAUSED, RunState.RUNNING):
        msg = f"Run '{run_id}' has ended as '{run.state.value}'."
        raise WaitingApprovalError(msg)
    return run, record


__all__ = [
    "DEFAULT_LIFETIME",
    "ApprovalAnswer",
    "ApprovalNeededError",
    "WaitingApproval",
    "WaitingApprovalError",
    "WaitingGate",
    "WaitingRecord",
    "check_answer",
    "judging_call",
    "load_waiting_run",
    "only_runner",
    "pause_for_approval",
    "read_record",
    "waiting_approval",
]
