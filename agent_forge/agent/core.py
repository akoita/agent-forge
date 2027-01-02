"""ReAct loop implementation — the core reasoning + acting cycle."""

from __future__ import annotations

import asyncio
import functools
import inspect
import logging
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.agent.budget import (
    CancellationToken,
    StopRequested,
    await_unless_stopped,
)
from agent_forge.agent.context import ContextEngine, estimate_messages_tokens
from agent_forge.agent.contracts import (
    CompletionContract,
    ContractContext,
    artifact_task_contract,
    coding_fix_contract,
)
from agent_forge.agent.hooks import (
    MAX_STOP_CONTINUATIONS,
    HookRunner,
    active_hooks,
    reset_active_hooks,
    set_active_hooks,
)
from agent_forge.agent.journal import (
    RunJournal,
)
from agent_forge.agent.models import AgentRun, RunState
from agent_forge.agent.new_protected_files import ProtectedFilesGuard
from agent_forge.agent.persistence import save_run
from agent_forge.agent.prompts import build_system_prompt
from agent_forge.agent.run_limits import append_note, limits_note, status_line
from agent_forge.agent.turn_resume import TurnResumes, run_budget_policy
from agent_forge.agent.waiting_approvals import ApprovalNeededError, pause_for_approval
from agent_forge.llm.base import LLMConfig, LLMResponse, Message, Role, TokenUsage, ToolCall
from agent_forge.llm.capabilities import ProviderCapabilities, query_provider_capabilities
from agent_forge.llm.errors import AgentForgeError, LLMRefusalError
from agent_forge.llm.router import RoutingDecision, TurnRoutingContext
from agent_forge.observability import (
    CostTracker,
    get_logger,
    print_run_summary,
    save_summary,
    set_trace_context,
    update_iteration,
)
from agent_forge.observability.cost import lookup_model_pricing
from agent_forge.observability.trace_context import RunTrace, activate, deactivate, trace_for_run
from agent_forge.orchestration.events import EventBus, EventType
from agent_forge.token_budget import MAX_STEP_OUTPUT_TOKENS
from agent_forge.workspace_root import with_sandbox_workspace_root

if TYPE_CHECKING:
    import contextvars
    from collections.abc import Awaitable, Callable

    from agent_forge.agent.approvals import ApprovalGate
    from agent_forge.agent.verification import VerificationResult
    from agent_forge.llm.base import LLMProvider
    from agent_forge.sandbox.base import Sandbox
    from agent_forge.tools.base import ToolRegistry, ToolResult
from agent_forge.agent.long_run import (
    extend_contract,
    finish_long_run,
    maybe_reset_context,
    start_long_run,
)
from agent_forge.agent.loop_journal import (
    _check_cooperative_cancel,
    _emit,
    _emit_checkpoint,
    _record_message,
    _serialize_message_payload,
    _transition_and_journal,
)
from agent_forge.agent.tool_execution import (
    _execute_tool_batch,
    _journal_hook_decisions,
    _maybe_wrap_code_mode_tools,
    _resolve_approval_gate,
    _resume_pending_tool_calls,
)

logger = get_logger("agent_core")


def _build_token_usage_payload(response: LLMResponse) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "prompt_tokens": response.usage.prompt_tokens,
        "completion_tokens": response.usage.completion_tokens,
        "total_tokens": response.usage.total_tokens,
        "model": response.model,
    }
    if response.reported_model:
        payload["reported_model"] = response.reported_model
    if response.upstream_provider:
        payload["upstream_provider"] = response.upstream_provider
    if response.usage.reported_cost_usd is not None:
        payload["reported_cost_usd"] = response.usage.reported_cost_usd
    return payload


def _context_window(model: str, context_engine: ContextEngine | None) -> int | None:
    """Return the context budget the engine enforces, else the model's input limit."""
    if context_engine is not None and context_engine.policy.context_window_tokens:
        return int(context_engine.policy.context_window_tokens)
    rates = lookup_model_pricing(model) if model else None
    limit = rates.get("max_input_tokens") if rates else None
    return int(limit) if limit else None


def _run_meter(
    run: AgentRun,
    tracker: CostTracker,
    response: LLMResponse,
    *,
    elapsed_seconds: float,
    context_engine: ContextEngine | None,
) -> dict[str, Any]:
    """Run totals and limits so far, for a live usage meter.

    ``context_tokens`` is the prompt size of the latest call: how full the
    model's context window is now. ``budget_tokens`` is what counts against
    ``max_tokens``: cached prompt tokens weigh a tenth. Totals match the run journal's
    ``llm_response`` usage and the cost tracker.
    """
    return {
        "total_tokens": run.total_tokens.total_tokens,
        "budget_tokens": run.total_tokens.budget_tokens,
        "prompt_tokens": run.total_tokens.prompt_tokens,
        "completion_tokens": run.total_tokens.completion_tokens,
        "cost_usd": round(tracker.total_cost(), 6),
        "elapsed_seconds": round(elapsed_seconds, 3),
        "llm_calls": len(tracker.entries),
        "context_tokens": response.context_tokens or response.usage.prompt_tokens,
        "context_window": _context_window(response.model or run.config.model, context_engine),
        "max_tokens": run.config.max_tokens_per_run,
        "max_cost_usd": run.config.max_cost_usd,
        "max_duration_seconds": run.config.max_duration_seconds,
        "model": response.model or run.config.model,
    }


def _record_llm_response(response: LLMResponse, journal: RunJournal, iteration: int) -> None:
    usage_payload: dict[str, Any] = {
        "prompt_tokens": response.usage.prompt_tokens,
        "completion_tokens": response.usage.completion_tokens,
        "total_tokens": response.usage.total_tokens,
    }
    if response.usage.cached_prompt_tokens:
        usage_payload["cached_prompt_tokens"] = response.usage.cached_prompt_tokens
    if response.usage.reported_cost_usd is not None:
        usage_payload["reported_cost_usd"] = response.usage.reported_cost_usd
    payload: dict[str, Any] = {
        "model": response.model,
        "reported_model": response.reported_model,
        "finish_reason": response.finish_reason,
        "content": response.content,
        "tool_calls": [asdict(tc) for tc in response.tool_calls],
        "usage": usage_payload,
    }
    if response.upstream_provider:
        payload["upstream_provider"] = response.upstream_provider
    if response.native_finish_reason:
        payload["native_finish_reason"] = response.native_finish_reason
    journal.append(
        "llm_response",
        payload,
        iteration=iteration,
    )


