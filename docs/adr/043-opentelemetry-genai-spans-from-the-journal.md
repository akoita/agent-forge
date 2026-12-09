# ADR-043: OpenTelemetry GenAI Spans Built from the Run Journal

- **Status:** Accepted
- **Date:** 2026-12-09
- **Issues:** [#288](https://github.com/akoita/agent-forge/issues/288) · Epic [#275](https://github.com/akoita/agent-forge/issues/275)
- **Deciders:** `@akoita`
- **Builds on:** [ADR-032](032-evidence-gated-orchestration-and-core-package-boundary.md), [ADR-042](042-public-python-api.md)

## Context

Operators want runs in the tracing backend they already use. The OpenTelemetry [GenAI semantic conventions](https://github.com/open-telemetry/semantic-conventions-genai) (v1.45.0, status Development) define agent, model and tool spans. Every run already writes a durable journal with each model response, tool call and state change.

## Decision

1. **Spans come from the journal after the run ends.** `agent_forge.observability.otel` turns the journal into one `invoke_agent agent-forge` span with a `chat {model}` span per model response and an `execute_tool {tool}` span per tool call. The loop itself gains no tracing calls.
2. **Ids are derived from the run id.** The run span id is a hash of the run id and is journaled at `run_started`. A child run, such as a subagent, started in the same task names that span as its parent before anything is exported. An outside caller passes `TRACEPARENT`.
3. **Opt-in, optional dependency.** `[telemetry] otel_enabled` turns export on. The OpenTelemetry SDK and OTLP/HTTP exporter come with the `otel` extra. The standard `OTEL_EXPORTER_OTLP_*` variables choose the collector.
4. **No content by default.** Model output, tool arguments and tool results are added only with `capture_content = true`, as the conventions require for sensitive data.
5. **Export never fails a run.** Errors are logged as a warning. A paused run exports once, when it ends.

## Consequences

- **Positive:** The journal stays the single source of truth, so a span matches what `agent-forge replay` shows. Spans can be rebuilt for any past run.
- **Accepted costs:** Spans arrive when the run ends, not live. A `chat` span starts at the previous journal entry, so it includes local prompt assembly.
- **Revisit when:** the GenAI conventions reach Stable and rename attributes, or users need live spans for long runs.
