"""Tool execution for the ReAct loop: approval, hooks, retries, parallel batches and replay."""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from agent_forge.agent.approvals import ApprovalGate
from agent_forge.agent.budget import StopRequested, await_unless_stopped
from agent_forge.agent.delegation import calling
from agent_forge.agent.diagnostics import maybe_attach_post_edit_diagnostics
from agent_forge.agent.hooks import (
    HookDecision,
    active_hooks,
)
from agent_forge.agent.journal import (
    RunJournal,
    compute_tool_idempotency_key,
    format_tool_output,
    is_side_effecting_tool,
)
from agent_forge.agent.models import AgentRun, ToolInvocation
from agent_forge.agent.private_details import screen_outgoing
from agent_forge.agent.stopped_call import stopped_result, was_stopped
from agent_forge.agent.tool_progress import ToolProgress, report_progress
from agent_forge.agent.waiting_approvals import judging_call
from agent_forge.llm.base import Message, Role, ToolCall
from agent_forge.llm.errors import ToolExecutionError
from agent_forge.observability import (
    get_logger,
)
from agent_forge.orchestration.events import EventBus, EventType
from agent_forge.outside_text import judging_after, note_tool_result
from agent_forge.sandbox import output_stream
from agent_forge.sandbox.base import mask_secrets

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    from agent_forge.agent.budget import (
        CancellationToken,
    )
    from agent_forge.agent.new_protected_files import ProtectedFilesGuard
    from agent_forge.sandbox.base import Sandbox
    from agent_forge.tools.base import ToolRegistry, ToolResult
from agent_forge.agent.loop_journal import (
    _check_cooperative_cancel,
    _emit,
    _emit_checkpoint,
    _record_message,
)

logger = get_logger("agent_core")
# Retry policy for tool execution (spec § 7.2)
_TOOL_MAX_RETRIES = 1
_TOOL_RETRY_DELAY_S = 2.0


def _pending_uncached_calls(
    indexed_calls: list[tuple[int, ToolCall]],
    run_id: str,
    iteration: int,
    completed_call_ids: set[str],
    completed_results_by_key: dict[str, ToolResult],
) -> list[tuple[int, ToolCall, str]]:
    pending: list[tuple[int, ToolCall, str]] = []
    for call_index, tool_call in indexed_calls:
        if tool_call.id and tool_call.id in completed_call_ids:
            continue
        key = compute_tool_idempotency_key(
            run_id,
            iteration,
            tool_call.id,
            tool_call.name,
            dict(tool_call.arguments),
            call_index=call_index,
        )
        if key not in completed_results_by_key:
            pending.append((call_index, tool_call, key))
    return pending


def _can_execute_batch_in_parallel(
    indexed_calls: list[tuple[int, ToolCall]],
    pending: list[tuple[int, ToolCall, str]],
    tools: ToolRegistry,
    *,
    allow_parallel_tools: bool,
    approval_gate: ApprovalGate | None,
) -> bool:
    if not allow_parallel_tools or len(pending) < 2 or len(pending) != len(indexed_calls):
        return False
    if approval_gate is not None and approval_gate.mode != "auto":
        return False
    hooks = active_hooks()
    if hooks is not None and (hooks.has("pre_tool") or hooks.has("post_tool")):
        return False
    for _, tool_call, _ in pending:
        try:
            tool_obj = tools.get(tool_call.name)
        except KeyError:
            return False
        if getattr(tool_obj, "is_mcp_tool", False) is True:
            return False
        if getattr(tool_obj, "requires_approval", False) is True:
            return False
        if tool_call.name == "spawn_subagent" and (
            str(tool_call.arguments.get("mode", "research")).strip().lower() == "research"
        ):
            continue
        if is_side_effecting_tool(tool_call.name, tool_obj):
            return False
    return True