def _log_unrecoverable(exc: Exception) -> None:
    """Log a run-ending error, keeping tracebacks off the console for known failures.

    Known failures (provider outage, auth, sandbox) carry a clear message, so
    their traceback is logged at DEBUG (``-vv``). Unexpected errors keep it.
    """
    if isinstance(exc, AgentForgeError):
        logger.error("unrecoverable_error", error=str(exc), error_type=type(exc).__name__)
        logger.debug("unrecoverable_error_traceback", exc_info=exc)
    else:
        logger.exception("unrecoverable_error", exc_info=exc)


@with_sandbox_workspace_root
async def react_loop(
    run: AgentRun,
    llm: LLMProvider,
    tools: ToolRegistry,
    sandbox: Sandbox,
    *,
    event_bus: EventBus | None = None,
    verify: Callable[[], Awaitable[VerificationResult]] | None = None,
    emit_lifecycle: bool = True,
    approval_gate: ApprovalGate | None = None,
    on_checkpoint: Callable[[AgentRun], Awaitable[None]] | None = None,
    cancellation_token: CancellationToken | None = None,
    journal: RunJournal | None = None,
    raise_on_cancel: bool = True,
    base_revision: str = "",
    verify_command: str | None = None,
    completion_contract: CompletionContract | None = None,
    context_engine: ContextEngine | None = None,
    stream_tokens: bool = False,
) -> AgentRun:
    """Execute the ReAct loop: Observe → Reason (LLM) → Act (Tool) → Repeat.

    Terminates when:
    - LLM stops and the completion contract passes (→ COMPLETED)
    - Completion contract fails after verification/remediation (→ VERIFICATION_FAILED)
    - Max iterations reached (→ TIMEOUT)
    - Token/cost/time budget exceeded (→ TIMEOUT or PAUSED)
    - Cooperative or task cancellation/interruption requested (→ CANCELLED or PAUSED)
    - Unrecoverable error (→ FAILED)
    """
    active_context = context_engine
    if active_context is None and run.config.context_enabled:
        active_context = ContextEngine(repo_path=run.repo_path, task=run.task)
    active_journal = journal if journal is not None else RunJournal(run.id)
    active_gate = _resolve_approval_gate(run, approval_gate)
    active_tools, code_bridge = _maybe_wrap_code_mode_tools(
        run,
        tools,
        sandbox=sandbox,
        journal=active_journal,
        approval_gate=active_gate,
        event_bus=event_bus,
    )
    run_trace = trace_for_run(run.id)
    completed_call_ids, completed_results_by_key = _prepare_run_start(
        run,
        active_tools,
        active_journal,
        base_revision=base_revision,
        verify_command=verify_command,
        context_engine=active_context,
        run_trace=run_trace,
    )
    trace_token = activate(run_trace)
    guard = ProtectedFilesGuard(run, sandbox, active_gate, active_journal, event_bus)
    if code_bridge is not None:
        code_bridge.set_completed_results(completed_results_by_key)
        code_bridge.guard = guard
    hook_runner, hooks_token = await _start_hooks(run, active_journal)
    start_long_run(run, active_journal, llm=llm, tools=active_tools, sandbox=sandbox)
    set_trace_context(run.id)
    tracker = CostTracker(run_id=run.id, pricing_overrides=dict(run.config.pricing_overrides))
    tracker.earlier_cost_usd = run.earlier_cost_usd
    loop_started = time.monotonic()

    llm_config = LLMConfig(
        model=run.config.model,
        temperature=run.config.temperature,
        max_tokens=run.config.max_output_tokens,
        reasoning_effort=run.config.reasoning_effort,
        thinking_mode=run.config.thinking_mode,
        thinking_budget_tokens=run.config.thinking_budget_tokens,
        thinking_level=run.config.thinking_level,
    )
    tool_definitions = active_tools.list_definitions()
    lifecycle_bus = event_bus if emit_lifecycle else None

    await _emit(
        lifecycle_bus,
        EventType.RUN_STARTED,
        run.id,
        {"task": run.task, "model": run.config.model},
    )

    try:
        await guard.begin()
        resumed_stopped = await _resume_pending_tool_calls(
            run,
            active_tools,
            sandbox,
            completed_call_ids,
            completed_results_by_key,
            journal=active_journal,
            event_bus=event_bus,
            lifecycle_bus=lifecycle_bus,
            approval_gate=active_gate,
            on_checkpoint=on_checkpoint,
            cancellation_token=cancellation_token,
            guard=guard,
        )
        if not resumed_stopped:
            await _run_loop_iterations_or_stop(
                run,
                llm,
                active_tools,
                sandbox,
                tool_definitions=tool_definitions,
                llm_config=llm_config,
                tracker=tracker,
                loop_started=loop_started,
                completed_call_ids=completed_call_ids,
                completed_results_by_key=completed_results_by_key,
                journal=active_journal,
                event_bus=event_bus,
                lifecycle_bus=lifecycle_bus,
                verify=verify,
                approval_gate=active_gate,
                on_checkpoint=on_checkpoint,
                cancellation_token=cancellation_token,
                completion_contract=completion_contract,
                context_engine=active_context,
                stream_tokens=stream_tokens,
                guard=guard,
            )

    except asyncio.CancelledError:
        await _handle_cancellation(
            run,
            on_checkpoint,
            lifecycle_bus,
            active_journal,
            cancellation_token,
        )
        interrupted = cancellation_token is not None and cancellation_token.is_interrupted
        if raise_on_cancel and not interrupted:
            raise

    except ApprovalNeededError as needed:
        await pause_for_approval(
            run, needed, active_journal, event_bus, lifecycle_bus, spent_usd=tracker.total_cost()
        )

    except Exception as exc:  # noqa: BLE001 — logged by _log_unrecoverable
        _log_unrecoverable(exc)
        _transition_and_journal(run, RunState.FAILED, active_journal, reason=str(exc))
        run.error = str(exc)
        await _emit(
            lifecycle_bus,
            EventType.RUN_FAILED,
            run.id,
            {"error": str(exc), "error_type": type(exc).__name__},
        )

    finally:
        # After Stop nobody is asked: new files are held and listed.
        await guard.finish(ask=run.state not in (RunState.CANCELLED, RunState.PAUSED))

    if run.state != RunState.PAUSED:
        run.completed_at = datetime.now(UTC)

    finish_long_run(run)
    await _end_hooks(run, active_journal, hook_runner, hooks_token)
    await _finish_trace(run, active_journal, trace_token)

    if run.state == RunState.COMPLETED:
        await _emit(
            lifecycle_bus,
            EventType.RUN_COMPLETED,
            run.id,
            {
                "iterations": run.iterations,
                "total_tokens": run.total_tokens.total_tokens,
            },
        )

    _save_summary(run, tracker)
    save_run(run)
    return run


