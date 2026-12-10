# Long runs with context resets, a done condition and a judge, December 2026

**Result:** all four live runs on Claude Haiku 5.5 finished the task, passed the independent judge and passed the done-condition check. Runs with 1 and 9 context resets lost no work: each picked up from the handoff file. On this short task resets cost tokens rather than saving them, so keep `context_reset_tokens` off (0) unless a run would otherwise outgrow its window.

This eval answers [#300](https://github.com/akoita/agent-forge/issues/300). It ran on 2026-12-10 and spent about $0.03 in agent and judge calls.

## Setup

- **Task:** implement ten small text functions in `textkit.py` from `SPEC.md`, one at a time, running each function's test before the next. The repository comes from [make_repo.py](long-runs-2026-12/make_repo.py).
- **Done condition:** `done.md`, declared before work starts and ending in `check: python -m pytest -q tests`.
- **Command:**

  ```bash
  agent-forge run --task "<task>" --repo <repo> \
    --provider anthropic --model claude-haiku-5-5 \
    --sandbox-backend docker --max-iterations 60 \
    --done-condition done.md --judge [--context-reset-tokens N]
  ```

- **Judge:** the same model in a separate context with read-only tools, at most 8 steps.
- **Sandbox:** Docker, offline.

## Results

| Run | Reset threshold | Resets | Steps | Tool calls | Tokens (run + judge) | Est. cost (run) | Wall time | Judge | Done condition |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| a | off | 0 | 13 | 25 | 127,389 | $0.0080 | 36 s | pass | pass |
| b | 12,000 | 0 | 11 | 19 | 105,737 | $0.0064 | 31 s | pass | pass |
| c | 4,000 | 1 | 15 | 28 | 130,249 | $0.0069 | 37 s | pass | pass |
| d | 3,000 | 9 | 25 | 55 | 181,232 | $0.0090 | 52 s | pass | pass |

Raw results: [run-a.json](long-runs-2026-12/run-a.json) to [run-d.json](long-runs-2026-12/run-d.json), with each reset's journal entry and the full completion contract. Handoff files: [run c, reset 1](long-runs-2026-12/handoff-c-1.md) and [run d, reset 9](long-runs-2026-12/handoff-d-9.md).

## What it shows

- **Resets keep the work.** No run redid finished functions or edited the done condition. Every handoff carried the goal, the done condition and the last check.
- **Resets cost re-reading.** After each reset in run d, the agent read `textkit.py`, `SPEC.md` and the tests again. Nine resets doubled the tool calls and added about 40% more tokens than run a.
- **The threshold applies after compaction.** Run b never reached 12,000 estimated tokens, because the context engine had already compacted old tool output. Pick the threshold against the compacted size, not the model's window.
- **The judge reads; the check runs.** The judge has no shell, so it accepted the work by reading the code and tracing the tests, and said so. The done-condition clause then ran the tests in the sandbox. Both must pass.
- **Haiku rarely writes notes between tool calls.** Run c's handoff, written before "Recent actions" existed, repeated a stale first note as the next step. The handoff now lists the last eight tool calls, as run d's shows.

## Limits

- One short task, one model, one run per variant. The result shows resets work and what they cost here. It does not show they improve quality on tasks that outgrow a window.
- "Open failures" can list a failure that a later, narrower check fixed, as in run d's last handoff. The full-suite check at the end is what decides.
- Cost estimates come from the run summary's price table and exclude the judge.
