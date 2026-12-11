"""Journal and event helpers shared by the ReAct loop and tool execution."""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from agent_forge.agent.models import AgentRun, RunState
from agent_forge.agent.persistence import save_run
from agent_forge.agent.state import transition
from agent_forge.observability import (
    get_logger,
)
from agent_forge.orchestration.events import Event, EventBus, EventType

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from agent_forge.agent.budget import (
        CancellationToken,
    )
    from agent_forge.agent.journal import (
        RunJournal,
    )
    from agent_forge.llm.base import Message

logger = get_logger("agent_core")


def _transition_and_journal(
    run: AgentRun,
    new_state: RunState,
    journal: RunJournal,
    *,
    reason: str = "",
) -> None:
    from_state = run.state.value
    transition(run, new_state)
    journal.append(
        "state_transition",
        {
            "from_state": from_state,
            "to_state": new_state.value,
            "reason": reason,
        },
        iteration=run.iterations,
    )


def _serialize_message_payload(message: Message, *, index: int) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "index": index,
        "role": message.role.value,
        "content": message.content,
    }
    if message.tool_call_id:
        payload["tool_call_id"] = message.tool_call_id
    if message.tool_calls:
        payload["tool_calls"] = [asdict(tc) for tc in message.tool_calls]
    if message.response_id:
        payload["response_id"] = message.response_id
    if message.reasoning_blocks:
        payload["reasoning_blocks"] = message.reasoning_blocks
    if message.images:
        payload["images"] = [asdict(img) for img in message.images]
    if message.is_error:
        payload["is_error"] = True
    return payload


def _record_message(run: AgentRun, message: Message, journal: RunJournal) -> None:
    index = len(run.messages)
    run.messages.append(message)
    journal.append(
        "message_recorded",
        _serialize_message_payload(message, index=index),
        iteration=run.iterations,
    )


async def _emit_checkpoint(
    run: AgentRun,
    on_checkpoint: Callable[[AgentRun], Awaitable[None]] | None,
    event_bus: EventBus | None,
    *,
    journal: RunJournal,
) -> None:
    if on_checkpoint is None:
        return
    await on_checkpoint(run)
    journal.append(
        "checkpoint_saved",
        {"iteration": run.iterations, "state": run.state.value},
        iteration=run.iterations,
    )
    await _emit(
        event_bus,
        EventType.CHECKPOINT_SAVED,
        run.id,
        {"iteration": run.iterations},
    )


async def _check_cooperative_cancel(
    run: AgentRun,
    cancellation_token: CancellationToken | None,
    on_checkpoint: Callable[[AgentRun], Awaitable[None]] | None,
    lifecycle_bus: EventBus | None,
    *,
    journal: RunJournal,
) -> bool:
    if cancellation_token is None or not cancellation_token.is_stop_requested:
        return False

    if cancellation_token.is_interrupted:
        journal.append(
            "run_interrupted",
            {
                "source": "cooperative_interrupt",
                "state": RunState.PAUSED.value,
                "reason": cancellation_token.reason,
                "recoverable": True,
            },
            iteration=run.iterations,
        )
        _transition_and_journal(run, RunState.PAUSED, journal, reason=cancellation_token.reason)
        run.error = cancellation_token.reason
        if on_checkpoint is not None:
            await on_checkpoint(run)
        else:
            save_run(run)
        await _emit(
            lifecycle_bus,
            EventType.RUN_PAUSED,
            run.id,
            {"reason": cancellation_token.reason, "iteration": run.iterations},
        )
        return True

    journal.append(
        "run_interrupted",
        {
            "source": "cooperative_cancel",
            "state": RunState.CANCELLED.value,
            "reason": cancellation_token.reason,
            "recoverable": False,
        },
        iteration=run.iterations,
    )
    _transition_and_journal(run, RunState.CANCELLED, journal, reason=cancellation_token.reason)
    run.error = cancellation_token.reason
    if on_checkpoint is not None:
        await on_checkpoint(run)
    await _emit(
        lifecycle_bus,
        EventType.RUN_CANCELLED,
        run.id,
        {"reason": cancellation_token.reason, "iteration": run.iterations},
    )
    return True


async def _emit(
    bus: EventBus | None,
    event_type: EventType,
    run_id: str,
    data: dict[str, object],
) -> None:
    """Publish an event if an event bus is available."""
    if bus is not None:
        await bus.publish(
            Event(
                type=event_type,
                run_id=run_id,
                timestamp=datetime.now(UTC),
                data=data,
            )
        )