def _save_summary(run: AgentRun, tracker: CostTracker) -> None:
    if logging.getLogger("agent_forge").isEnabledFor(logging.INFO):
        # The detailed box is a diagnostic; front ends print their own result.
        print_run_summary(run, tracker)
    save_summary(run, tracker)


def _prepare_turn_context(
    run: AgentRun,
    tool_definitions: list[Any],
    llm_config: LLMConfig,
    context_engine: ContextEngine | None,
    journal: RunJournal,
) -> tuple[list[Message], bool, int]:
    if context_engine is None:
        maybe_reset_context(run, None, journal)
        # Without a context engine the history only grows, so the run id is a
        # stable cache key: providers can reuse the prefix from the last turn.
        llm_config.cache_key = llm_config.cache_key or run.id.replace("-", "")[:32]
        return run.messages, False, estimate_messages_tokens(run.messages)
    maybe_reset_context(run, context_engine, journal)
    scoped_msg = context_engine.pop_scoped_instruction_message(run)
    if scoped_msg is not None:
        _record_message(run, scoped_msg, journal)
    assembly = context_engine.assemble(run, tool_definitions=tool_definitions)
    llm_config.cache_key = assembly.stable_prefix_hash[:32]
    llm_config.cache_breakpoint_index = assembly.cache_breakpoint_index
    if assembly.compaction_event is not None:
        journal.append(
            "context_compacted",
            assembly.compaction_event.to_dict(),
            iteration=run.iterations,
        )
    run.context_stats = context_engine.stats_dict(assembly)
    return assembly.messages, assembly.compacted_this_turn, assembly.assembled_prompt_tokens


def _select_turn_route(
    run: AgentRun,
    llm: LLMProvider,
    llm_config: LLMConfig,
    tracker: CostTracker,
    journal: RunJournal,
    *,
    estimated_tokens: int,
    consecutive_failures: int,
    remediation_attempts: int,
    last_response_id: str | None,
    active_route: str | None,
) -> tuple[ProviderCapabilities, str | None, str | None]:
    if inspect.getattr_static(llm, "select_for_turn", None) is not None:
        selector = getattr(llm, "select_for_turn", None)
        if callable(selector) and not inspect.iscoroutinefunction(selector):
            routing_ctx = TurnRoutingContext(
                task=run.task,
                iteration=run.iterations,
                estimated_prompt_tokens=estimated_tokens,
                consecutive_failures=consecutive_failures,
                is_remediation=remediation_attempts > 0,
                spent_cost_usd=tracker.total_cost(),
                max_cost_usd=run.config.max_cost_usd,
                spent_tokens=run.total_tokens.budget_tokens,
                max_tokens_per_run=run.config.max_tokens_per_run,
            )
            decision = selector(routing_ctx)
            if isinstance(decision, RoutingDecision):
                llm_config.model = decision.candidate.model
                if active_route is not None and active_route != decision.candidate.profile_name:
                    last_response_id = None
                active_route = decision.candidate.profile_name
                journal.append("route_selected", decision.to_dict(), iteration=run.iterations)
                return decision.candidate.capabilities, last_response_id, active_route
    return query_provider_capabilities(llm, llm_config.model), last_response_id, active_route


def _update_consecutive_failures(
    run: AgentRun,
    call_count: int,
    previous_failures: int,
) -> int:
    if call_count <= 0:
        return previous_failures
    recent = run.tool_invocations[-call_count:]
    if any(inv.result.exit_code != 0 for inv in recent):
        return previous_failures + 1
    return 0


def _sync_turn_context_window(
    context_engine: ContextEngine | None,
    provider_caps: ProviderCapabilities,
) -> None:
    if context_engine is not None:
        context_engine.sync_context_window(provider_caps.max_context_tokens)


def _merge_stream_tool_call(acc: list[ToolCall], tc: ToolCall) -> None:
    target = next((item for item in acc if tc.id and item.id == tc.id), None)
    if target is None and not tc.name and acc:
        target = acc[-1]
    if target is None:
        if tc.name:
            acc.append(
                ToolCall(
                    id=tc.id,
                    name=tc.name,
                    arguments=dict(tc.arguments),
                    thought_signature=tc.thought_signature,
                )
            )
        return
    if tc.name:
        target.name = tc.name
    if tc.arguments:
        target.arguments.update(tc.arguments)
    if tc.thought_signature is not None:
        target.thought_signature = tc.thought_signature


def _has_usage(usage: TokenUsage) -> bool:
    return bool(
        usage.total_tokens
        or usage.prompt_tokens
        or usage.completion_tokens
        or usage.reported_cost_usd is not None
    )