async def _execute_parallel_read_only_batch(
    run: AgentRun,
    tools: ToolRegistry,
    sandbox: Sandbox,
    pending: list[tuple[int, ToolCall, str]],
    completed_call_ids: set[str],
    completed_results_by_key: dict[str, ToolResult],
    *,
    journal: RunJournal,
    event_bus: EventBus | None,
    on_checkpoint: Callable[[AgentRun], Awaitable[None]] | None,
    cancellation_token: CancellationToken | None = None,
    guard: ProtectedFilesGuard | None = None,
) -> None:
    coros: list[Awaitable[ToolResult]] = []
    start_time = datetime.now(UTC)
    for _, tool_call, idempotency_key in pending:
        await _emit(
            event_bus,
            EventType.TOOL_CALLED,
            run.id,
            {
                "tool_name": tool_call.name,
                "tool_call_id": tool_call.id,
                "arguments": dict(tool_call.arguments),
                "iteration": run.iterations,
            },
        )
        journal.append(
            "action_requested",
            {
                "tool_call_id": tool_call.id,
                "idempotency_key": idempotency_key,
                "tool_name": tool_call.name,
                "arguments": dict(tool_call.arguments),
                "side_effecting": False,
            },
            iteration=run.iterations,
        )
        coros.append(
            _execute_with_retry(
                tools.get(tool_call.name), tool_call, sandbox, run, event_bus, cancellation_token
            )
        )

    if guard is not None:
        for _, tool_call, _ in pending:
            guard.before(tool_call.name)
    with judging_after(run.outside_text):
        results = await asyncio.gather(*coros)
    for (_, tool_call, _), result in zip(pending, results, strict=True):
        note_tool_result(run, tools.get(tool_call.name), sandbox, result)
        run.refusals.inherit(result)
    if guard is not None:
        # The calls overlapped, so one comparison covers them all.
        results[-1] = await guard.after(
            pending[-1][1].name, dict(pending[-1][1].arguments), results[-1]
        )
    for (_, tool_call, idempotency_key), result in zip(pending, results, strict=True):
        await _record_tool_outcome(
            run,
            tool_call,
            result,
            idempotency_key=idempotency_key,
            side_effecting=False,
            reused=False,
            timestamp=start_time,
            journal=journal,
            event_bus=event_bus,
        )
        completed_results_by_key[idempotency_key] = result
        if tool_call.id:
            completed_call_ids.add(tool_call.id)
        await _emit_checkpoint(run, on_checkpoint, event_bus, journal=journal)


async def _run_or_skip(
    run: AgentRun,
    tools: ToolRegistry,
    sandbox: Sandbox,
    tool_call: ToolCall,
    *,
    idempotency_key: str,
    journal: RunJournal,
    event_bus: EventBus | None,
    approval_gate: ApprovalGate | None,
    completed_results_by_key: dict[str, ToolResult],
    cancellation_token: CancellationToken | None,
    guard: ProtectedFilesGuard | None,
) -> None:
    """Run *tool_call*, unless the turn is already stopping for its refusals.

    A skipped call still gets an answer, so that the conversation can go on.
    """
    from agent_forge.tools.base import ToolResult

    reason = run.refusals.stop_reason()
    if not reason:
        await _execute_tool_call(
            run,
            tools,
            sandbox,
            tool_call,
            idempotency_key=idempotency_key,
            journal=journal,
            event_bus=event_bus,
            approval_gate=approval_gate,
            completed_results_by_key=completed_results_by_key,
            cancellation_token=cancellation_token,
            guard=guard,
        )
        return
    call = {"tool_call_id": tool_call.id, "tool_name": tool_call.name}
    arguments = dict(tool_call.arguments)
    await _emit(
        event_bus,
        EventType.TOOL_CALLED,
        run.id,
        {**call, "arguments": arguments, "iteration": run.iterations},
    )
    journal.append(
        "action_requested",
        {
            **call,
            "idempotency_key": idempotency_key,
            "arguments": arguments,
            "side_effecting": False,
        },
        iteration=run.iterations,
    )
    skipped = ToolResult(output="", error=f"Not run. {reason}", exit_code=1)
    await _record_tool_outcome(
        run,
        tool_call,
        skipped,
        idempotency_key=idempotency_key,
        side_effecting=False,
        reused=False,
        timestamp=datetime.now(UTC),
        journal=journal,
        event_bus=event_bus,
    )
    completed_results_by_key[idempotency_key] = skipped


