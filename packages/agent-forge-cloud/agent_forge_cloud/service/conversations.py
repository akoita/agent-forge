"""Hosted conversations: several turns in one folder, with a person's approvals (RFC 014).

Each turn is an ordinary core run with a session, a warm sandbox and the shared
access gate. This module adds what belongs to the service: ownership, limits,
and an answer that arrives over HTTP.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import shutil
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from fastapi import HTTPException

from agent_forge.agent.access import AccessAnswer, access_gate
from agent_forge.agent.approvals import UNREADABLE_COMMAND_CATEGORY
from agent_forge.agent.budget import CancellationToken
from agent_forge.agent.cut_turn import begin_turn, close_turn
from agent_forge.agent.journal import RunJournal
from agent_forge.agent.models import AgentConfig, RunState
from agent_forge.agent.permission_levels import (
    REVIEW_STEP_CATEGORY,
    WORKSPACE_REVERSIBLE_CATEGORIES,
)
from agent_forge.agent.receipt import run_receipt
from agent_forge.agent.runner import run_agent_task
from agent_forge.agent.session import DevSession, SessionStore
from agent_forge.llm.factory import create_provider
from agent_forge.observability.cost import build_pricing_overrides
from agent_forge.orchestration.queue import Task
from agent_forge.sandbox.factory import create_sandbox
from agent_forge.sandbox.warm import WarmSandbox
from agent_forge.tools import create_default_registry
from agent_forge.workspace_history.store import CheckpointStore
from agent_forge_cloud.service.conversation_models import (
    ApprovalAnswer,
    Conversation,
    ConversationDiff,
    ConversationRequest,
    ConversationTurn,
    PendingApproval,
)
from agent_forge_cloud.service.models import RunError, RunReceipt, RunRequest, TaskRef
from agent_forge_cloud.service.run_record import HostedRunRecord

if TYPE_CHECKING:
    from agent_forge.agent.approvals import ApprovalRequest
    from agent_forge.tools.base import ToolRegistry
    from agent_forge_cloud.service.app import HostedRunService
    from agent_forge_cloud.service.security import ServiceClientPolicy

_logger = logging.getLogger(__name__)

_METADATA_KEY = "hosted"

#: What a client may allow. All of it stays in the conversation's own folder and
#: sandbox. Anything else, such as the network or a push, is refused unasked.
ANSWERABLE_CATEGORIES = WORKSPACE_REVERSIBLE_CATEGORIES | {
    "git_reset_hard",
    "git_branch_delete",
    UNREADABLE_COMMAND_CATEGORY,
    REVIEW_STEP_CATEGORY,
}

#: Tools that act with the operator's own git account, outside the sandbox.
_OPERATOR_TOOLS = ("git_push", "create_pr")


def conversation_tools() -> ToolRegistry:
    """The tools of a hosted conversation: the default set without the operator's account."""
    tools = create_default_registry()
    for name in _OPERATOR_TOOLS:
        if tools.has(name):
            tools.unregister(name)
    return tools


@dataclass
class _Caller:
    """Who sent an HTTP request, as authentication found it."""

    client_id: str
    policy: ServiceClientPolicy
    origin: str | None = None
    user_agent: str | None = None


@dataclass
class _Pending:
    shown: PendingApproval
    answer: asyncio.Future[bool]


@dataclass
class _Live:
    """A conversation in memory. Everything but the running turn is on disk."""

    session: DevSession
    record: HostedRunRecord
    sandbox: WarmSandbox
    level: str
    base_checkpoint: str
    turns: list[ConversationTurn] = field(default_factory=list)
    pending: dict[str, _Pending] = field(default_factory=dict)
    token: CancellationToken | None = None
    task: asyncio.Task[None] | None = None
    #: How a turn that is stopped from outside ends.
    stop_status: str = "cancelled"

    @property
    def id(self) -> str:
        return self.session.id

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()


