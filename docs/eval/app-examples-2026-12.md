# App examples live check, December 2026

**Result:** all five Python app examples and the `report-writer` system ran
against Claude Haiku 5.5 and did what each one claims, for about $0.01 in total.
This is the evidence for issue [#577](https://github.com/akoita/agent-forge/issues/577).

Each example also runs with `--scripted` (no key) in CI through
[`tests/unit/test_examples.py`](../../tests/unit/test_examples.py).

| Example | Command | Outcome |
| --- | --- | --- |
| `function_tools.py` | `--provider anthropic --model claude-haiku-5-5` | Read order A-1001, asked for the $39.00 refund through `on_approval` (allowed), issued it once, `completed` |
| `extract_invoice.py` | same | `Invoice` with 2 items, total 59.50 EUR; items add up to the total |
| `stream_console.py` | same | Streamed text and tool events, fixed `with_tax` rounding, `verified: True`, 14,666 tokens, $0.0009 |
| `chat_session.py` | same | Two turns in one folder; the second removed the done item from `todo.md`, $0.0004 |
| `web_endpoint.py` | served on `127.0.0.1` | `POST /triage` returned `{"title": "App crashes when user uploads a photo", "area": "upload", "severity": "high"}`; `POST /triage/stream` sent server-sent events to `finished` |
| `report-writer.yaml` | `agent-forge system run ... --live --apply` | Both agents verified (2/2), 20,331 tokens, $0.0027; wrote `summary.json`, `summarize_sales.py` and `report.md` with correct totals (6,850) |

## Setup

- Model: `claude-haiku-5-5`, the only live model used.
- Sandbox: native (Bubblewrap) on Linux for runs that execute commands.
- Date: 2026-12-11.

## Limits

One run per example, one vendor. These runs show that the examples work end to
end; they are not a quality benchmark.
