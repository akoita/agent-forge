# Single session, subagents and Super-Agent, December 2026

**Result:** on Claude Haiku 5.5, a single session verified all 21 runs, at the lowest cost and wall time. Subagents gave the same outcome for 24% more cost, and the agent never delegated. The Super-Agent matched the single session on single-part tasks but verified only 5 of 9 multi-part runs, for 3.9 times the cost, and stopped for a person in 4 of them. The single session stays the default; subagents stay opt-in; the Super-Agent stays experimental.

This eval answers [#301](https://github.com/akoita/agent-forge/issues/301) and applies the [ADR-031](../adr/031-multi-agent-cloud-platform-and-super-agent.md) guardrail: orchestration must beat or match a single session. It ran on 2026-12-10 under a $2 cap and spent $0.25.

## Setup

- **Harness:** `python -m agent_forge.eval.orchestration_eval --max-usd 2 --repeats 3 --output-dir <dir>` ([source](../../agent_forge/eval/orchestration_eval.py)), at `06af778` plus the change that added it. `--dry-run` writes known-good fixes and spends nothing.
- **Configurations,** each through the product's own command, on a fresh copy of the task repository:

| Config | Command |
| --- | --- |
| `single` | `agent-forge run --no-subagents` |
| `subagents` | `agent-forge run --subagents`; the agent decides whether to call `spawn_subagent` |
| `super_agent` | `agent-forge super run --auto-integrate --verify-command <task check>`; LLM planner, worktree workers, independent checks, default `guarded` admission |

- **Same model and budget:** `claude-haiku-5-5` everywhere, 1,000,000 tokens per run or per Super-Agent input, 30 steps per run (12 per ticket, the default).
- **Tasks:** the 4 smoke tasks of the corpus, plus 3 [multi-part tasks](../../agent_forge/eval/multipart_corpus.py): two independent fixes, three independent fixes, and two dependent changes. 3 repeats each, interleaved.
- **Verified:** the task's hidden tests pass on the result, in an offline Docker sandbox.
- **Cost:** tokens priced with the repository's price table, including the planner call and every worker attempt.

## Results

All 7 tasks, 21 runs per configuration:

| Config | Verified (95% CI) | Mean cost (95% CI) | Mean time (95% CI) | Merge conflicts | Runs interrupted (95% CI) | Total cost |
| --- | --- | --- | --- | --- | --- | --- |
| `single` | 21/21, 100% (84% to 100%) | $0.0026 ($0.0023 to $0.0028) | 8 s (7 to 9) | n/a | 0 (0% to 16%) | $0.054 |
| `subagents` | 21/21, 100% (84% to 100%) | $0.0032 ($0.0027 to $0.0037) | 9 s (8 to 10) | n/a | 0 (0% to 16%) | $0.066 |
| `super_agent` | 17/21, 81% (60% to 92%) | $0.0063 ($0.0035 to $0.0092) | 16 s (12 to 19) | 0 of 33 tickets | 4 (8% to 40%) | $0.133 |

Multi-part tasks, 9 runs per configuration:

| Config | Verified (95% CI) | Mean cost | Mean time | Merge conflicts | Runs interrupted |
| --- | --- | --- | --- | --- | --- |
| `single` | 9/9, 100% (70% to 100%) | $0.0030 | 10 s | n/a | 0 |
| `subagents` | 9/9, 100% (70% to 100%) | $0.0040 | 12 s | n/a | 0 |
| `super_agent` | 5/9, 56% (27% to 81%) | $0.0117 | 24 s | 0 of 21 tickets | 4 (10 inbox items) |

On the 4 single-part tasks the Super-Agent planned one ticket every time and verified 12 of 12, at $0.0024 and 10 s per run against $0.0022 and 7 s for a single session.

Raw results: [orchestration-eval.md](orchestration-2026-12/orchestration-eval.md), with every run, and [JSON](orchestration-2026-12/orchestration-eval.json).

## What it shows

- **The Super-Agent fails when parts are checked against the whole suite.** On `multi-three-modules` the planner made three tickets, one per module, in all 3 runs. Each ticket's check ran the folder's whole test suite, where the other two modules' tests still failed. Every ticket retried, then waited in the inbox, so nothing merged. One `split-text-and-money` run failed the same way. Follow-up: [#545](https://github.com/akoita/agent-forge/issues/545).
- **Dependent parts worked.** `multi-dependent-median` was split into two ordered tickets and verified in 3 of 3 runs, without conflicts.
- **No merge conflicts.** The planner kept scopes disjoint: 0 conflicts in 33 tickets (95% CI 0% to 10%).
- **Subagents were never used.** Across 21 runs the agent made no `spawn_subagent` call. The extra cost is the tool's definition in every request.
- **Parallel workers did not save time here.** Each task takes a single session under 10 s, so planning, worktrees and independent checks cost more than parallel work saves.

## Status the results support

| Capability | Status | Why |
| --- | --- | --- |
| Single session (`agent-forge run`) | default | Best verified rate, cost and time on every task group. |
| Subagents (`--subagents`) | opt-in, experimental | Parity on outcome, 24% more cost, never used on these tasks. |
| Super-Agent (`agent-forge super`, Studio) | experimental | Below a single session on multi-part tasks; parity on single-part tasks at higher cost. |

## Limits

- Small tasks and one cheap model. Every task fits one context, so the eval cannot show gains on work too large for one session. The single session's 100% leaves no room to show a gain on these tasks.
- 21 runs per configuration. The intervals are wide; a gap smaller than about 20 points is not significant.
- Human interruptions count Super-Agent inbox items. A single run with `approval_mode = "auto"` cannot stop for a person, so its 0 is by construction.
