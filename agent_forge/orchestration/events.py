"""Event bus — in-process pub/sub for run lifecycle events.

Provides an async publish/subscribe mechanism for decoupled
communication between agent components per spec § 4.5.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Any

from agent_forge.observability import get_logger

logger = get_logger("event_bus")

# Type alias for event handler callbacks
EventHandler = Any  # Callable[[Event], Awaitable[None]]


class EventType(Enum):
    """Run lifecycle event types per spec § 4.5."""

    RUN_STARTED = "run.started"
    RUN_PAUSED = "run.paused"
    RUN_CANCELLED = "run.cancelled"
    RUN_COMPLETED = "run.completed"
    RUN_FAILED = "run.failed"
    ITERATION_STARTED = "iteration.started"
    ITERATION_COMPLETED = "iteration.completed"
    CHECKPOINT_SAVED = "checkpoint.saved"
    TOOL_CALLED = "tool.called"
    TOOL_COMPLETED = "tool.completed"
    TOOL_OUTPUT = "tool.output"
    #: How far a running tool call is, every few seconds; shown, never recorded.
    TOOL_PROGRESS = "tool.progress"
    PATCH_APPLIED = "patch.applied"
    APPROVAL_REQUESTED = "approval.requested"
    APPROVAL_DECIDED = "approval.decided"
    BUDGET_EXCEEDED = "budget.exceeded"
    TOKEN_USAGE = "token.usage"  # noqa: S105 — not a password
    ASSISTANT_DELTA = "assistant.delta"
    #: A progress note the model wrote between tool calls; shown, never recorded.
    ASSISTANT_PROGRESS = "assistant.progress"
    #: The model declined a request and the run moved to its refusal fallback.
    MODEL_FALLBACK = "model.fallback"
    #: A file that a program can run could not be moved out of the project; see ``text``.
    PROTECTED_FILES_STUCK = "protected_files.stuck"
    PLAN_UPDATED = "plan.updated"
    SUBAGENT_STARTED = "subagent.started"
    SUBAGENT_COMPLETED = "subagent.completed"
    WORKTREE_CREATED = "worktree.created"
    WORKTREE_CLEANED = "worktree.cleaned"
    WORKTREE_INTEGRATED = "worktree.integrated"
    WORKTREE_CONFLICT = "worktree.conflict"
    SUPER_INPUT_RECEIVED = "super.input.received"
    SUPER_TICKET_UPDATED = "super.ticket.updated"
    SUPER_INBOX_UPDATED = "super.inbox.updated"
    SUPER_TICKET_DISPATCHED = "super.ticket.dispatched"
    SUPER_TICKET_VERIFIED = "super.ticket.verified"
    SUPER_TICKET_INTEGRATED = "super.ticket.integrated"
    SUPER_TICKET_CONFLICT = "super.ticket.conflict"
    SUPER_TICKET_FAILED = "super.ticket.failed"
    SUPER_RUN_COMPLETED = "super.run.completed"
    SUPER_SWARM_UPDATED = "super.swarm.updated"


@dataclass
class Event:
    """A single lifecycle event."""

    type: EventType
    run_id: str
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))
    data: dict[str, Any] = field(default_factory=dict)


class EventBus:
    """In-process async pub/sub for run lifecycle events.

    Handlers are called sequentially in subscription order when an
    event is published.  Exceptions in handlers are logged but do
    not interrupt other handlers or the publisher.
    """

    def __init__(self) -> None:
        self._handlers: dict[EventType, list[tuple[str, EventHandler]]] = defaultdict(list)

    async def publish(self, event: Event) -> None:
        """Broadcast *event* to all subscribed handlers.

        Handler exceptions are logged and swallowed so they never
        propagate to the caller.
        """
        handlers = self._handlers.get(event.type, [])
        for sub_id, handler in handlers:
            try:
                await handler(event)
            except Exception:
                logger.exception(
                    "event_handler_error",
                    subscription_id=sub_id,
                    event_type=event.type.value,
                )

    async def subscribe(
        self,
        event_type: EventType,
        handler: EventHandler,
    ) -> str:
        """Register *handler* for *event_type*.

        Returns a subscription ID that can be passed to
        :meth:`unsubscribe` to remove the handler.
        """
        sub_id = str(uuid.uuid4())
        self._handlers[event_type].append((sub_id, handler))
        return sub_id

    async def unsubscribe(self, subscription_id: str) -> None:
        """Remove the handler identified by *subscription_id*.

        Silently does nothing if the subscription has already been
        removed or never existed.
        """
        for event_type, handler_list in self._handlers.items():
            self._handlers[event_type] = [
                (sid, h) for sid, h in handler_list if sid != subscription_id
            ]