class _StreamAccumulator:
    """Assemble streamed :class:`LLMResponse` chunks into a single turn response."""

    def __init__(self, default_model: str) -> None:
        self.model = default_model
        self.content_parts: list[str] = []
        self.tool_calls: list[ToolCall] = []
        self.reasoning_blocks: list[dict[str, Any]] = []
        self.usage = TokenUsage(0, 0, 0)
        self.finish_reason = ""
        self.reported_model: str | None = None
        self.upstream_provider: str | None = None
        self.native_finish_reason: str | None = None
        self.response_id: str | None = None
        self.context_tokens: int | None = None
        self.saw_chunk = False

    def ingest(self, chunk: LLMResponse) -> str | None:
        self.saw_chunk = True
        self.model = chunk.model or self.model
        self.reported_model = chunk.reported_model or self.reported_model
        self.upstream_provider = chunk.upstream_provider or self.upstream_provider
        self.native_finish_reason = chunk.native_finish_reason or self.native_finish_reason
        self.response_id = chunk.response_id or self.response_id
        self.finish_reason = chunk.finish_reason or self.finish_reason
        self.context_tokens = chunk.context_tokens or self.context_tokens
        for tc in chunk.tool_calls:
            _merge_stream_tool_call(self.tool_calls, tc)
        if chunk.reasoning_blocks:
            self.reasoning_blocks.extend(chunk.reasoning_blocks)
        if _has_usage(chunk.usage):
            self.usage = chunk.usage
        if chunk.content:
            self.content_parts.append(chunk.content)
            return chunk.content
        return None

    def build(self) -> LLMResponse:
        resolved_finish = "tool_calls" if self.tool_calls else (self.finish_reason or "stop")
        return LLMResponse(
            content="".join(self.content_parts) if self.content_parts else None,
            tool_calls=self.tool_calls,
            usage=self.usage,
            model=self.model,
            finish_reason=resolved_finish,
            reported_model=self.reported_model,
            upstream_provider=self.upstream_provider,
            native_finish_reason=self.native_finish_reason,
            response_id=self.response_id,
            reasoning_blocks=self.reasoning_blocks,
            context_tokens=self.context_tokens,
        )


def _raise_cut_off_cap(
    response: LLMResponse, llm_config: LLMConfig, journal: RunJournal, iteration: int
) -> bool:
    """Raise the output cap once a reply is cut off, and say whether it was raised.

    A reply cut off at ``max_tokens`` is never recorded or run: its tool call
    may be incomplete, and history stays append-only. The same request goes
    out again with a higher cap, which then holds for the rest of the run.
    Past the ceiling, or when the provider already continued the reply, the
    reply is kept and the model is asked to go on.
    """
    if response.finish_reason != "length" or response.tool_calls:
        return False
    if llm_config.max_tokens >= MAX_STEP_OUTPUT_TOKENS:
        return False
    previous = llm_config.max_tokens
    llm_config.max_tokens = min(previous * 2, MAX_STEP_OUTPUT_TOKENS)
    journal.append(
        "output_cap_raised",
        {"from": previous, "to": llm_config.max_tokens},
        iteration=iteration,
    )
    logger.info("output_cap_raised", previous=previous, new=llm_config.max_tokens)
    return True


_CUT_OFF_NUDGE = (
    "Your last reply stopped before it finished. Continue from where you stopped, "
    "and keep each step short."
)


def _record_acting_turn(run: AgentRun, response: LLMResponse, journal: RunJournal) -> None:
    """Record an assistant turn that did not finish the run.

    A turn without tool calls here was cut off, for example at the output token
    limit. A request must not end on an assistant turn, so a user turn asking
    the model to go on follows it.
    """
    _record_message(
        run,
        Message(
            role=Role.ASSISTANT,
            content=response.content or "",
            tool_calls=response.tool_calls,
            reasoning_blocks=response.reasoning_blocks or None,
            response_id=response.response_id,
        ),
        journal,
    )
    if not response.tool_calls:
        _record_message(run, Message(role=Role.USER, content=_CUT_OFF_NUDGE), journal)


async def _invoke_llm(
    llm: LLMProvider,
    prompt_messages: list[Message],
    tool_definitions: list[Any],
    llm_config: LLMConfig,
    *,
    stream_tokens: bool,
    event_bus: EventBus | None,
    run_id: str,
    iteration: int,
) -> LLMResponse:
    if not stream_tokens:
        return await llm.complete(
            messages=prompt_messages,
            tools=tool_definitions,
            config=llm_config,
        )

    acc = _StreamAccumulator(llm_config.model)
    try:
        stream_iter = llm.stream(prompt_messages, tools=tool_definitions, config=llm_config)
        if inspect.iscoroutine(stream_iter):
            stream_iter.close()
        elif hasattr(stream_iter, "__aiter__"):
            async for chunk in stream_iter:
                if chunk.progress:
                    await _emit(
                        event_bus,
                        EventType.ASSISTANT_PROGRESS,
                        run_id,
                        {"text": chunk.progress, "iteration": iteration},
                    )
                delta = acc.ingest(chunk)
                if delta:
                    await _emit(
                        event_bus,
                        EventType.ASSISTANT_DELTA,
                        run_id,
                        {"delta": delta, "iteration": iteration},
                    )
    except NotImplementedError:
        acc.saw_chunk = False

    if not acc.saw_chunk:
        fallback = await llm.complete(
            messages=prompt_messages,
            tools=tool_definitions,
            config=llm_config,
        )
        if fallback.content:
            await _emit(
                event_bus,
                EventType.ASSISTANT_DELTA,
                run_id,
                {"delta": fallback.content, "iteration": iteration},
            )
        return fallback

    return acc.build()


async def _invoke_llm_unless_stopped(
    run: AgentRun,
    llm: LLMProvider,
    prompt_messages: list[Message],
    tool_definitions: list[Any],
    llm_config: LLMConfig,
    *,
    stream_tokens: bool,
    event_bus: EventBus | None,
    cancellation_token: CancellationToken | None,
) -> LLMResponse:
    """Call the model; raise :class:`StopRequested` as soon as Stop arrives.

    Stop must not wait for a slow or hung model call to time out. ``react_loop``
    turns the exception into the usual cooperative cancel or pause.
    """
    return await await_unless_stopped(
        _invoke_llm(
            llm,
            prompt_messages,
            tool_definitions,
            llm_config,
            stream_tokens=stream_tokens,
            event_bus=event_bus,
            run_id=run.id,
            iteration=run.iterations,
        ),
        cancellation_token,
    )