async def _execute_tool_batch(
    run: AgentRun,
    tools: ToolRegistry,
    sandbox: Sandbox,
    indexed_calls: list[tuple[int, ToolCall]],
    completed_call_ids: set[str],
    completed_results_by_key: dict[str, ToolResult],
    *,
    journal: RunJournal,
    event_bus: EventBus | None,
    lifecycle_bus: EventBus | None,
    approval_gate: ApprovalGate | None,
    on_checkpoint: Callable[[AgentRun], Awaitable[None]] | None,
    cancellation_token: CancellationToken | None,
    allow_parallel_tools: bool = False,
    guard: ProtectedFilesGuard | None = None,
) -> bool:
    if await _check_cooperative_cancel(
        run,
        cancellation_token,
        on_checkpoint,
        lifecycle_bus,
        journal=journal,
    ):
        return True
    pending = _pending_uncached_calls(
        indexed_calls,
        run.id,
        run.iterations,
        completed_call_ids,
        completed_results_by_key,
    )
    if _can_execute_batch_in_parallel(
        indexed_calls,
        pending,
        tools,
        allow_parallel_tools=allow_parallel_tools,
        approval_gate=approval_gate,
    ):
        await _execute_parallel_read_only_batch(
            run,
            tools,
            sandbox,
            pending,
            completed_call_ids,
            completed_results_by_key,
            journal=journal,
            event_bus=event_bus,
            on_checkpoint=on_checkpoint,
            cancellation_token=cancellation_token,
            guard=guard,
        )
        return False

    for call_index, tool_call in indexed_calls:
        if await _check_cooperative_cancel(
            run,
            cancellation_token,
            on_checkpoint,
            lifecycle_bus,
            journal=journal,
        ):
            return True
        if tool_call.id and tool_call.id in completed_call_ids:
            continue

        idempotency_key = compute_tool_idempotency_key(
            run.id,
            run.iterations,
            tool_call.id,
            tool_call.name,
            dict(tool_call.arguments),
            call_index=call_index,
        )
        if idempotency_key in completed_results_by_key:
            await _reuse_recorded_tool_result(
                run,
                tool_call,
                completed_results_by_key[idempotency_key],
                idempotency_key=idempotency_key,
                tools=tools,
                journal=journal,
                event_bus=event_bus,
            )
            if tool_call.id:
                completed_call_ids.add(tool_call.id)
            await _emit_checkpoint(run, on_checkpoint, event_bus, journal=journal)
            continue

        await _run_or_skip(
            run,
            tools,
            sandbox,
            tool_call,
            idempotency_key=idempotency_key,
            journal=journal,
            event_bus=event_bus,
            approval_gate=approval_gate,
            completed_results_by_key=completed_results_by_key,
            cancellation_token=cancellation_token,
            guard=guard,
        )
        if tool_call.id:
            completed_call_ids.add(tool_call.id)
        await _emit_checkpoint(run, on_checkpoint, event_bus, journal=journal)
    return False


async def _resume_pending_tool_calls(
    run: AgentRun,
    tools: ToolRegistry,
    sandbox: Sandbox,
    completed_call_ids: set[str],
    completed_results_by_key: dict[str, ToolResult],
    *,
    journal: RunJournal,
    event_bus: EventBus | None,
    lifecycle_bus: EventBus | None,
    approval_gate: ApprovalGate | None,
    on_checkpoint: Callable[[AgentRun], Awaitable[None]] | None,
    cancellation_token: CancellationToken | None,
    guard: ProtectedFilesGuard | None = None,
) -> bool:
    last_assistant = next(
        (m for m in reversed(run.messages) if m.role == Role.ASSISTANT),
        None,
    )
    if last_assistant is None or not last_assistant.tool_calls:
        return False
    pending = [
        (idx, tc)
        for idx, tc in enumerate(last_assistant.tool_calls)
        if tc.id not in completed_call_ids
    ]
    if not pending:
        return False
    return await _execute_tool_batch(
        run,
        tools,
        sandbox,
        pending,
        completed_call_ids,
        completed_results_by_key,
        journal=journal,
        event_bus=event_bus,
        lifecycle_bus=lifecycle_bus,
        approval_gate=approval_gate,
        on_checkpoint=on_checkpoint,
        cancellation_token=cancellation_token,
        guard=guard,
    )


def _resolve_approval_gate(run: AgentRun, gate: ApprovalGate | None) -> ApprovalGate | None:
    if gate is not None:
        return gate
    if run.config.approval_mode != "auto":
        return ApprovalGate(mode=run.config.approval_mode)
    return None


