# Headless automation

Drive Agent Forge from a script, a CI job or another program: pass the prompt through a pipe or a file and read JSON from stdout. For the same events inside a Python app, use [`Agent.stream`](sdk-streaming-and-sessions.md).

```mermaid
sequenceDiagram
    participant Script
    participant CLI as agent-forge run
    participant Run as Agent run
    Script->>CLI: task on stdin or from a file
    CLI->>Run: start in the sandbox
    Run-->>CLI: events
    CLI-->>Script: one JSON line per event (stdout)
    CLI-->>Script: result line, exit code
```

## Run a task from a script

```bash
git diff main | agent-forge run --task - --repo . \
  --instructions-file ci/review-rules.md \
  --verify-command "pytest -q" \
  --approval-mode auto --max-cost 0.50 \
  --output-format stream-json
```

The command exits `0` when the run completes and verification passes, and non-zero otherwise. Logs and summaries go to stderr, so stdout holds JSON only.

| Need | Option |
| --- | --- |
| Prompt from a pipe | `--task -` |
| Prompt from a file | `--task-file PATH` |
| Your own rules for this run | `--instructions TEXT`, `--instructions -` or `--instructions-file PATH` |
| One JSON result at the end | `--output-format json` |
| Live JSON lines, then the result | `--output-format stream-json` |
| Result also saved to a file | `--report-file PATH` |
| No approval prompts | `--approval-mode auto` or `--approval-mode deny` |
| Spend and time caps | `--max-cost`, `--max-duration`, `--max-iterations` |
| Continue a paused run | `agent-forge resume RUN_ID --output-format stream-json` |

Only one option can read standard input in a single command.

## Read the event stream

With `--output-format stream-json`, each line is one JSON object with a `kind` and the `run_id`.

```json
{"kind": "run_started", "run_id": "0f3c...", "task": "Fix the date parser", "model": "claude-haiku-5-5"}
{"kind": "tool_started", "run_id": "0f3c...", "tool": "read_file", "call_id": "c1", "arguments": {"path": "dates.py"}}
{"kind": "tool_finished", "run_id": "0f3c...", "tool": "read_file", "call_id": "c1", "output": "...", "error": null, "exit_code": 0, "duration_ms": 12}
{"kind": "text_delta", "run_id": "0f3c...", "text": "The parser"}
{"kind": "usage", "run_id": "0f3c...", "total_tokens": 18230, "cost_usd": 0.021}
{"kind": "result", "schema_version": "agent-forge-run-result-v1", "run_id": "0f3c...", "state": "completed", "...": "..."}
```

| `kind` | When | Fields |
| --- | --- | --- |
| `run_started` | First | `task`, `model` |
| `text_delta` | The model writes its reply | `text` |
| `progress` | A short note between tool calls | `text` |
| `tool_started`, `tool_finished` | Around each tool call | `tool`, `call_id`, `arguments`; `output`, `error`, `exit_code`, `duration_ms` |
| `usage` | After each model call | `total_tokens`, `cost_usd` (run totals) |
| `result` | Last | The same object as `--output-format json` |
| `error` | Last, when the run stops before a result (for example, the sandbox cannot start) | `message`; the detail is on stderr and the exit code is non-zero |

Treat unknown `kind` values and unknown fields as additions and skip them. To gate a job, read the last line:

```bash
agent-forge run --task-file task.md --repo . --verify-command "pytest -q" \
  --output-format stream-json | tee run.jsonl
tail -n 1 run.jsonl | jq -e '.state == "completed"'
```

## What instructions can change

`--instructions` adds your text to the system prompt under an "Instructions from the app" heading, after the built-in rules. It cannot replace the built-in prompt, so the verification and sandbox rules always apply. Instructions that belong to a repository go in its `AGENTS.md`; reusable ones go in a [profile](../engineering/add-extension-or-profile.md).

## When it fails

| Symptom | Fix |
| --- | --- |
| `--task is empty` | The pipe or file had no text. Check the command before the pipe. |
| `Use either --task or --task-file, not both` | Keep one source. |
| `Machine-readable output is not supported in queue mode yet` | Remove `--queue`, or read events with `agent-forge status RUN_ID --follow --output-format json`. |
| The run waits for an approval | A script has no terminal to answer. Set `--approval-mode auto` or `deny`. |
| Run ends `paused` | A budget was reached. Run `agent-forge resume RUN_ID` with a higher limit. |

## Verify

```bash
pytest tests/unit/test_cli_headless.py -v
```