def _refusal_fallback_model(run: AgentRun, llm: LLMProvider, llm_config: LLMConfig) -> str:
    """Return the model to retry on after a refusal, or "" when there is none.

    Only once per run, and not under a router: the router picks each turn's
    model itself.
    """
    fallback = (run.config.refusal_fallback or "").strip()
    if not fallback or fallback == llm_config.model:
        return ""
    if inspect.getattr_static(llm, "select_for_turn", None) is not None:
        return ""
    return fallback


async def _invoke_with_refusal_fallback(
    run: AgentRun,
    llm: LLMProvider,
    prompt_messages: list[Message],
    tool_definitions: list[Any],
    llm_config: LLMConfig,
    *,
    journal: RunJournal,
    stream_tokens: bool,
    event_bus: EventBus | None,
    cancellation_token: CancellationToken | None,
) -> LLMResponse:
    """Call the model; after a refusal, retry once on ``refusal_fallback``.

    The fallback model then serves the rest of the run. Reasoning blocks from
    the first model are dropped, since another model cannot read them.
    """
    call = functools.partial(
        _invoke_llm_unless_stopped,
        run,
        llm,
        prompt_messages,
        tool_definitions,
        llm_config,
        stream_tokens=stream_tokens,
        event_bus=event_bus,
        cancellation_token=cancellation_token,
    )
    try:
        return await call()
    except LLMRefusalError as exc:
        fallback = _refusal_fallback_model(run, llm, llm_config)
        if not fallback:
            raise
        data: dict[str, object] = {"from": llm_config.model, "to": fallback, "reason": str(exc)}
        llm_config.model = fallback
        for message in (*run.messages, *prompt_messages):
            message.reasoning_blocks = None
        journal.append("model_fallback", data, iteration=run.iterations)
        logger.warning("model_fallback", **data)
        await _emit(event_bus, EventType.MODEL_FALLBACK, run.id, data)
        return await call()


async def _run_loop_iterations_or_stop(
    run: AgentRun,
    *args: Any,
    cancellation_token: CancellationToken | None,
    on_checkpoint: Callable[[AgentRun], Awaitable[None]] | None,
    lifecycle_bus: EventBus | None,
    journal: RunJournal,
    **kwargs: Any,
) -> None:
    """Run the loop; end it as a cooperative cancel or pause when Stop cuts a model call."""
    try:
        await _run_loop_iterations(
            run,
            *args,
            cancellation_token=cancellation_token,
            on_checkpoint=on_checkpoint,
            lifecycle_bus=lifecycle_bus,
            journal=journal,
            **kwargs,
        )
    except StopRequested:
        await _check_cooperative_cancel(
            run,
            cancellation_token,
            on_checkpoint,
            lifecycle_bus,
            journal=journal,
        )


async def _run_loop_iterations(
    run: AgentRun,
    llm: LLMProvider,
    tools: ToolRegistry,
    sandbox: Sandbox,
    *,
    tool_definitions: list[Any],
    llm_config: LLMConfig,
    tracker: CostTracker,
    loop_started: float,
    completed_call_ids: set[str],
    completed_results_by_key: dict[str, ToolResult],
    journal: RunJournal,
    event_bus: EventBus | None,
    lifecycle_bus: EventBus | None,
    verify: Callable[[], Awaitable[VerificationResult]] | None,
    approval_gate: ApprovalGate | None,
    on_checkpoint: Callable[[AgentRun], Awaitable[None]] | None,
    cancellation_token: CancellationToken | None,
    completion_contract: CompletionContract | None = None,
    context_engine: ContextEngine | None = None,
    stream_tokens: bool = False,
    guard: ProtectedFilesGuard | None = None,
) -> None:
    remediation_attempts = 0
    stop_state = {"continuations": 0}
    consecutive_failures = 0
    last_response_id: str | None = None
    active_route: str | None = None
    while run.iterations < run.config.max_iterations:
        if await _check_cooperative_cancel(
            run,
            cancellation_token,
            on_checkpoint,
            lifecycle_bus,
            journal=journal,
        ):
            return
        run.iterations += 1
        update_iteration(run.iterations)
        logger.info(
            "iteration_started",
            iteration=run.iterations,
            max_iterations=run.config.max_iterations,
        )
        await _emit(
            event_bus,
            EventType.ITERATION_STARTED,
            run.id,
            {"iteration": run.iterations, "max_iterations": run.config.max_iterations},
        )

        # 1. REASON — prepare context, negotiate capabilities/routing, call LLM
        prompt_messages, compacted_now, est_tokens = _prepare_turn_context(
            run,
            tool_definitions,
            llm_config,
            context_engine,
            journal,
        )
        provider_caps, last_response_id, active_route = _select_turn_route(
            run,
            llm,
            llm_config,
            tracker,
            journal,
            estimated_tokens=est_tokens,
            consecutive_failures=consecutive_failures,
            remediation_attempts=remediation_attempts,
            last_response_id=last_response_id,
            active_route=active_route,
        )
        _sync_turn_context_window(context_engine, provider_caps)
        if compacted_now or not provider_caps.stateful_response_ids:
            last_response_id = None
        llm_config.parallel_tool_calls = provider_caps.parallel_tool_calls
        # None when the provider is stateless or the context was just compacted.
        llm_config.previous_response_id = last_response_id
        resumes = TurnResumes(run, llm_config, tracker, journal, loop_started=loop_started)
        llm_config.allow_resume = resumes if run.config.resume_cut_off_replies else None
        response = await _invoke_with_refusal_fallback(
            run,
            llm,
            prompt_messages,
            tool_definitions,
            llm_config,
            journal=journal,
            stream_tokens=stream_tokens,
            event_bus=event_bus,
            cancellation_token=cancellation_token,
        )
        run.total_tokens = run.total_tokens + response.usage
        tracker.record(
            response.usage,
            response.model or llm_config.model,
            reported_model=response.reported_model,
            upstream_provider=response.upstream_provider,
        )
        _record_llm_response(response, journal, run.iterations)
        last_response_id = (
            response.response_id
            if provider_caps.stateful_response_ids and response.response_id
            else None
        )

        await _emit(
            event_bus,
            EventType.TOKEN_USAGE,
            run.id,
            {
                **_build_token_usage_payload(response),
                "run": _run_meter(
                    run,
                    tracker,
                    response,
                    elapsed_seconds=time.monotonic() - loop_started,
                    context_engine=context_engine,
                ),
            },
        )

        # 2. CHECK BUDGET & INTERRUPT
        if await _check_budget(
            run,
            tracker,
            time.monotonic() - loop_started,
            on_checkpoint,
            event_bus,
            lifecycle_bus,
            journal=journal,
        ) or await _check_cooperative_cancel(
            run,
            cancellation_token,
            on_checkpoint,
            lifecycle_bus,
            journal=journal,
        ):
            return

        cap_raised = _raise_cut_off_cap(response, llm_config, journal, run.iterations)
        if cap_raised and not resumes.count:
            continue

        # 3. CHECK COMPLETION
        if response.finish_reason == "stop" and not response.tool_calls:
            # The check may run for many minutes, so Stop ends it too.
            outcome = await await_unless_stopped(
                _complete_turn(
                    run,
                    response,
                    verify,
                    lifecycle_bus,
                    journal,
                    sandbox=sandbox,
                    completion_contract=completion_contract,
                    remediation_attempts=remediation_attempts,
                    stop_state=stop_state,
                ),
                cancellation_token,
            )
            if outcome == "done":
                return
            remediation_attempts += int(outcome == "remediate")
            continue

        # 4. ACT — record message then execute tool calls with per-step journaling
        _record_acting_turn(run, response, journal)

        stopped = await _execute_tool_batch(
            run,
            tools,
            sandbox,
            list(enumerate(response.tool_calls)),
            completed_call_ids,
            completed_results_by_key,
            journal=journal,
            event_bus=event_bus,
            lifecycle_bus=lifecycle_bus,
            approval_gate=approval_gate,
            on_checkpoint=on_checkpoint,
            cancellation_token=cancellation_token,
            allow_parallel_tools=provider_caps.parallel_tool_calls,
            guard=guard,
        )
        if stopped or await _stop_on_refusals(run, journal, on_checkpoint, event_bus):
            return
        _append_status_line(run, tracker, time.monotonic() - loop_started)
        consecutive_failures = _update_consecutive_failures(
            run,
            len(response.tool_calls),
            consecutive_failures,
        )

        await _emit(
            event_bus,
            EventType.ITERATION_COMPLETED,
            run.id,
            {"iteration": run.iterations},
        )
        if not response.tool_calls:
            await _emit_checkpoint(run, on_checkpoint, event_bus, journal=journal)

    # Loop exhausted without breaking → max iterations
    logger.warning(
        "max_iterations_reached",
        max_iterations=run.config.max_iterations,
    )
    _transition_and_journal(run, RunState.TIMEOUT, journal, reason="Max iterations reached")
    run.error = "Max iterations reached"