async def _record_tool_outcome(
    run: AgentRun,
    tool_call: ToolCall,
    result: ToolResult,
    *,
    idempotency_key: str,
    side_effecting: bool,
    reused: bool,
    timestamp: datetime,
    journal: RunJournal,
    event_bus: EventBus | None,
) -> None:
    duration_ms = 0 if reused else result.execution_time_ms
    run.tool_invocations.append(
        ToolInvocation(
            tool_name=tool_call.name,
            arguments=dict(tool_call.arguments),
            result=result,
            iteration=run.iterations,
            timestamp=timestamp,
            duration_ms=duration_ms,
        )
    )
    journal.append(
        "action_result",
        {
            "tool_call_id": tool_call.id,
            "idempotency_key": idempotency_key,
            "tool_name": tool_call.name,
            "arguments": dict(tool_call.arguments),
            "side_effecting": side_effecting,
            "reused": reused,
            "duration_ms": duration_ms,
            # Written with the result, so a run cut off here keeps the mark.
            "outside_text": run.outside_text,
            "result": {
                "output": result.output,
                "error": result.error,
                "exit_code": result.exit_code,
                "execution_time_ms": result.execution_time_ms,
                "metadata": result.metadata,
            },
        },
        iteration=run.iterations,
    )
    _record_message(
        run,
        Message(
            role=Role.TOOL,
            content=format_tool_output(result),
            tool_call_id=tool_call.id,
            is_error=result.exit_code != 0,
        ),
        journal,
    )
    completed_payload: dict[str, Any] = {
        "tool_name": tool_call.name,
        "tool_call_id": tool_call.id,
        "duration_ms": duration_ms,
        "exit_code": result.exit_code,
        "output": result.output,
        "error": result.error,
        "has_error": result.exit_code != 0,
        "reused": reused,
    }
    if isinstance(result.metadata, dict):
        if isinstance(result.metadata.get("diff"), dict):
            completed_payload["diff"] = result.metadata["diff"]
        if isinstance(result.metadata.get("locations"), list):
            completed_payload["locations"] = result.metadata["locations"]
    await _emit(
        event_bus,
        EventType.TOOL_COMPLETED,
        run.id,
        completed_payload,
    )


async def _reuse_recorded_tool_result(
    run: AgentRun,
    tool_call: ToolCall,
    cached_result: ToolResult,
    *,
    idempotency_key: str,
    tools: ToolRegistry,
    journal: RunJournal,
    event_bus: EventBus | None,
) -> None:
    tool_obj: object = None
    try:
        tool_obj = tools.get(tool_call.name)
    except KeyError:
        tool_obj = None
    side_effecting = is_side_effecting_tool(tool_call.name, tool_obj)
    journal.append(
        "action_requested",
        {
            "tool_call_id": tool_call.id,
            "idempotency_key": idempotency_key,
            "tool_name": tool_call.name,
            "arguments": dict(tool_call.arguments),
            "side_effecting": side_effecting,
        },
        iteration=run.iterations,
    )
    await _record_tool_outcome(
        run,
        tool_call,
        cached_result,
        idempotency_key=idempotency_key,
        side_effecting=side_effecting,
        reused=True,
        timestamp=datetime.now(UTC),
        journal=journal,
        event_bus=event_bus,
    )