class ConversationService:
    """Conversations of one hosted service."""

    def __init__(self, service: HostedRunService) -> None:
        self._service = service
        root = service._service_root
        self._store = SessionStore(root / "conversations", journals=service._runs_dir)
        self._history_root = root / "conversation-history"
        self._live: dict[str, _Live] = {}
        #: Owner and start of each turn, for the daily limit. Outlives a deleted conversation.
        self._started: list[tuple[str, datetime]] = []

    # -- lifecycle ------------------------------------------------------------

    def load(self) -> None:
        """Read the stored conversations. A turn that was running is now interrupted."""
        for summary in self._store.list_sessions(limit=None):
            try:
                live = self._restore(self._store.load(summary.id))
            except (OSError, ValueError, KeyError) as exc:
                _logger.warning("conversation %s cannot be read: %s", summary.id, exc)
                continue
            self._live[live.id] = live
            for turn in live.turns:
                self._started.append((self._owner(live), datetime.fromisoformat(turn.started_at)))
                if turn.completed_at is None:
                    self._end_turn(live, turn, "interrupted")
            self._save(live)

    async def stop(self) -> None:
        """Interrupt running turns, refuse what waits, and stop every sandbox."""
        for live in list(self._live.values()):
            await self._stop_turn(live, "interrupted")
            await live.sandbox.close(reason="service stopped")

    def usage(self, client_id: str, now: datetime) -> tuple[int, int]:
        """Running turns and turns of the last 24 hours, for the client's run limits."""
        running = sum(
            live.running for live in self._live.values() if self._owner(live) == client_id
        )
        day = timedelta(days=1)
        self._started = [item for item in self._started if now - item[1] <= day]
        return running, sum(owner == client_id for owner, _ in self._started)

    # -- requests ---------------------------------------------------------------

    async def create(
        self, request: ConversationRequest, headers: dict[str, str], origin: str | None
    ) -> Conversation:
        """Fetch the source and open a conversation about it."""
        caller = self._authenticate(headers, origin)
        service = self._service
        # A conversation's source and profile pass the same checks as a run's.
        run_request = RunRequest(
            schema_version="agent-forge-run-request-v1",
            client=request.client,
            profile=request.profile,
            source=request.source,
            task=TaskRef(instruction="conversation", verify_command="true"),
        )
        service._authorize_submission(
            request=run_request,
            client_service_id=caller.client_id,
            client_policy=caller.policy,
            request_origin=origin,
            user_agent=caller.user_agent,
        )
        service._validate_request(run_request)
        run_request.client.service_id = caller.client_id
        opened = sum(self._owner(live) == caller.client_id for live in self._live.values())
        if opened >= caller.policy.max_conversations:
            self._refuse(caller, 429, "quota_exceeded", "client has reached the conversation limit")

        conversation_id = f"conv_{uuid.uuid4().hex}"
        profile = service._profile_registry.get(request.profile.id)
        folder = service._materialize_source(conversation_id, run_request)
        try:
            start = await asyncio.to_thread(
                self._checkpoints(conversation_id, folder).snapshot,
                conversation_id,
                turn=0,
                kind="turn",
            )
            assert start is not None  # noqa: S101 - only_if_changed is False
            session = DevSession(
                repo_path=str(folder),
                id=conversation_id,
                provider=(profile.llm_provider if profile else None)
                or service._config.agent.default_provider,
                model=(profile.llm_model if profile else None)
                or service._config.agent.default_model,
                profile_id=request.profile.id,
                approval_mode="prompt",
            )
            live = self._live_from(session, run_request, request.access_level, start.id)
            self._save(live)
        except BaseException:
            service._cleanup_ephemeral_workspace(folder)
            shutil.rmtree(self._history_root / conversation_id, ignore_errors=True)
            raise
        self._live[live.id] = live
        self._log("conversation.created", live, caller)
        return self._view(live)

    def get(
        self, conversation_id: str, headers: dict[str, str], origin: str | None
    ) -> Conversation:
        """The conversation's turns, spend and pending approvals."""
        live, _ = self._find(conversation_id, headers, origin)
        return self._view(live)

    def start_turn(
        self, conversation_id: str, message: str, headers: dict[str, str], origin: str | None
    ) -> ConversationTurn:
        """Send *message* to the agent. The turn runs on; read it with :meth:`get`."""
        live, caller = self._find(conversation_id, headers, origin)
        if live.running:
            raise HTTPException(status_code=409, detail="turn_running")
        self._service._enforce_quotas(
            caller.client_id,
            request=live.record.request,
            request_origin=origin,
            user_agent=caller.user_agent,
        )
        now = datetime.now(UTC)
        turn = ConversationTurn(
            turn=len(live.turns) + 1,
            run_id=f"run_{uuid.uuid4().hex[:16]}",
            status="running",
            message=message,
            started_at=now.isoformat(),
        )
        live.turns.append(turn)
        # Named before the run starts, so its steps are kept however the turn ends (ADR-071).
        begin_turn(live.session, message, run_id=turn.run_id)
        self._started.append((caller.client_id, now))
        self._save(live)
        live.stop_status = "cancelled"
        live.token = CancellationToken()
        live.task = asyncio.create_task(self._run_turn(live, turn, live.token))
        self._log("conversation.turn_started", live, caller, run_id=turn.run_id)
        return turn

    async def cancel_turn(
        self, conversation_id: str, number: int, headers: dict[str, str], origin: str | None
    ) -> ConversationTurn:
        """Stop a running turn and refuse what it waits for."""
        live, caller = self._find(conversation_id, headers, origin)
        turn = self._turn(live, number)
        if turn.completed_at is None:
            await self._stop_turn(live, "cancelled")
            self._log("conversation.turn_cancelled", live, caller, run_id=turn.run_id)
        return turn

    def answer(
        self,
        conversation_id: str,
        approval_id: str,
        answer: ApprovalAnswer,
        headers: dict[str, str],
        origin: str | None,
    ) -> PendingApproval:
        """Allow or deny one pending action, once, when the digest matches it."""
        live, caller = self._find(conversation_id, headers, origin)
        pending = live.pending.get(approval_id)
        if pending is None or pending.answer.done():
            raise HTTPException(status_code=409, detail="approval_not_pending")
        if not hmac.compare_digest(answer.digest.encode(), pending.shown.digest.encode()):
            self._log("conversation.approval_mismatch", live, caller, reason=pending.shown.digest)
            raise HTTPException(status_code=409, detail="digest_mismatch")
        # Taking it out and answering happen in one step on the event loop: single use.
        del live.pending[approval_id]
        self._log(
            f"conversation.approval_{answer.decision}",
            live,
            caller,
            run_id=self._turn(live, pending.shown.turn).run_id,
            reason=pending.shown.digest,
        )
        pending.answer.set_result(answer.decision == "allow")
        return pending.shown

    def receipt(
        self, conversation_id: str, number: int, headers: dict[str, str], origin: str | None
    ) -> RunReceipt:
        """What a finished turn changed, ran and cost."""
        live, _ = self._find(conversation_id, headers, origin)
        turn = self._turn(live, number)
        if turn.completed_at is None:
            raise HTTPException(status_code=409, detail="turn_running")
        receipt = self._receipt(live, turn)
        if receipt is None:
            raise HTTPException(status_code=409, detail="turn_never_started")
        return RunReceipt(run_id=turn.run_id, **receipt)

    async def diff(
        self, conversation_id: str, headers: dict[str, str], origin: str | None
    ) -> ConversationDiff:
        """The folder's changes since the conversation started."""
        live, _ = self._find(conversation_id, headers, origin)
        store = self._checkpoints(live.id, live.record.workspace_dir)
        patch = await asyncio.to_thread(store.patch_since, live.base_checkpoint)
        return ConversationDiff(conversation_id=live.id, patch=patch)

    async def delete(
        self, conversation_id: str, headers: dict[str, str], origin: str | None
    ) -> None:
        """End the conversation and delete its folder, history and journals."""
        live, caller = self._find(conversation_id, headers, origin)
        await self._stop_turn(live, "cancelled")
        self._live.pop(live.id, None)
        await live.sandbox.close(reason="conversation deleted")
        self._service._cleanup_ephemeral_workspace(live.record.workspace_dir)
        shutil.rmtree(self._history_root / live.id, ignore_errors=True)
        for turn in live.turns:
            shutil.rmtree(self._service._runs_dir / turn.run_id, ignore_errors=True)
        self._store.delete(live.id)
        self._log("conversation.deleted", live, caller)

    # -- one turn -----------------------------------------------------------------

    async def _run_turn(
        self, live: _Live, turn: ConversationTurn, token: CancellationToken
    ) -> None:
        service = self._service
        status, error = "failed", None
        try:
            profile = service._profile_registry.get(live.record.request.profile.id)
            live.record.error = None
            provider, api_key = service._resolve_provider_credentials(live.record, profile)
            agent = service._config.agent
            task = Task(
                id=turn.run_id,
                task_description=turn.message,
                repo_path=live.session.repo_path,
                config=AgentConfig(
                    model=live.session.model,
                    max_iterations=live.record.request.profile.max_iterations
                    or agent.max_iterations,
                    max_tokens_per_run=agent.max_tokens_per_run,
                    temperature=agent.temperature,
                ),
            )
            config = service._run_agent_config(task, profile, provider)
            config.approval_mode = "prompt"

            async def _ask(request: ApprovalRequest) -> AccessAnswer:
                return AccessAnswer(approved=await self._ask(live, turn, request))

            run = await run_agent_task(
                turn.message,
                live.session.repo_path,
                service._config,
                config,
                provider,
                api_key,
                run_id=turn.run_id,
                prompt_scope=profile.prompt_scope if profile else None,
                event_bus=service._event_bus,
                cancellation_token=token,
                approval_gate=access_gate(
                    _ask,
                    level=lambda: live.level,
                    work_dir=live.session.repo_path,
                    reversible=False,
                    categories=set(),
                    patterns=[],
                ),
                dev_session=live.session,
                warm_sandbox=live.sandbox,
                tools_factory=conversation_tools,
                sandbox_factory=create_sandbox,
                provider_factory=create_provider,
                journal_factory=lambda run_id: RunJournal(run_id, base_dir=service._runs_dir),
            )
            turn.reply = live.session.turns[-1].response if live.session.turns else ""
            if run.state == RunState.COMPLETED:
                status = "completed"
            else:
                error = str(run.error or f"the run ended as {run.state.value}")
        except asyncio.CancelledError:
            status = live.stop_status
        except Exception as exc:  # noqa: BLE001 - the client reads what went wrong in the turn
            _logger.warning("conversation turn %s failed: %s", turn.run_id, exc)
            error = str(exc)
        finally:
            if token.is_cancelled:
                status, error = live.stop_status, None
            self._refuse_pending(live)
            self._end_turn(live, turn, status, error)
            if live.id in self._live:
                self._save(live)

    async def _ask(self, live: _Live, turn: ConversationTurn, request: ApprovalRequest) -> bool:
        """Show *request* to the client and wait for its answer; silence refuses."""
        if not request.categories <= ANSWERABLE_CATEGORIES:
            self._log("conversation.approval_refused", live, reason=request.category)
            return False
        now = datetime.now(UTC)
        timeout = self._service._config.service.approval_timeout_seconds
        approval_id = f"appr_{uuid.uuid4().hex}"
        # A copy: the person must see, and the digest must cover, what was asked.
        arguments = json.loads(json.dumps(request.arguments, default=str))
        bound = json.dumps(
            [live.id, turn.run_id, approval_id, request.tool_name, request.category, arguments],
            sort_keys=True,
        )
        shown = PendingApproval(
            approval_id=approval_id,
            turn=turn.turn,
            tool=request.tool_name,
            arguments=arguments,
            category=request.category,
            reason=request.reason,
            rule=request.rule,
            digest=hashlib.sha256(bound.encode()).hexdigest(),
            requested_at=now.isoformat(),
            expires_at=(now + timedelta(seconds=timeout)).isoformat(),
        )
        pending = _Pending(shown, asyncio.get_running_loop().create_future())
        self._log("conversation.approval_requested", live, run_id=turn.run_id, reason=shown.digest)
        live.pending[approval_id] = pending
        try:
            return await asyncio.wait_for(pending.answer, timeout)
        except TimeoutError:
            self._log(
                "conversation.approval_expired", live, run_id=turn.run_id, reason=shown.digest
            )
            return False
        finally:
            live.pending.pop(approval_id, None)

    async def _stop_turn(self, live: _Live, status: str) -> None:
        task = live.task
        if task is None or task.done():
            return
        live.stop_status = status
        if live.token is not None:
            live.token.cancel(f"Turn {status}")
        self._refuse_pending(live)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        if live.turns[-1].completed_at is None:
            # Stopped before its first step, so the turn could not end itself.
            self._end_turn(live, live.turns[-1], status)
            self._save(live)

    def _refuse_pending(self, live: _Live) -> None:
        for pending in list(live.pending.values()):
            if not pending.answer.done():
                pending.answer.set_result(False)
        live.pending.clear()

    def _end_turn(
        self, live: _Live, turn: ConversationTurn, status: Any, error: str | None = None
    ) -> None:
        close_turn(live.session, journals=self._service._runs_dir)
        turn.status = status
        turn.completed_at = datetime.now(UTC).isoformat()
        if error:
            turn.error = live.record.error or RunError(
                code="sandbox_execution_failed", message=error, retryable=False
            )
        receipt = self._receipt(live, turn)
        turn.cost_usd = float(receipt["cost_usd"]) if receipt else 0.0

    # -- ownership and storage ------------------------------------------------------

    def _authenticate(self, headers: dict[str, str], origin: str | None) -> _Caller:
        user_agent = headers.get("user-agent")
        client_id, policy = self._service._authenticate_headers(
            headers, request_origin=origin, user_agent=user_agent
        )
        if client_id is None or policy is None or not policy.allow_conversations:
            self._service._deny(
                status_code=403,
                code="policy_denied",
                message=(
                    "conversations need service.auth_enabled and allow_conversations = true "
                    "for this client"
                ),
            )
        return _Caller(client_id, policy, origin, user_agent)

    def _find(
        self, conversation_id: str, headers: dict[str, str], origin: str | None
    ) -> tuple[_Live, _Caller]:
        caller = self._authenticate(headers, origin)
        live = self._live.get(conversation_id)
        if live is not None and self._owner(live) != caller.client_id:
            self._log("conversation.denied", live, caller, reason="another client's conversation")
            live = None
        if live is None:
            # The same answer for both, so a client cannot learn which ids exist.
            raise HTTPException(status_code=404, detail="unknown conversation")
        return live, caller

    def _turn(self, live: _Live, number: int) -> ConversationTurn:
        if not 1 <= number <= len(live.turns):
            raise HTTPException(status_code=404, detail="unknown turn")
        return live.turns[number - 1]

    @staticmethod
    def _owner(live: _Live) -> str:
        return live.record.owner_service_id or ""

    def _refuse(self, caller: _Caller, status_code: int, code: str, message: str) -> NoReturn:
        self._service._append_access_event(
            event="conversation.denied",
            client_service_id=caller.client_id,
            final_status="rejected",
            reason=message,
            request_origin=caller.origin,
            user_agent=caller.user_agent,
        )
        self._service._deny(status_code=status_code, code=code, message=message)

    def _log(
        self,
        event: str,
        live: _Live,
        caller: _Caller | None = None,
        *,
        run_id: str | None = None,
        reason: str | None = None,
    ) -> None:
        self._service._append_access_event(
            event=event,
            client_service_id=caller.client_id if caller else self._owner(live),
            run_id=run_id,
            request_id=live.id,
            profile_id=live.record.request.profile.id,
            reason=reason,
            request_origin=caller.origin if caller else None,
            user_agent=caller.user_agent if caller else None,
        )

    def _checkpoints(self, conversation_id: str, folder: Path) -> CheckpointStore:
        # Outside the folder, so code in the sandbox cannot rewrite the start.
        return CheckpointStore(folder, root=self._history_root / conversation_id)

    def _receipt(self, live: _Live, turn: ConversationTurn) -> dict[str, Any] | None:
        return run_receipt(
            turn.run_id,
            pricing_overrides=build_pricing_overrides(self._service._config),
            workspace_root=live.session.repo_path,
            base_dir=self._service._runs_dir,
        )

    def _live_from(
        self, session: DevSession, request: RunRequest, level: str, base_checkpoint: str
    ) -> _Live:
        return _Live(
            session=session,
            record=HostedRunRecord(
                run_id=session.id,
                request=request,
                workspace_dir=Path(session.repo_path),
                created_at=session.created_at,
                owner_service_id=request.client.service_id,
            ),
            sandbox=WarmSandbox(
                idle_timeout_seconds=self._service._config.service.conversation_idle_seconds,
                name=session.id,
            ),
            level=level,
            base_checkpoint=base_checkpoint,
        )

    def _save(self, live: _Live) -> None:
        live.session.metadata[_METADATA_KEY] = {
            "request": live.record.request.model_dump(mode="json"),
            "level": live.level,
            "base_checkpoint": live.base_checkpoint,
            "turns": [turn.model_dump(mode="json") for turn in live.turns],
        }
        self._store.save(live.session)

    def _restore(self, session: DevSession) -> _Live:
        saved = session.metadata[_METADATA_KEY]
        live = self._live_from(
            session,
            RunRequest.model_validate(saved["request"]),
            saved["level"],
            saved["base_checkpoint"],
        )
        live.turns = [ConversationTurn.model_validate(item) for item in saved["turns"]]
        return live

    def _view(self, live: _Live) -> Conversation:
        turns = [turn.model_copy() for turn in live.turns]
        if live.pending and turns:
            turns[-1].status = "waiting_for_approval"
        return Conversation(
            conversation_id=live.id,
            access_level=live.level,  # type: ignore[arg-type]
            profile=live.record.request.profile,
            created_at=live.session.created_at.isoformat(),
            turns=turns,
            pending_approvals=[pending.shown for pending in live.pending.values()],
            cost_usd=round(sum(turn.cost_usd for turn in turns), 6),
        )