def _append_status_line(run: AgentRun, tracker: CostTracker, elapsed_seconds: float) -> None:
    """Follow the step's tool results with the run's usage against its limits (#503).

    The line is a harness note on the last result, never part of its content:
    adapters send it as its own text where they can. Interactive sessions
    turn it off (``usage_notes``).
    """
    if not run.config.usage_notes:
        return
    if not run.messages or run.messages[-1].role != Role.TOOL:
        return
    run.messages[-1].note = status_line(
        run.config,
        step=run.iterations,
        tokens=run.total_tokens.budget_tokens,
        cost_usd=tracker.total_cost(),
        elapsed_seconds=elapsed_seconds,
    )


async def _complete_turn(
    run: AgentRun,
    response: LLMResponse,
    verify: Callable[[], Awaitable[VerificationResult]] | None,
    event_bus: EventBus | None,
    journal: RunJournal,
    *,
    sandbox: Sandbox,
    completion_contract: CompletionContract | None,
    remediation_attempts: int,
    stop_state: dict[str, int],
) -> str:
    """Record the final answer, run ``stop`` hooks, then the completion contract.

    Returns:
        ``done`` when the run ended, ``hook`` when a stop hook sent the model back
        to work, ``remediate`` when the contract asked for another attempt.
    """
    _record_message(
        run,
        Message(
            role=Role.ASSISTANT,
            content=response.content or "",
            reasoning_blocks=response.reasoning_blocks or None,
            response_id=response.response_id,
        ),
        journal,
    )
    if await _stop_hook_continues(run, response.content or "", journal, stop_state):
        return "hook"
    terminal = await _finish_run(
        run,
        verify,
        event_bus,
        journal,
        sandbox=sandbox,
        completion_contract=completion_contract,
        remediation_attempts=remediation_attempts,
    )
    return "done" if terminal else "remediate"


def _default_contract(run: AgentRun, verify: Any) -> CompletionContract | None:
    """The contract a verified run gets when none was given: by result kind."""
    if verify is None:
        return None
    if run.verification is not None and run.verification.kind == "artifacts":
        return artifact_task_contract()
    return coding_fix_contract(has_verifier=True)


