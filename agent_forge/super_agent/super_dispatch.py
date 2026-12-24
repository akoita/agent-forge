"""Background runner that lets Studio dispatch admitted Super-Agent tickets.

Routing a goal only plans and admits tickets. Workers run when the client asks
for a dispatch, which starts :meth:`SuperAgentDispatcher.run_until_idle` as a
background task. Studio polls ``GET /workspace/super/state`` and reads the
``dispatch`` block this runner serializes.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agent_forge.config import load_config
from agent_forge.orchestration.folder_lock import hold_folder
from agent_forge.orchestration.super_agent_store import load_super_ledger, resolve_ledger_dir

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.agent.approvals import ApprovalCallback
    from agent_forge.config import ForgeConfig
    from agent_forge.orchestration.events import Event

_logger = logging.getLogger(__name__)

DispatchResult = dict[str, list[str]]
"""Ticket ids grouped by outcome: ``ready_for_review``, ``integrated``, ``blocked``, ``failed``."""


EventSink = Callable[["Event"], Awaitable[None]]
"""Receives the worker and ticket events of one dispatch, for live progress."""

WORKER_EVENT_TYPES: tuple[str, ...] = (
    "worktree.created",
    "iteration.started",
    "tool.called",
    "tool.progress",
    "tool.completed",
    "super.ticket.dispatched",
    "super.ticket.updated",
    "super.ticket.verified",
    "super.ticket.failed",
    "token.usage",
)
"""Event types a dispatch forwards to its :data:`EventSink`."""


@dataclass(frozen=True)
class DispatchRequest:
    """What a Studio dispatch runs: the workspace and optional worker overrides.

    ``parent_input_id`` limits the dispatch to the tickets of one project input,
    which is how one Super-Agent thread runs without waiting for the others.
    """

    root: Path
    provider: str | None = None
    model: str | None = None
    #: The check command, or a callable read when each ticket is checked, so a
    #: command saved while threads run still applies to them.
    verify_command: str | Callable[[], str | None] | None = None
    parent_input_id: str | None = None
    event_sink: EventSink | None = None
    #: What the threads' sandboxes may reach: "off" or "registries"; None follows the config.
    network: str | None = None
    #: Asks the user about a thread's request to reach named hosts (ADR-055).
    #: Only that request reaches it; other prompted actions stay refused.
    host_approver: ApprovalCallback | None = None


def _command_text(command: str | Callable[[], str | None] | None) -> str:
    """The check command as text, reading a callable now."""
    return (command() if callable(command) else command) or ""


DispatchFn = Callable[[DispatchRequest], Awaitable[DispatchResult]]
"""Runs the ready tickets described by a :class:`DispatchRequest`."""


async def run_admitted_tickets(
    request: DispatchRequest, *, config: ForgeConfig | None = None
) -> DispatchResult:
    """Run every ready ticket in the workspace ledger with real subagent workers.

    The user reviews before anything merges, so verified tickets stop at
    ``ready_for_review`` instead of integrating automatically.

    Args:
        request: Workspace root plus optional provider, model, and verify command.
        config: Settings to use instead of the saved ones, such as a chat's
            command-line options. The request's own values still win.

    Returns:
        Ticket ids grouped by outcome.

    Raises:
        RuntimeError: Workers need an API key that is not set.
    """
    from agent_forge.agent.approvals import ApprovalGate
    from agent_forge.agent.permission_levels import WORKSPACE_REVERSIBLE_CATEGORIES
    from agent_forge.agent.session import SessionStore
    from agent_forge.orchestration.events import EventType
    from agent_forge.orchestration.super_agent_runtime import build_super_dispatcher
    from agent_forge.tools.sandbox_permission import HOST_ACCESS_CATEGORY

    cfg = config.model_copy(deep=True) if config is not None else load_config()
    if request.provider:
        cfg.agent.default_provider = request.provider
    if request.model:
        cfg.agent.default_model = request.model
    if request.network:
        cfg.super_agent = cfg.super_agent.model_copy(update={"thread_network": request.network})
    ledger, _dir = await asyncio.to_thread(load_super_ledger, request.root, config=cfg)
    source = request.verify_command
    fallback = cfg.super_agent.verify_command

    def verify() -> str:
        current = source() if callable(source) else source
        return (current or "").strip() or fallback

    gate: ApprovalGate | None = None
    if request.host_approver is not None:
        gate = ApprovalGate(
            mode=cfg.super_agent.approval_mode,
            callback=request.host_approver,
            callback_categories=frozenset({HOST_ACCESS_CATEGORY}),
            # A thread deletes only in its own worktree, and its diff is reviewed (#754).
            allowed_categories=WORKSPACE_REVERSIBLE_CATEGORIES,
        )
    dispatcher, bus = build_super_dispatcher(
        request.root,
        ledger,
        cfg,
        approval_gate=gate,
        provider_override=request.provider,
        verify_command=verify,
        auto_integrate=False,
        session_store=SessionStore(),
    )
    if request.event_sink is not None:
        for event_type in WORKER_EVENT_TYPES:
            await bus.subscribe(EventType(event_type), request.event_sink)
    batch = await dispatcher.run_until_idle(parent_input_id=request.parent_input_id)
    return {
        "ready_for_review": list(batch.ready_for_review_ids),
        "integrated": list(batch.integrated_ids),
        "blocked": list(batch.blocked_ids),
        "failed": list(batch.failed_ids),
    }


@dataclass
class _DispatchRecord:
    request: DispatchRequest
    started_at: float
    finished_at: float | None = None
    error: str = ""
    result: DispatchResult | None = None


class SuperDispatchRunner:
    """Owns at most one background dispatch at a time for the Studio server."""

    def __init__(self, dispatch_fn: DispatchFn | None = None) -> None:
        self._dispatch_fn: DispatchFn = dispatch_fn or run_admitted_tickets
        self._task: asyncio.Task[None] | None = None
        self._record: _DispatchRecord | None = None

    @property
    def running(self) -> bool:
        """Whether a dispatch is in progress."""
        return self._task is not None and not self._task.done()

    def running_for(self, root: Path) -> bool:
        """Whether a dispatch is in progress for workspace *root*."""
        return self.running and self._record is not None and self._record.request.root == root

    def start(
        self,
        root: Path,
        *,
        provider: str | None = None,
        model: str | None = None,
        verify_command: str | None = None,
    ) -> None:
        """Start dispatching ready tickets for *root* in the background.

        Raises:
            RuntimeError: A dispatch is already running, here or in another program.
        """
        if self.running:
            msg = "Workers are already running. Wait for them to finish."
            raise RuntimeError(msg)
        request = DispatchRequest(
            root=root, provider=provider, model=model, verify_command=verify_command
        )
        hold = hold_folder(resolve_ledger_dir(root))
        record = _DispatchRecord(request=request, started_at=time.time())
        self._record = record
        self._task = asyncio.create_task(self._run(record))
        self._task.add_done_callback(lambda _done: hold.release())

    async def _run(self, record: _DispatchRecord) -> None:
        try:
            record.result = await self._dispatch_fn(record.request)
        except asyncio.CancelledError:
            record.error = "Dispatch was cancelled."
            raise
        except Exception as exc:  # noqa: BLE001 — any worker failure is reported to Studio
            _logger.warning("Super-Agent dispatch failed: %s", exc)
            record.error = str(exc) or exc.__class__.__name__
        finally:
            record.finished_at = time.time()

    async def aclose(self) -> None:
        """Cancel a running dispatch, for server shutdown."""
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def snapshot(self, root: Path) -> dict[str, Any]:
        """Serialize the latest dispatch for workspace *root* as a JSON-safe dict."""
        record = self._record
        if record is None or record.request.root != root:
            return {"running": False}
        return {
            "running": self.running,
            "provider": record.request.provider or "",
            "model": record.request.model or "",
            "verify_command": _command_text(record.request.verify_command),
            "started_at": record.started_at,
            "finished_at": record.finished_at,
            "error": record.error,
            "result": record.result,
        }


__all__ = [
    "WORKER_EVENT_TYPES",
    "DispatchFn",
    "DispatchRequest",
    "DispatchResult",
    "EventSink",
    "SuperDispatchRunner",
    "run_admitted_tickets",
]
