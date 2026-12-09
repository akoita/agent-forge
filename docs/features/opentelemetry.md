# OpenTelemetry traces

**Send each run to your tracing backend as OpenTelemetry GenAI spans.** Turn it on, point the standard OTLP variables at a collector, and every run arrives as one trace: the agent span, one span per model call and one per tool call.

Who this is for: an operator who already runs an OpenTelemetry Collector, Jaeger, Grafana Tempo or a vendor backend.

## Turn it on

1. Install the extra:

   ```bash
   pip install "agent-forge[otel]"
   ```

2. Enable export in `~/.agent-forge/config.toml` or `agent-forge.toml`:

   ```toml
   [telemetry]
   otel_enabled = true
   capture_content = false   # true adds model output and tool payloads
   ```

   Or set `AGENT_FORGE_TELEMETRY_OTEL_ENABLED=true`.

3. Point the exporter at your collector's OTLP/HTTP endpoint:

   ```bash
   export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318
   agent-forge run --repo . --task "Fix the failing test" --verify-command "pytest -q"
   ```

**Expected result:** when the run ends, the collector receives a trace with service name `agent-forge`. The [live check](../eval/opentelemetry-2026-12.md) shows one.

**If nothing arrives:** the run log has an `otel_export_failed` warning with the reason. A missing extra says `pip install 'agent-forge[otel]'`. A proxy may intercept `localhost`; set `NO_PROXY=localhost,127.0.0.1`.

## What a trace holds

```mermaid
flowchart TD
    Caller["Caller span (TRACEPARENT) or parent run"] --> Run["invoke_agent agent-forge"]
    Run --> Chat1["chat claude-haiku-5-5"]
    Run --> Tool1["execute_tool read_file"]
    Run --> Chat2["chat claude-haiku-5-5"]
    Run --> Tool2["execute_tool run_shell"]
    Run --> Child["invoke_agent agent-forge (subagent run)"]
```

| Span | Kind | Main attributes |
| --- | --- | --- |
| `invoke_agent agent-forge` | internal | `gen_ai.operation.name`, `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.agent.id` and `gen_ai.conversation.id` (the run id), total `gen_ai.usage.input_tokens` and `output_tokens`, `agent_forge.run.state`; `error.type` when the run did not complete |
| `chat {model}` | client | `gen_ai.request.model`, `gen_ai.response.model`, token usage, `gen_ai.response.finish_reasons` |
| `execute_tool {tool}` | internal | `gen_ai.tool.name`, `gen_ai.tool.call.id`, `gen_ai.tool.type`, `agent_forge.tool.exit_code`; `error.type = tool_error` on a non-zero exit |

Names follow the [GenAI semantic conventions](https://github.com/open-telemetry/semantic-conventions-genai) v1.45.0, which are still in Development status. The schema URL on each span says which version.

**Content.** With `capture_content = true`, chat spans add `gen_ai.output.messages` and tool spans add `gen_ai.tool.call.arguments` and `gen_ai.tool.call.result`, each cut to 8 KB. These can hold source code and secrets the agent read, so keep it off unless your backend is trusted.

## Nesting runs

- **Subagents** started by a run become child `invoke_agent` spans of that run, in the same trace. They inherit the run's telemetry settings.
- **Your own caller:** set `TRACEPARENT` (W3C format) before starting a run, or before calling `Agent.run()` from the [Python SDK](python-sdk.md). The run joins your trace under that span.

## How it works

Spans are built from the run journal after the run ends, so they match `agent-forge replay` and can be rebuilt for past runs:

```python
from agent_forge.agent.journal import load_journal_entries, resolve_journal_path
from agent_forge.observability.otel import export_run_journal

entries, _ = load_journal_entries(resolve_journal_path("<run-id>"))
export_run_journal(entries, provider="anthropic")
```

Span ids derive from the run id, so exporting twice sends the same ids. A paused run exports once, when it finally ends. Export errors never change the run's result. The design is in [ADR-043](../adr/043-opentelemetry-genai-spans-from-the-journal.md).
