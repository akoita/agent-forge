# OpenTelemetry live check, December 2026

**Result:** a stock OpenTelemetry Collector (`otelcol-contrib` 0.166.0) accepted the GenAI spans of a live Claude Haiku 5.5 run. The trace had the expected tree and token counts. The run cost an estimated $0.0005. This is the evidence for issue [#288](https://github.com/akoita/agent-forge/issues/288).

## Setup

Collector config, run with `docker run --network host otel/opentelemetry-collector-contrib`:

```yaml
receivers:
  otlp:
    protocols:
      http:
        endpoint: 0.0.0.0:4318
exporters:
  debug: {verbosity: detailed}
  file: {path: /out/spans.json}
service:
  pipelines:
    traces: {receivers: [otlp], exporters: [debug, file]}
```

Run, in a repository whose `add()` subtracts:

```bash
AGENT_FORGE_TELEMETRY_OTEL_ENABLED=true OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 \
agent-forge run --repo . --provider anthropic --model claude-haiku-5-5 \
  --verify-command "python -m pytest -q" --task "Fix the failing test in test_calc.py"
```

## What the collector received

The run completed and verified (`pytest` exit 0) in 3 steps. The collector wrote 8 spans with `service.name = agent-forge` and schema URL `https://opentelemetry.io/schemas/1.45.0`:

| Span | Kind | Parent | Tokens in / out |
| --- | --- | --- | --- |
| `invoke_agent agent-forge` | internal | none | 14,484 / 515 |
| `chat claude-haiku-5-5` | client | run | 4,518 / 99 |
| `execute_tool read_file` (×2) | internal | run | |
| `chat claude-haiku-5-5` | client | run | 4,761 / 301 |
| `execute_tool edit_file` | internal | run | |
| `execute_tool run_shell` | internal | run | |
| `chat claude-haiku-5-5` | client | run | 5,205 / 115 |

The run span's token totals equal the sum of its chat spans. No content attributes were sent, because `capture_content` was off.

## Automated coverage

`tests/unit/test_otel.py` runs a scripted model through the public `Agent` and checks the span tree, opt-in content, ids matching the journal, child-run and `TRACEPARENT` nesting, an OTLP/HTTP round trip decoded as protobuf, and that an unreachable collector does not fail the run.