async def _check_approval(
    run: AgentRun,
    tool_call: ToolCall,
    approval_gate: ApprovalGate | None,
    event_bus: EventBus | None,
    *,
    idempotency_key: str,
    side_effecting: bool,
    journal: RunJournal,
    tool: object = None,
) -> dict[str, Any] | None:
    """Run the ``pre_tool`` chain: configured hooks, then the approval policy.

    The approval gate is the chain's built-in last step (ADR-041), so hooks and
    approvals share one enforcement path. A denial is recorded as the tool's
    result, which the model reads as a tool error.

    Returns:
        The arguments to run the tool with (a hook may rewrite them), or
        ``None`` when the call was denied.
    """
    from agent_forge.agent.approvals import ApprovalGate as _ApprovalGate
    from agent_forge.agent.approvals import journal_allowed_change
    from agent_forge.tools.base import ToolResult

    arguments = dict(tool_call.arguments)
    hooks = active_hooks()
    if hooks is not None and hooks.has("pre_tool"):
        outcome = await hooks.run_pre_tool(tool_call.name, arguments)
        _journal_hook_decisions(journal, run, outcome.decisions, tool_call_id=tool_call.id)
        denial = outcome.denial
        if denial is not None:
            verb = "failed" if denial.decision == "error" else "denied this call"
            hook_result = ToolResult(
                output="",
                error=f"Hook '{denial.hook}' {verb}: {denial.reason or 'no reason given'}",
                exit_code=1,
                metadata={"hook_denied": True, "hook": denial.hook},
            )
            await _record_tool_outcome(
                run,
                tool_call,
                hook_result,
                idempotency_key=idempotency_key,
                side_effecting=side_effecting,
                reused=False,
                timestamp=datetime.now(UTC),
                journal=journal,
                event_bus=event_bus,
            )
            return None
        arguments = outcome.arguments

    not_sent = screen_outgoing(
        tool,
        arguments,
        run.messages,
        person_sees_it=approval_gate is not None
        and approval_gate.person_decides(tool_call.name, arguments, tool=tool),
    )
    if not_sent is not None:
        await _record_tool_outcome(
            run,
            tool_call,
            not_sent,
            idempotency_key=idempotency_key,
            side_effecting=side_effecting,
            reused=False,
            timestamp=datetime.now(UTC),
            journal=journal,
            event_bus=event_bus,
        )
        return None

    active_gate = approval_gate
    if active_gate is None and run.outside_text:
        # Nobody was set up to ask, so what needs a person is refused.
        active_gate = _ApprovalGate(mode="auto")
    if active_gate is None:
        tool_mode = getattr(tool, "approval_mode", "inherit")
        if isinstance(tool_mode, str) and tool_mode.strip().lower() in ("prompt", "deny"):
            active_gate = _ApprovalGate(mode=tool_mode)
        else:
            return arguments

    with judging_after(run.outside_text):
        request, decision = await active_gate.evaluate(
            tool_call.name,
            arguments,
            tool=tool,
        )
    if request is None or decision is None:
        return arguments

    await _emit(
        event_bus,
        EventType.APPROVAL_REQUESTED,
        run.id,
        {
            "tool_name": request.tool_name,
            "category": request.category,
            "reason": request.reason,
            "iteration": run.iterations,
        },
    )
    await _emit(
        event_bus,
        EventType.APPROVAL_DECIDED,
        run.id,
        {
            "tool_name": request.tool_name,
            "category": request.category,
            "approved": decision.approved,
            "decided_by": decision.decided_by,
            "reason": decision.reason,
            "iteration": run.iterations,
        },
    )
    note = run.refusals.count(request.category, decision, step=run.iterations)
    if decision.approved:
        journal_allowed_change(journal, request, decision, run.iterations)
        return arguments

    await _record_denial(
        run,
        tool_call,
        request.category,
        request.reason + (f" — {decision.reason}" if decision.reason else "") + note,
        decided_by=decision.decided_by,
        idempotency_key=idempotency_key,
        side_effecting=side_effecting,
        journal=journal,
        event_bus=event_bus,
    )
    return None


async def _record_denial(
    run: AgentRun,
    tool_call: ToolCall,
    category: str,
    why: str,
    *,
    decided_by: str,
    idempotency_key: str,
    side_effecting: bool,
    journal: RunJournal,
    event_bus: EventBus | None,
) -> None:
    """Record a refused call as the tool's result, which the model reads as an error."""
    from agent_forge.tools.base import ToolResult

    await _record_tool_outcome(
        run,
        tool_call,
        ToolResult(
            output="",
            error=f"Approval denied ({category}): {why}",
            exit_code=1,
            metadata={"approval_denied": True, "category": category, "decided_by": decided_by},
        ),
        idempotency_key=idempotency_key,
        side_effecting=side_effecting,
        reused=False,
        timestamp=datetime.now(UTC),
        journal=journal,
        event_bus=event_bus,
    )


def _journal_hook_decisions(
    journal: RunJournal,
    run: AgentRun,
    decisions: list[HookDecision],
    *,
    tool_call_id: str | None = None,
) -> None:
    for decision in decisions:
        data = decision.to_journal()
        if tool_call_id:
            data["tool_call_id"] = tool_call_id
        journal.append("hook_decision", data, iteration=run.iterations)
        if decision.decision == "error":
            logger.warning("hook_failed", hook=decision.hook, hook_event=decision.event)


async def _apply_post_tool_hooks(
    run: AgentRun, tool_call: ToolCall, result: ToolResult, journal: RunJournal
) -> ToolResult:
    """Append what ``post_tool`` hooks report to the result the model reads."""
    hooks = active_hooks()
    if hooks is None or not hooks.has("post_tool"):
        return result
    decisions = await hooks.run_post_tool(
        tool_call.name, dict(tool_call.arguments), result.output, result.error
    )
    _journal_hook_decisions(journal, run, decisions, tool_call_id=tool_call.id)
    notes = [f"[hook {d.hook}] {d.context}" for d in decisions if d.context]
    if not notes:
        return result
    return replace(result, output="\n".join([result.output, *notes]).strip())


