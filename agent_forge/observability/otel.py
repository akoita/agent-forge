"""Export a run's journal as OpenTelemetry GenAI spans (#288).

The journal is the source of truth, so spans are built from it after the run
ends: one ``invoke_agent`` span for the run, a ``chat`` span per model call and
an ``execute_tool`` span per tool call, with the timestamps the journal
recorded. Building spans (:func:`spans_from_journal`) needs no extra package;
exporting them needs the ``[otel]`` extra.

Message content stays out of spans unless ``capture_content`` is set.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from agent_forge.observability import genai_semconv as sc
from agent_forge.observability.trace_context import derive_id

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_forge.agent.journal import JournalEntry

_MAX_CONTENT = 8_192
_FAILED_STATES = frozenset({"failed", "timeout", "verification_failed", "cancelled"})


@dataclass
class SpanRecord:
    """One span to export, with fixed ids and times."""

    name: str
    kind: str  # "internal" or "client"
    trace_id: str
    span_id: str
    parent_span_id: str
    start_ns: int
    end_ns: int
    attributes: dict[str, Any] = field(default_factory=dict)
    error: str = ""


def _ns(timestamp: str) -> int:
    return int(datetime.fromisoformat(timestamp).timestamp() * 1_000_000_000)


def _clip(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text[:_MAX_CONTENT]


def spans_from_journal(
    entries: Sequence[JournalEntry],
    *,
    provider: str,
    capture_content: bool = False,
) -> list[SpanRecord]:
    """Build the span tree for one run from its journal entries.

    Args:
        entries: The run's journal, in order. Its ``run_started`` entry carries
            the trace ids (``data["trace"]``); without them the run gets its own
            trace.
        provider: Model provider name for ``gen_ai.provider.name``.
        capture_content: Add model output and tool arguments and results.

    Returns:
        The run span first, then model and tool spans in order.
    """
    if not entries:
        return []
    run_span = _run_span(entries, provider)
    spans = [run_span]
    input_tokens = output_tokens = 0
    previous_ns = run_span.start_ns
    requested_at: dict[str, int] = {}
    for entry in entries:
        now = _ns(entry.timestamp)
        if entry.kind == "llm_response":
            chat = _chat_span(entry, run_span, provider, previous_ns, now, capture_content)
            input_tokens += chat.attributes[sc.USAGE_INPUT_TOKENS]
            output_tokens += chat.attributes[sc.USAGE_OUTPUT_TOKENS]
            spans.append(chat)
        elif entry.kind == "action_requested":
            requested_at[str(entry.data.get("tool_call_id") or "")] = now
        elif entry.kind == "action_result":
            call_id = str(entry.data.get("tool_call_id") or "")
            start_ns = requested_at.pop(call_id, previous_ns)
            spans.append(_tool_span(entry, run_span, start_ns, now, capture_content))
        previous_ns = now
    run_span.attributes[sc.USAGE_INPUT_TOKENS] = input_tokens
    run_span.attributes[sc.USAGE_OUTPUT_TOKENS] = output_tokens
    return spans


def _run_span(entries: Sequence[JournalEntry], provider: str) -> SpanRecord:
    run_id = entries[0].run_id
    started = next((e for e in entries if e.kind == "run_started"), entries[0])
    trace = started.data.get("trace") or {}
    final_state = next(
        (str(e.data.get("to_state")) for e in reversed(entries) if e.kind == "state_transition"),
        "",
    )
    return SpanRecord(
        name=f"{sc.OP_INVOKE_AGENT} {sc.AGENT_FORGE_AGENT_NAME}",
        kind="internal",
        trace_id=str(trace.get("trace_id") or derive_id(f"trace:{run_id}", length=32)),
        span_id=str(trace.get("span_id") or derive_id(f"span:{run_id}", length=16)),
        parent_span_id=str(trace.get("parent_span_id") or ""),
        start_ns=_ns(started.timestamp),
        end_ns=_ns(entries[-1].timestamp),
        attributes={
            sc.OPERATION_NAME: sc.OP_INVOKE_AGENT,
            sc.PROVIDER_NAME: provider,
            sc.AGENT_NAME: sc.AGENT_FORGE_AGENT_NAME,
            sc.AGENT_ID: run_id,
            sc.CONVERSATION_ID: run_id,
            sc.REQUEST_MODEL: str(started.data.get("model") or ""),
            "agent_forge.run.state": final_state,
        },
        error=final_state if final_state in _FAILED_STATES else "",
    )


def _chat_span(
    entry: JournalEntry,
    run_span: SpanRecord,
    provider: str,
    start_ns: int,
    end_ns: int,
    capture_content: bool,
) -> SpanRecord:
    usage = entry.data.get("usage") or {}
    request_model = str(run_span.attributes[sc.REQUEST_MODEL])
    response_model = str(entry.data.get("model") or request_model)
    attributes: dict[str, Any] = {
        sc.OPERATION_NAME: sc.OP_CHAT,
        sc.PROVIDER_NAME: provider,
        sc.REQUEST_MODEL: request_model,
        sc.RESPONSE_MODEL: response_model,
        sc.CONVERSATION_ID: entry.run_id,
        sc.USAGE_INPUT_TOKENS: int(usage.get("prompt_tokens") or 0),
        sc.USAGE_OUTPUT_TOKENS: int(usage.get("completion_tokens") or 0),
        sc.RESPONSE_FINISH_REASONS: [str(entry.data.get("finish_reason") or "")],
    }
    if capture_content:
        message = {
            "role": "assistant",
            "content": entry.data.get("content") or "",
            "tool_calls": entry.data.get("tool_calls") or [],
        }
        attributes[sc.OUTPUT_MESSAGES] = _clip([message])
    return SpanRecord(
        name=f"{sc.OP_CHAT} {response_model}",
        kind="client",
        trace_id=run_span.trace_id,
        span_id=derive_id(f"chat:{entry.run_id}:{entry.seq}", length=16),
        parent_span_id=run_span.span_id,
        start_ns=start_ns,
        end_ns=end_ns,
        attributes=attributes,
    )


def _tool_span(
    entry: JournalEntry,
    run_span: SpanRecord,
    start_ns: int,
    end_ns: int,
    capture_content: bool,
) -> SpanRecord:
    result = entry.data.get("result") or {}
    tool_name = str(entry.data.get("tool_name") or "")
    exit_code = int(result.get("exit_code") or 0)
    attributes: dict[str, Any] = {
        sc.OPERATION_NAME: sc.OP_EXECUTE_TOOL,
        sc.TOOL_NAME: tool_name,
        sc.TOOL_CALL_ID: str(entry.data.get("tool_call_id") or ""),
        sc.TOOL_TYPE: "function",
        "agent_forge.tool.exit_code": exit_code,
        "agent_forge.tool.reused": bool(entry.data.get("reused")),
    }
    if capture_content:
        attributes[sc.TOOL_CALL_ARGUMENTS] = _clip(entry.data.get("arguments") or {})
        attributes[sc.TOOL_CALL_RESULT] = _clip(result.get("error") or result.get("output") or "")
    return SpanRecord(
        name=f"{sc.OP_EXECUTE_TOOL} {tool_name}",
        kind="internal",
        trace_id=run_span.trace_id,
        span_id=derive_id(f"tool:{entry.run_id}:{entry.seq}", length=16),
        parent_span_id=run_span.span_id,
        start_ns=start_ns,
        end_ns=end_ns,
        attributes=attributes,
        error="tool_error" if exit_code != 0 else "",
    )


class _PresetIdGenerator:
    """Hands out the ids chosen in :class:`SpanRecord`, one span at a time."""

    def __init__(self) -> None:
        self.trace_id = 0
        self.span_id = 0

    def generate_trace_id(self) -> int:
        return self.trace_id

    def generate_span_id(self) -> int:
        return self.span_id

    def is_trace_id_random(self) -> bool:
        return False  # ids are derived from the run id


def export_spans(
    spans: Sequence[SpanRecord],
    *,
    exporter: Any = None,
    service_name: str = "agent-forge",
) -> None:
    """Send *spans* through an OpenTelemetry exporter and flush.

    Args:
        spans: Spans from :func:`spans_from_journal`.
        exporter: A ``SpanExporter``. Defaults to OTLP over HTTP, configured by
            the standard ``OTEL_EXPORTER_OTLP_*`` environment variables.
        service_name: ``service.name`` resource attribute.

    Raises:
        ImportError: The ``[otel]`` extra is not installed.
    """
    try:
        from opentelemetry import trace as otel_trace
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.trace import (
            NonRecordingSpan,
            SpanContext,
            SpanKind,
            Status,
            StatusCode,
            TraceFlags,
        )
    except ImportError as exc:  # pragma: no cover - depends on the environment
        msg = "OpenTelemetry export needs the extra: pip install 'agent-forge[otel]'"
        raise ImportError(msg) from exc

    if exporter is None:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        exporter = OTLPSpanExporter()
    ids = _PresetIdGenerator()
    provider = TracerProvider(
        resource=Resource.create({"service.name": service_name}),
        id_generator=ids,  # type: ignore[arg-type]  # duck-typed IdGenerator
    )
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("agent_forge", schema_url=sc.SCHEMA_URL)
    kinds = {"client": SpanKind.CLIENT, "internal": SpanKind.INTERNAL}
    try:
        for record in spans:
            ids.trace_id = int(record.trace_id, 16)
            ids.span_id = int(record.span_id, 16)
            parent_ctx = None
            if record.parent_span_id:
                parent = SpanContext(
                    trace_id=int(record.trace_id, 16),
                    span_id=int(record.parent_span_id, 16),
                    is_remote=True,
                    trace_flags=TraceFlags(TraceFlags.SAMPLED),
                )
                parent_ctx = otel_trace.set_span_in_context(NonRecordingSpan(parent))
            span = tracer.start_span(
                record.name,
                context=parent_ctx,
                kind=kinds.get(record.kind, SpanKind.INTERNAL),
                attributes=record.attributes,
                start_time=record.start_ns,
            )
            if record.error:
                span.set_attribute(sc.ERROR_TYPE, record.error)
                span.set_status(Status(StatusCode.ERROR, record.error))
            span.end(end_time=max(record.end_ns, record.start_ns))
        provider.force_flush()
    finally:
        provider.shutdown()


def export_run_journal(
    entries: Sequence[JournalEntry],
    *,
    provider: str,
    capture_content: bool = False,
    exporter: Any = None,
) -> int:
    """Build and export the spans of one run. Returns how many were sent."""
    spans = spans_from_journal(entries, provider=provider, capture_content=capture_content)
    if spans:
        export_spans(spans, exporter=exporter)
    return len(spans)


__all__ = ["SpanRecord", "export_run_journal", "export_spans", "spans_from_journal"]
