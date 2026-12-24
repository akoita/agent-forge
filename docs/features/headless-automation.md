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

The command exits `0` when the run completes and verification passes. A failed, paused, cancelled or timed-out run exits `1`, with or without a verify command. Logs and summaries go to stderr, so stdout holds JSON only.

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

With `--output-format json`, a sandbox that cannot start also prints one `{"kind": "error", "message": "..."}` object to stdout, and the command exits 1.

Treat unknown `kind` values and unknown fields as additions and skip them. To gate a job, read the last line:

```bash
agent-forge run --task-file task.md --repo . --verify-command "pytest -q" \
  --output-format stream-json | tee run.jsonl
tail -n 1 run.jsonl | jq -e '.state == "completed"'
```

## Hold a conversation from a script

`agent-forge run` starts every run with an empty conversation. To keep one across calls, use `agent-forge chat --message`: it runs one turn in a saved session and exits.

```bash
SESSION=$(agent-forge chat --repo . --approval-mode auto \
  --message "Add a --dry-run flag to the export command" \
  --output-format json | jq -r .session_id)

agent-forge chat --repo . --approval-mode auto --resume "$SESSION" \
  --message "Now add a test for it" --output-format json
```

Each call prints one object, and the second turn sees the first:

```json
{"schema_version": "agent-forge-chat-turn-v1", "session_id": "d98e...", "run_id": "0bde...", "state": "completed", "reply": "Added the flag.", "error": null, "turn_cost_usd": 0.004, "turns": 1, "session_cost_usd": 0.004}
```

| Need | Option |
| --- | --- |
| Message from a pipe or a file | `--message -`, `--message-file PATH` |
| Continue a session | `--resume SESSION_ID`, or `--resume latest` for this folder |
| Choose the id yourself | `--session-id NAME` on the first call |
| Live event lines | `--output-format stream-json`; the `result` line is the object above |
| Cap the whole session | `--max-cost USD` on every call |

The command exits non-zero when the turn does not complete. The turn's sandbox is closed on exit, so a server the agent started does not survive between calls. Files the agent changed stay in the folder.

## What instructions can change

`--instructions` adds your text to the system prompt under an "Instructions from the app" heading, after the built-in rules. It cannot replace the built-in prompt, so the verification and sandbox rules always apply. Instructions that belong to a repository go in its `AGENTS.md`; reusable ones go in a [profile](../engineering/add-extension-or-profile.md).

## When it fails

| Symptom | Fix |
| --- | --- |
| `--task is empty` | The pipe or file had no text. Check the command before the pipe. |
| `Use either --task or --task-file, not both` | Keep one source. |
| `Machine-readable output is not supported in queue mode yet` | Remove `--queue`, or read events with `agent-forge status RUN_ID --follow --output-format json`. |
| A tool call is refused in `prompt` mode | A script has no terminal to answer. Set `--approval-mode auto` or `deny`. |
| `state` is `budget_exceeded` on a chat turn | The session reached `--max-cost`. Raise it or start a new session. |
| Run ends `paused` | A budget was reached. Run `agent-forge resume RUN_ID` with a higher limit. |

## Verify

```bash
pytest tests/unit/test_cli_headless.py tests/unit/test_cli_chat_and_session.py -v
```