async def _finish_run(
    run: AgentRun,
    verify: Callable[[], Awaitable[VerificationResult]] | None,
    event_bus: EventBus | None,
    journal: RunJournal,
    *,
    sandbox: Sandbox,
    completion_contract: CompletionContract | None,
    remediation_attempts: int,
) -> bool:
    if verify is not None:
        run.verification = await verify()
        journal.append(
            "verification_recorded",
            {
                "base_revision": run.verification.base_revision,
                "reason": run.verification.reason,
                "passed": run.verification.passed,
                "command": run.verification.command,
                "exit_code": run.verification.exit_code,
                "patch": run.verification.patch,
                "stdout": run.verification.stdout,
                "stderr": run.verification.stderr,
                "kind": run.verification.kind,
                "sandbox": run.verification.sandbox,
                "artifacts": run.verification.artifact_manifest(),
                "integrity": asdict(run.verification.integrity)
                if run.verification.integrity is not None
                else None,
                "original_tests": asdict(run.verification.original_tests)
                if run.verification.original_tests is not None
                else None,
                "spec": asdict(run.verification.spec) if run.verification.spec else None,
                "named_like_command": asdict(run.verification.named_like_command)
                if run.verification.named_like_command
                else None,
                "notes": run.verification.notes,
            },
            iteration=run.iterations,
        )

    active_contract = extend_contract(completion_contract or _default_contract(run, verify), run)
    if active_contract is None:
        _transition_and_journal(run, RunState.COMPLETED, journal, reason="completed")
        return True

    evaluation = await active_contract.evaluate(
        ContractContext(
            run=run,
            sandbox=sandbox,
            workspace_path=Path(run.repo_path) if run.repo_path else None,
            verification=run.verification,
            extra={"journal_dir": str(journal.path.parent)},
        ),
        attempt=remediation_attempts + 1,
    )
    run.contract_evaluation = evaluation
    journal.append(
        "contract_evaluated", evaluation.model_dump(mode="json"), iteration=run.iterations
    )

    if evaluation.passed:
        _transition_and_journal(run, RunState.COMPLETED, journal, reason="completed")
        return True

    if (
        remediation_attempts < active_contract.max_remediation_attempts
        and run.iterations < run.config.max_iterations
    ):
        _record_message(
            run,
            Message(role=Role.USER, content=active_contract.build_remediation_message(evaluation)),
            journal,
        )
        return False

    run.error = (
        run.verification.reason
        if run.verification is not None and not run.verification.passed
        else evaluation.summary_reason
    )
    _transition_and_journal(run, RunState.VERIFICATION_FAILED, journal, reason=run.error)
    await _emit(
        event_bus,
        EventType.RUN_FAILED,
        run.id,
        {
            "state": RunState.VERIFICATION_FAILED.value,
            "error": run.error,
            "contract_id": evaluation.contract_id,
            "unmet_clauses": [
                clause.model_dump(mode="json") for clause in evaluation.unmet_clauses
            ],
        },
    )
    return True


def _build_initial_system_prompt(
    run: AgentRun,
    tools: ToolRegistry,
    context_engine: ContextEngine | None,
) -> str:
    if run.config.system_prompt:
        return run.config.system_prompt
    tool_defs = tools.list_definitions()
    if context_engine is None:
        return build_system_prompt(run.task, tool_defs)
    instructions, repo_map = context_engine.prepare_initial_context()
    return build_system_prompt(
        run.task,
        tool_defs,
        repo_instructions=instructions.rendered or None,
        repo_map=repo_map.rendered or None,
        scoped_instructions=context_engine.task_scoped_instructions_rendered or None,
    )


def _add_limits_note(run: AgentRun) -> None:
    """Keep this turn's limits at the end of a carried-over system prompt (#503)."""
    first = run.messages[0] if run.messages else None
    if first is not None and first.role == Role.SYSTEM:
        first.content = append_note(first.content, limits_note(run.config))


def _prepare_run_start(
    run: AgentRun,
    tools: ToolRegistry,
    journal: RunJournal,
    *,
    base_revision: str = "",
    verify_command: str | None = None,
    context_engine: ContextEngine | None = None,
    run_trace: RunTrace | None = None,
) -> tuple[set[str], dict[str, ToolResult]]:
    initial_state = run.state
    if initial_state == RunState.PENDING:
        journal.reset()
        prior_entries = False
    else:
        prior_entries = journal.entry_count > 0
    start_data: dict[str, Any] = {
        "task": run.task,
        "model": run.config.model,
        "initial_state": initial_state.value,
        "resumed": initial_state != RunState.PENDING,
        "base_revision": base_revision,
        "verify_command": verify_command,
        "provider": run.config.provider,
        "trace": run_trace.to_dict() if run_trace is not None else None,
    }
    if initial_state == RunState.PENDING:
        journal.append("run_started", start_data, iteration=run.iterations)
        _transition_and_journal(run, RunState.RUNNING, journal, reason="run_started")
    elif initial_state == RunState.PAUSED:
        journal.append("run_started", start_data, iteration=run.iterations)
        _transition_and_journal(run, RunState.RUNNING, journal, reason="resumed")
    elif initial_state == RunState.RUNNING:
        journal.append("run_started", start_data, iteration=run.iterations)
        journal.append(
            "run_interrupted",
            {
                "source": "crash_recovery",
                "state": RunState.PAUSED.value,
                "reason": "Recovered after unexpected termination",
                "recoverable": True,
            },
            iteration=run.iterations,
        )
        journal.append(
            "state_transition",
            {
                "from_state": RunState.RUNNING.value,
                "to_state": RunState.PAUSED.value,
                "reason": "crash_recovery",
            },
            iteration=run.iterations,
        )
        journal.append(
            "state_transition",
            {
                "from_state": RunState.PAUSED.value,
                "to_state": RunState.RUNNING.value,
                "reason": "resumed",
            },
            iteration=run.iterations,
        )
    else:
        _transition_and_journal(run, RunState.RUNNING, journal, reason="invalid_transition")

    run.error = None
    if run.messages and initial_state == RunState.PENDING:
        _add_limits_note(run)
    if not run.messages:
        system_content = append_note(
            _build_initial_system_prompt(run, tools, context_engine), limits_note(run.config)
        )
        _record_message(run, Message(role=Role.SYSTEM, content=system_content), journal)
        _record_message(
            run,
            Message(
                role=Role.USER,
                content=run.task,
                images=list(run.task_images) or None,
            ),
            journal,
        )
    elif not prior_entries:
        for idx, msg in enumerate(run.messages):
            journal.append(
                "message_recorded",
                _serialize_message_payload(msg, index=idx),
                iteration=run.iterations,
            )

    save_run(run)
    by_key, _ = (
        journal.completed_action_results() if initial_state != RunState.PENDING else ({}, {})
    )
    completed_call_ids = {
        msg.tool_call_id for msg in run.messages if msg.role == Role.TOOL and msg.tool_call_id
    }
    return completed_call_ids, by_key