async def _execute_tool_call(
    run: AgentRun,
    tools: ToolRegistry,
    sandbox: Sandbox,
    tool_call: ToolCall,
    *,
    idempotency_key: str,
    journal: RunJournal,
    event_bus: EventBus | None = None,
    approval_gate: ApprovalGate | None = None,
    completed_results_by_key: dict[str, ToolResult] | None = None,
    cancellation_token: CancellationToken | None = None,
    guard: ProtectedFilesGuard | None = None,
) -> None:
    """Execute a single tool call, journal before and after, and record the outcome."""
    from agent_forge.tools.base import ToolResult

    await _emit(
        event_bus,
        EventType.TOOL_CALLED,
        run.id,
        {
            "tool_name": tool_call.name,
            "tool_call_id": tool_call.id,
            "arguments": dict(tool_call.arguments),
            "iteration": run.iterations,
        },
    )

    start_time = datetime.now(UTC)

    try:
        tool: object = tools.get(tool_call.name)
    except KeyError:
        logger.warning("unknown_tool_requested", tool_name=tool_call.name)
        journal.append(
            "action_requested",
            {
                "tool_call_id": tool_call.id,
                "idempotency_key": idempotency_key,
                "tool_name": tool_call.name,
                "arguments": dict(tool_call.arguments),
                "side_effecting": False,
            },
            iteration=run.iterations,
        )
        error_result = ToolResult(
            output="",
            error=f"Unknown tool: '{tool_call.name}'. Available tools: "
            + ", ".join(d.name for d in tools.list_definitions()),
            exit_code=1,
        )
        await _record_tool_outcome(
            run,
            tool_call,
            error_result,
            idempotency_key=idempotency_key,
            side_effecting=False,
            reused=False,
            timestamp=datetime.now(UTC),
            journal=journal,
            event_bus=event_bus,
        )
        if completed_results_by_key is not None:
            completed_results_by_key[idempotency_key] = error_result
        return

    side_effecting = is_side_effecting_tool(tool_call.name, tool)
    journal.append(
        "action_requested",
        {
            "tool_call_id": tool_call.id,
            "idempotency_key": idempotency_key,
            "tool_name": tool_call.name,
            "arguments": dict(tool_call.arguments),
            "side_effecting": side_effecting,
        },
        iteration=run.iterations,
    )

    with judging_call(run, idempotency_key, tool, journal):
        approved_arguments = await _check_approval(
            run,
            tool_call,
            approval_gate,
            event_bus,
            idempotency_key=idempotency_key,
            side_effecting=side_effecting,
            journal=journal,
            tool=tool,
        )
    if approved_arguments is None:
        return
    exec_call = tool_call
    if approved_arguments != tool_call.arguments:
        exec_call = ToolCall(
            id=tool_call.id,
            name=tool_call.name,
            arguments=approved_arguments,
            thought_signature=tool_call.thought_signature,
        )

    if guard is not None:
        guard.before(exec_call.name)
    # A subagent started by this call takes the mark with it.
    with judging_after(run.outside_text):
        result = await _execute_with_retry(
            tool, exec_call, sandbox, run, event_bus, cancellation_token
        )
    note_tool_result(run, tool, sandbox, result)
    run.refusals.inherit(result)
    if not was_stopped(result):
        result = await _apply_post_tool_hooks(run, exec_call, result, journal)
        result = await maybe_attach_post_edit_diagnostics(
            run,
            tool_call.name,
            dict(tool_call.arguments),
            result,
            sandbox,
        )
    if guard is not None:
        result = await guard.after(
            tool_call.name, dict(exec_call.arguments), result, ask=not was_stopped(result)
        )
    await _record_tool_outcome(
        run,
        tool_call,
        result,
        idempotency_key=idempotency_key,
        side_effecting=side_effecting,
        reused=False,
        timestamp=start_time,
        journal=journal,
        event_bus=event_bus,
    )
    if completed_results_by_key is not None:
        completed_results_by_key[idempotency_key] = result

    if result.exit_code == 0 and tool_call.name == "apply_patch" and result.metadata:
        await _emit(
            event_bus,
            EventType.PATCH_APPLIED,
            run.id,
            {
                "changed_files": result.metadata.get("changed_files", []),
                "diff_preview": result.metadata.get("diff_preview", ""),
                "dry_run": bool(result.metadata.get("dry_run", False)),
                "iteration": run.iterations,
            },
        )


