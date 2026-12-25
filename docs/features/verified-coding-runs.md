# Verified coding runs

Autonomous single-task coding runs with sandbox isolation, durable journals, and independent clean-checkout verification (`available`).

## What it does

- Runs the ReAct loop (`tool_calling`) or programmatic `execute_code` (`code_mode`) against a pinned Git revision (`HEAD`).
- Enforces iteration, token, USD cost, and wall-clock budgets (`budget_action = "timeout" | "pause"`).
- Shows the model those limits and its usage against them, so it can pace the work. See [What the model sees about its limits](#what-the-model-sees-about-its-limits).
- Routes destructive operations through `ApprovalGate` (`auto`, `prompt`, or `deny`) and supports bounded `spawn_subagent` delegation (`--subagents`, opt-in and experimental: it matched a single session at about the same cost in the [orchestration comparison](../eval/orchestration-2026-12.md)).
- Exports the candidate diff and grades it on an isolated clean checkout with `--verify-command`.
- Fails a run that changes the files its check relies on, when you [protect them](check-integrity.md).
- Judges a run by an [approved spec](change-specs.md) whose checks the agent cannot change, with `--spec`.
- Appends `run-event-v1` (`stream.jsonl`) and `run-journal-v1` (`journal.jsonl`) logs under `~/.agent-forge/runs/<run_id>/`.

## Where it runs

Local Linux/macOS CLI using Docker (`--network none` default) or Linux Bubblewrap (`bwrap`) sandboxes, optionally backed by `--queue memory|redis` and per-run Git worktrees.

## How to use it

```bash
agent-forge run \
  --task "Fix the failing /health check to return 200 OK" \
  --repo ./path/to/repo \
  --verify-command "python -m pytest -q" \
  --output-format json \
  --report-file ./artifacts/run-result.json
```

Inspect, follow, resume, or cancel runs:

```bash
agent-forge status <run-id> --follow
agent-forge events <run-id> --after-seq -1 --follow
agent-forge resume <run-id> --max-iterations 30
agent-forge cancel <run-id> --reason "Stopped by operator"
agent-forge list
```

A run with `--verify-command` works on a copy and leaves your repository unchanged. The summary prints the patch path and the `git apply` command to apply it.

The JSON report (`agent-forge-run-result-v1`) carries the check's evidence under `verification`: `base_revision`, the inline `patch`, `command`, `reason` and `exit_code`. For a patch run, `verification.patch_sha256` is the SHA-256 of the exact bytes written to `change.patch`, line endings included, so a consumer can identify the checked change without comparing whole patches. A digest is not a signature: it does not prove who produced the report. To sign the report, see [signed run evidence](signed-evidence.md).

### Which sandbox ran the check

`verification.sandbox` comes from the started sandbox, not from the settings. It can hold `backend`, `label`, `runtime`, `mounts` and `launcher`, never a path, because receipts go into pull request descriptions. A launcher is recorded by file name only, which does not prove which binary ran. A check can start several sandboxes: the last is recorded (the original-tests comparison never renames it), and `mounts: unconfirmed` (Docker could not confirm what it mounted) stays once any start reports it. Super-Agent threads use another checker, whose results have no such field. The receipt ends the check's line with, for example, `in OS sandbox (bubblewrap)`, or `sandbox not recorded` for older records and checks that never started. [Signed run evidence](signed-evidence.md) covers the field.

The patch leaves out untracked test and tool caches, such as `__pycache__/`, `*.pyc` and `.pytest_cache/`, even when the repository has no `.gitignore`.

`agent-forge resume` reuses the provider, model and OpenAI-compatible `--base-url` saved with the run. Pass `--base-url` or `--sandbox-backend` to change them. A run paused by a budget pauses again unless you raise that budget, for example with `--max-duration`. When the newest changes could not be saved, for example because they are over 50,000 files or 256 MB, the pause message says so and the resumed agent is told.

## Tasks whose result is files

Some tasks produce data, a document or a report instead of a code change. Declare the result files with `--output`; each takes a path or glob relative to the workspace.

```bash
agent-forge run \
  --profile general \
  --task "Summarize data/sales.csv into out/summary.json" \
  --repo ./reports \
  --output out/summary.json \
  --verify-command "python3 check_summary.py"
```

- `--output` requires `--verify-command`, so every result is checked.
- The folder does not need to be a Git repository.
- The verifier starts from the original files, copies in only the declared outputs, and runs the verify command there. Other edits the agent made are not seen, so it cannot pass by changing the inputs or the check.
- A missing output fails with `missing_artifacts`; outputs over 5 MiB in total fail with `artifacts_too_large`.
- The run uses the `artifact-task-v1` completion contract, and the outputs are saved under `~/.agent-forge/runs/<run_id>/artifacts/`.
- The `general` profile replaces the coding guidance in the system prompt with task-neutral guidance. A profile sets this with `task_guidance`.

```mermaid
flowchart LR
    Agent["Agent works on a copy"] -->|"declared outputs only"| Verifier["Fresh copy of the original files"]
    Verifier -->|"verify command"| Result{"pass?"}
    Result -->|yes| Saved["run artifacts/ + completed"]
    Result -->|no| Failed["verification_failed"]
```

## Web tools

`web_fetch` reads a page as text and `web_search` queries a configured search service. Both are off by default ([ADR-046](../adr/046-result-files-and-gated-web-tools.md)).

A run gets them only when both of these hold:

1. Its profile lists the `web` capability (`capabilities: [web]`).
2. The host is in `sandbox.allowed_egress_domains`.

Every call also passes the approval gate (category `network`). Requests leave through the host-side egress proxy, on ports 80 and 443, with `GET` only. Each redirect is checked against the allowlist again. Fetched text is wrapped in `<untrusted-web-content>` markers, and the model is told to treat it as data.

`web_search` needs `[web] search_provider` (`brave`, `searxng`, or `duckduckgo` with no key) and the search host in the allowlist. Studio's Super-Agent gets the same tools at the Full access level, for any public host: see [Super-Agent in Studio](studio-super-agent-web.md). See [Configuration](../configuration.md#agent-sandbox-and-queue).

## Long runs

Use these when a run may outgrow its context window or should not decide for itself when it is done. Each is off by default.

```bash
agent-forge run --task "Implement textkit.py as SPEC.md says" --repo . \
  --done-condition done.md --judge --context-reset-tokens 20000
```

| Flag | Config key | What it does |
| --- | --- | --- |
| `--done-condition FILE` | `agent.done_condition_file` | Shows the file to the model once and records its hash. A `check: <command>` line sets the command. The run completes only if the file is unchanged and the check passes in the sandbox. |
| `--judge` | `agent.judge_enabled` | Before completion, a separate run with read-only tools reviews the work and answers pass or fail. `agent.judge_model` and `agent.judge_max_iterations` tune it. |
| `--context-reset-tokens N` | `agent.context_reset_tokens` | Past N estimated tokens (after compaction), writes `handoff-<N>.md` in the run folder and restarts the conversation from it. |

A failed judge or check sends its reasons back to the agent while remediation attempts last. The run folder holds each handoff, the judge journals (`<run>-judge-<N>.jsonl`) and a `context_reset` journal entry per reset. The handoff format is in [ADR-049](../adr/049-long-run-handoff-file.md). On a short task each reset cost re-reading files, so leave resets off unless a run outgrows its window ([live report](../eval/long-runs-2026-12.md)).

## How to test it

```bash
pytest tests/unit/test_agent_core.py tests/unit/test_verified_completion.py tests/unit/test_durable_journal.py -v
pytest tests/unit/test_artifact_tasks.py tests/unit/test_web_tools.py tests/unit/test_long_run.py -v
make eval
```

## Surfaces

| Surface | Entry point | Purpose |
| --- | --- | --- |
| CLI | `agent-forge run`, `status`, `events`, `resume`, `cancel`, `replay`, `list` | Run and manage tasks |
| Python | `agent_forge.agent.core.react_loop`, `agent_forge.agent.verification` | Programmatic execution and verification |

## Limits

- Bubblewrap (`bwrap`) applies CPU and memory limits only where a user systemd manager can create cgroup scopes, and shares the host kernel. Hosted deployments use Docker.
- Machine-readable `--output-format json` reports are emitted in direct mode, not queue mode.
- `--output` runs in direct mode only, not with `--queue`.
- Web tools are available to `agent-forge run` and hosted runs, not yet to `chat`, Studio or the Python SDK.

## Related

- [Architecture](../architecture.md)
- [Configuration](../configuration.md)
- [Paired baseline v0.8.0](../eval/baseline-v0.8.0.md)

## What the model sees about its limits

A model plans better when it can see its limits, so every run shows them. The limits stay enforced either way.

| Where | What the model reads |
| --- | --- |
| End of the system prompt | `[Run limits] This task may use up to 25 steps (one step is one model reply), 1,000,000 tokens across all model calls (cached input counts a tenth), ...` |
| After each step's tool results, as separate text | `[Run status] step 3 of 25 · 41,200 of 1,000,000 tokens · 1m 15s elapsed` |

The notes list only the limits that are set: cost and time appear when `max_cost_usd` or `max_duration_seconds` is configured. Tokens count every model call, prompt included, so a long run uses its token budget faster than its context window suggests. Input read from the provider's cache counts as a tenth of a token. Default budgets allow 40,000 tokens per step, so the step limit ends a normal run ([measurements](../eval/token-budget-2026-12.md)). The status line is never part of a tool result, so the model does not read it as tool output or as an injected instruction. Claude receives it as its own text block after the results; other providers get it appended to the last result. Studio and `agent-forge chat` sessions skip the status line, because a person is watching; their system prompt still lists the limits.