async def _handle_cancellation(
    run: AgentRun,
    on_checkpoint: Callable[[AgentRun], Awaitable[None]] | None,
    lifecycle_bus: EventBus | None,
    journal: RunJournal,
    cancellation_token: CancellationToken | None,
) -> None:
    interrupted = cancellation_token is not None and cancellation_token.is_interrupted
    source = "signal_interrupt" if interrupted else "task_cancelled"
    reason = (
        cancellation_token.reason
        if interrupted and cancellation_token is not None and cancellation_token.reason
        else "Run paused due to cancellation"
    )
    journal.append(
        "run_interrupted",
        {
            "source": source,
            "state": RunState.PAUSED.value,
            "reason": reason,
            "recoverable": True,
        },
        iteration=run.iterations,
    )
    if run.state == RunState.RUNNING:
        _transition_and_journal(run, RunState.PAUSED, journal, reason=reason)
    run.error = reason
    if on_checkpoint is not None:
        await on_checkpoint(run)
        journal.append(
            "checkpoint_saved",
            {"iteration": run.iterations, "state": run.state.value},
            iteration=run.iterations,
        )
    else:
        save_run(run)
    await _emit(
        lifecycle_bus,
        EventType.RUN_PAUSED,
        run.id,
        {"iteration": run.iterations, "reason": reason},
    )


async def _stop_on_refusals(
    run: AgentRun,
    journal: RunJournal,
    on_checkpoint: Callable[[AgentRun], Awaitable[None]] | None,
    event_bus: EventBus | None,
) -> bool:
    """End the run once too many of its actions were refused."""
    reason = run.refusals.stop_reason()
    if not reason:
        return False
    _transition_and_journal(run, RunState.TIMEOUT, journal, reason=reason)
    run.error = reason
    await _emit_checkpoint(run, on_checkpoint, event_bus, journal=journal)
    return True


async def _check_budget(
    run: AgentRun,
    tracker: CostTracker,
    elapsed_seconds: float,
    on_checkpoint: Callable[[AgentRun], Awaitable[None]] | None,
    event_bus: EventBus | None,
    lifecycle_bus: EventBus | None,
    *,
    journal: RunJournal,
) -> bool:
    decision = run_budget_policy(run).evaluate(
        total_tokens=run.total_tokens.budget_tokens,
        total_cost_usd=tracker.total_cost(),
        elapsed_seconds=elapsed_seconds,
    )
    if not decision.exceeded:
        return False

    logger.warning(
        "budget_exceeded",
        dimension=decision.dimension,
        current=decision.current,
        limit=decision.limit,
        action=decision.action,
    )
    await _emit(
        event_bus,
        EventType.BUDGET_EXCEEDED,
        run.id,
        {
            "dimension": decision.dimension,
            "current": decision.current,
            "limit": decision.limit,
            "action": decision.action,
            "reason": decision.reason,
            "iteration": run.iterations,
        },
    )
    if decision.action == "pause":
        _transition_and_journal(run, RunState.PAUSED, journal, reason=decision.reason)
        run.error = decision.reason
        await _emit_checkpoint(run, on_checkpoint, event_bus, journal=journal)
        await _emit(
            lifecycle_bus,
            EventType.RUN_PAUSED,
            run.id,
            {"iteration": run.iterations, "reason": decision.reason},
        )
        return True

    _transition_and_journal(run, RunState.TIMEOUT, journal, reason=decision.reason)
    run.error = decision.reason
    return True


async def _start_hooks(
    run: AgentRun, journal: RunJournal
) -> tuple[HookRunner | None, contextvars.Token[HookRunner | None]]:
    """Activate the run's hooks for this task and run ``session_start``."""
    runner = (
        HookRunner.from_specs(run.config.hooks, cwd=run.repo_path or None, run_id=run.id)
        if run.config.hooks
        else None
    )
    token = set_active_hooks(runner)
    if runner is not None:
        decisions = await runner.run_lifecycle(
            "session_start", {"task": run.task, "model": run.config.model}
        )
        _journal_hook_decisions(journal, run, decisions)
    return runner, token


async def _end_hooks(
    run: AgentRun,
    journal: RunJournal,
    runner: HookRunner | None,
    token: contextvars.Token[HookRunner | None],
) -> None:
    """Run ``session_end`` and restore the previously active hooks."""
    try:
        if runner is not None:
            decisions = await runner.run_lifecycle(
                "session_end", {"state": run.state.value, "error": run.error or ""}
            )
            _journal_hook_decisions(journal, run, decisions)
    finally:
        reset_active_hooks(token)


async def _finish_trace(
    run: AgentRun,
    journal: RunJournal,
    token: contextvars.Token[RunTrace | None],
) -> None:
    """Restore the parent run's trace and export this run's spans when enabled."""
    deactivate(token)
    if not run.config.otel_enabled or run.state == RunState.PAUSED:
        return  # a paused run exports once, when it finally ends
    try:
        from agent_forge.observability.otel import export_run_journal

        await asyncio.to_thread(
            export_run_journal,
            journal.load(),
            provider=run.config.provider,
            capture_content=run.config.otel_capture_content,
        )
    except Exception as exc:  # noqa: BLE001 — telemetry must never fail a run
        logger.warning("otel_export_failed", error=str(exc), error_type=type(exc).__name__)


async def _stop_hook_continues(
    run: AgentRun, last_message: str, journal: RunJournal, state: dict[str, int]
) -> bool:
    """Run ``stop`` hooks; on a block, queue the reason and keep the loop going."""
    hooks = active_hooks()
    if hooks is None or not hooks.has("stop") or state["continuations"] >= MAX_STOP_CONTINUATIONS:
        return False
    if run.iterations >= run.config.max_iterations:
        return False
    decision = await hooks.run_stop(last_message, stop_hook_active=state["continuations"] > 0)
    if decision is None:
        return False
    state["continuations"] += 1
    _journal_hook_decisions(journal, run, [decision])
    _record_message(
        run,
        Message(
            role=Role.USER,
            content=(
                f"A stop check ({decision.hook}) did not pass, so the task is not done yet: "
                f"{decision.reason or 'no reason given'}"
            ),
        ),
        journal,
    )
    return True