async def _execute_with_retry(
    tool: object,
    tool_call: object,
    sandbox: Sandbox,
    run: AgentRun,
    event_bus: EventBus | None,
    cancellation_token: CancellationToken | None = None,
) -> ToolResult:
    """Execute a tool with retry on transient sandbox failures.

    Retry policy (spec § 7.2): 1 retry, fixed 2s delay.
    Sandbox restart (spec § 7.3): if sandbox dies, attempt one restart.
    A stop ends the call at once, or after the tool's ``stop_grace_seconds``,
    and returns what it printed until then.
    """
    from agent_forge.tools.base import ToolResult

    kept = output_stream.KeptOutput()
    started = time.monotonic()
    grace = getattr(tool, "stop_grace_seconds", 0.0)
    grace = float(grace) if isinstance(grace, int | float) else 0.0
    for attempt in range(_TOOL_MAX_RETRIES + 1):
        try:
            # Check if sandbox is alive; attempt restart if dead (spec § 7.3)
            if not await sandbox.is_alive():
                logger.warning("sandbox_dead_mid_run", task_id=run.id)
                try:
                    await sandbox.stop()
                    await sandbox.start(run.repo_path)
                    logger.info("sandbox_restarted", task_id=run.id)
                except Exception:
                    logger.exception(
                        "sandbox_restart_failed",
                        task_id=run.id,
                    )
                    return ToolResult(
                        output="",
                        error="Sandbox died and could not be restarted",
                        exit_code=1,
                    )

            call_args = dict(tool_call.arguments)  # type: ignore[attr-defined]
            if getattr(tool, "name", "") == "execute_code":
                call_args.setdefault("_tool_call_id", getattr(tool_call, "id", ""))
            async with _watched_output(
                tool, tool_call, call_args, sandbox, run.id, event_bus, kept
            ):
                with calling(run, str(getattr(tool, "name", ""))):
                    result = await await_unless_stopped(
                        tool.execute(call_args, sandbox),  # type: ignore[attr-defined]
                        cancellation_token,
                        grace_seconds=grace,
                    )
            return _masked(result, sandbox)

        except ToolExecutionError as exc:
            if attempt < _TOOL_MAX_RETRIES:
                logger.warning(
                    "tool_execution_retry",
                    tool_name=tool_call.name,  # type: ignore[attr-defined]
                    attempt=attempt + 1,
                    delay_s=_TOOL_RETRY_DELAY_S,
                    error=str(exc),
                )
                await asyncio.sleep(_TOOL_RETRY_DELAY_S)
            else:
                logger.exception(
                    "tool_execution_failed",
                    tool_name=tool_call.name,  # type: ignore[attr-defined]
                )
                return ToolResult(
                    output="",
                    error=f"Tool execution failed after retry: {exc}",
                    exit_code=1,
                )
        except StopRequested:
            result = stopped_result(tool, kept.text(), time.monotonic() - started)
            return _masked(result, sandbox)
        except Exception as exc:
            # A bug or an OS race inside one tool (for example a process that
            # exits just as its timeout fires) is that call's failure. Return it
            # to the model as a tool error so the run can carry on.
            logger.exception(
                "tool_execution_crashed",
                tool_name=tool_call.name,  # type: ignore[attr-defined]
            )
            detail = str(exc) or type(exc).__name__
            return ToolResult(
                output="",
                error=f"The tool failed unexpectedly: {detail}",
                exit_code=1,
            )

    return ToolResult(  # pragma: no cover
        output="",
        error="Unexpected retry exhaustion",
        exit_code=1,
    )


def _maybe_wrap_code_mode_tools(
    run: AgentRun,
    tools: ToolRegistry,
    *,
    sandbox: Sandbox,
    journal: RunJournal,
    approval_gate: ApprovalGate | None,
    event_bus: EventBus | None,
) -> tuple[ToolRegistry, Any | None]:
    """Wrap *tools* in the 2-tool Code Mode surface when ``execution_mode == 'code_mode'``."""
    mode = str(getattr(run.config, "execution_mode", "tool_calling")).strip().lower()
    if mode != "code_mode":
        return tools, None
    from agent_forge.agent.code_mode import build_code_mode_registry

    return build_code_mode_registry(
        tools,
        run=run,
        sandbox=sandbox,
        journal=journal,
        approval_gate=approval_gate,
        event_bus=event_bus,
    )


