# Single session, subagents and Super-Agent, December 2026

**Result:** on Claude Haiku 5.5, all three configurations verified 21 of 21 runs. The single session stays the default: it was the cheapest and fastest. The Super-Agent cost 1.4 times as much and took 1.5 times as long, and no run stopped for a person. Subagents matched the single session, and the agent never delegated. The Super-Agent and subagents stay experimental.

This eval answers [#301](https://github.com/akoita/agent-forge/issues/301) and applies the [ADR-031](../adr/031-multi-agent-cloud-platform-and-super-agent.md) guardrail: orchestration must beat or match a single session. The current numbers are from 2026-12-11, after the fix for [#545](https://github.com/akoita/agent-forge/issues/545), under a $2 cap; the run spent $0.23.

## Setup

- **Harness:** `python -m agent_forge.eval.orchestration_eval --max-usd 2 --repeats 3 --output-dir <dir>` ([source](../../agent_forge/eval/orchestration_eval.py)), at the [#545](https://github.com/akoita/agent-forge/issues/545) fix. `--dry-run` writes known-good fixes and spends nothing.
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
| `single` | 21/21, 100% (84% to 100%) | $0.0032 ($0.0027 to $0.0036) | 10 s (9 to 11) | n/a | 0 (0% to 16%) | $0.067 |
| `subagents` | 21/21, 100% (84% to 100%) | $0.0033 ($0.0029 to $0.0037) | 10 s (9 to 11) | n/a | 0 (0% to 16%) | $0.069 |
| `super_agent` | 21/21, 100% (84% to 100%) | $0.0044 ($0.0035 to $0.0053) | 15 s (13 to 16) | 0 of 30 tickets | 0 (0% to 16%) | $0.092 |

Multi-part tasks, 9 runs per configuration:

| Config | Verified (95% CI) | Mean cost | Mean time | Merge conflicts | Runs interrupted |
| --- | --- | --- | --- | --- | --- |
| `single` | 9/9, 100% (70% to 100%) | $0.0036 | 11 s | n/a | 0 |
| `subagents` | 9/9, 100% (70% to 100%) | $0.0040 | 12 s | n/a | 0 |
| `super_agent` | 9/9, 100% (70% to 100%) | $0.0062 | 17 s | 0 of 18 tickets | 0 |

Before the fix (2026-12-10, same harness and model), the Super-Agent verified 17 of 21 runs and 5 of 9 multi-part runs, at $0.0063 per run, and stopped for a person in 4 runs.

Raw results: [orchestration-eval.md](orchestration-2026-12/orchestration-eval.md), with every run, and [JSON](orchestration-2026-12/orchestration-eval.json).

## What it shows

- **Checking each part on its own fixed multi-part tasks.** On `multi-three-modules` the planner made three tickets in all 3 runs, each with a `check_command` for its own module's tests. All three merged, and the folder's check then passed once on the merged result. Before the fix, each ticket ran the whole suite, failed on the other modules' tests, and waited in the inbox.
- **The whole check runs once per input.** Every Super-Agent run in this eval ran the folder's check on the merged result, and it passed in all 21.
- **The planner chose one ticket when the parts depend on each other.** `multi-dependent-median` was planned as one ticket in 3 of 3 runs, where the earlier run split it into two ordered tickets. No plan needed the automatic merge into one ticket.
- **No merge conflicts.** The planner kept scopes disjoint: 0 conflicts in 30 tickets.
- **Subagents were never used.** Across 21 runs the agent made no `spawn_subagent` call.
- **Parallel workers did not save time here.** Each task takes a single session under 12 s, so planning, worktrees and independent checks cost more than parallel work saves.

## Status the results support

| Capability | Status | Why |
| --- | --- | --- |
| Single session (`agent-forge run`) | default | Same verified rate as the others, at the lowest cost and time. |
| Subagents (`--subagents`) | opt-in, experimental | Parity on outcome and cost, never used on these tasks. |
| Super-Agent (`agent-forge super`, Studio) | experimental | Parity on outcome at 1.4 times the cost and 1.5 times the time; no task here is large enough to show a gain. |

## Limits

- Small tasks and one cheap model. Every task fits one context, so the eval cannot show gains on work too large for one session. The single session's 100% leaves no room to show a gain on these tasks.
- 21 runs per configuration. The intervals are wide; a gap smaller than about 20 points is not significant.
- Human interruptions count Super-Agent inbox items. A single run with `approval_mode = "auto"` cannot stop for a person, so its 0 is by construction.