# Live output is for watching, the tool result keeps the full output.
_LIVE_OUTPUT_FLUSH_S = 0.1
_LIVE_OUTPUT_MAX_CHARS = 64_000


def _sandbox_secrets(sandbox: object) -> tuple[str, ...]:
    """The sandbox's own credentials; none for a sandbox that keeps none."""
    reader = getattr(sandbox, "secret_values", None)
    values = reader() if callable(reader) else ()
    if not isinstance(values, (tuple, list)):
        return ()  # a test double, not a real sandbox
    return tuple(v for v in values if isinstance(v, str) and v)


def _masked(result: ToolResult, sandbox: Sandbox) -> ToolResult:
    """*result* with the sandbox's own credentials masked (#753).

    A process can print its environment or a generated settings file that
    holds the per-run egress proxy password; it must not reach the model,
    the transcript or a client.
    """
    secrets = _sandbox_secrets(sandbox)
    if not secrets:
        return result
    output = mask_secrets(result.output, secrets)
    error = mask_secrets(result.error, secrets) if result.error else result.error
    if output == result.output and error == result.error:
        return result
    return replace(result, output=output, error=error)


def _time_limit(tool: object, arguments: dict[str, Any], sandbox: Sandbox) -> float | None:
    """When *tool* stops this call, if it says so."""
    reader = getattr(tool, "time_limit_seconds", None)
    limit = reader(arguments, sandbox) if callable(reader) else None
    return float(limit) if isinstance(limit, int | float) else None


@contextlib.asynccontextmanager
async def _watched_output(
    tool: object,
    tool_call: object,
    arguments: dict[str, Any],
    sandbox: Sandbox,
    run_id: str,
    event_bus: EventBus | None,
    kept: output_stream.KeptOutput,
) -> AsyncIterator[None]:
    """Keep what a streaming tool prints in *kept*, and publish it when someone listens."""
    if not getattr(tool, "streams_output", False):
        yield
        return
    if event_bus is None:
        with kept.collecting():
            yield
        return
    limit = _time_limit(tool, arguments, sandbox)
    async with _live_tool_output(event_bus, run_id, tool_call, sandbox, limit_seconds=limit):
        with kept.collecting():
            yield


@contextlib.asynccontextmanager
async def _live_tool_output(
    bus: EventBus,
    run_id: str,
    tool_call: object,
    sandbox: Sandbox | None = None,
    *,
    limit_seconds: float | None = None,
) -> AsyncIterator[None]:
    """Publish ``TOOL_OUTPUT`` deltas for the output a tool streams while it runs.

    Chunks are batched every 100 ms, and streaming stops after 64,000
    characters per call. The last batch is published before this context
    exits, so every delta precedes the call's ``TOOL_COMPLETED``.

    ``TOOL_PROGRESS`` says every few seconds how long the call has run and
    whether output or network data still arrives, so a client can tell a slow
    command from a stuck one.
    """
    progress = ToolProgress(sandbox, limit_seconds)
    pending: list[str] = []
    state = {"sent": 0, "capped": False}
    base = {
        "tool_name": getattr(tool_call, "name", ""),
        "tool_call_id": getattr(tool_call, "id", ""),
    }

    def _sink(text: str) -> None:
        progress.add_output(text)
        if state["capped"]:
            return
        room = _LIVE_OUTPUT_MAX_CHARS - state["sent"]
        if len(text) >= room:
            text = text[:room] + "\n… live output capped; the result shows the full output\n"
            state["capped"] = True
        state["sent"] += len(text)
        pending.append(text)

    async def _flush() -> None:
        if pending:
            delta = "".join(pending)
            pending.clear()
            if sandbox is not None:
                delta = mask_secrets(delta, _sandbox_secrets(sandbox))
            await _emit(bus, EventType.TOOL_OUTPUT, run_id, {**base, "delta": delta})

    async def _pump() -> None:
        while True:
            await asyncio.sleep(_LIVE_OUTPUT_FLUSH_S)
            await _flush()

    pump = asyncio.create_task(_pump())
    report = asyncio.create_task(
        report_progress(
            lambda data: _emit(bus, EventType.TOOL_PROGRESS, run_id, {**base, **data}),
            progress,
        )
    )
    try:
        with output_stream.streaming(_sink):
            yield
    finally:
        for task in (pump, report):
            task.cancel()
        await asyncio.gather(pump, report, return_exceptions=True)
        await _flush()
