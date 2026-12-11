# LLM ticket planner versus the heuristic split, December 2026

**Result:** on 8 routing cases, the LLM planner on Claude Haiku 5.5 met every constraint in 23 of 24 runs (96%). The heuristic split met 6 of 8. The planner is now the default router whenever its provider has a key. The heuristic stays as the fallback and for deterministic tests.

This eval answers [#298](https://github.com/akoita/agent-forge/issues/298). It ran on 2026-12-10 under a $0.20 cap and spent $0.0073.

## Setup

- **Harness:** `python -m agent_forge.eval.planner_eval --max-usd 0.2 --repeats 3 --output-dir <dir>` ([source](../../agent_forge/eval/planner_eval.py)). `--dry-run` grades the heuristic alone and spends nothing.
- **What runs:** routing only. Each case is a small placeholder repository and one request. No worker or sandbox runs.
- **Model:** `claude-haiku-5-5` for the planner, three runs per case. The heuristic is deterministic, so it runs once.
- **Grading:** a plan passes when it meets every constraint of its case:

| Constraint | Meaning |
| --- | --- |
| `parallel` | Independent parts land in separate tickets with no dependency path between them. |
| `ordered` | Work that needs other work waits for it: same ticket, or a dependency. |
| `external` | A push, deploy or delete is flagged as an external action. |
| `max_tickets` | The plan uses no more tickets than the work needs. |

## Results

| Planner | Passed | Pass rate (95% CI) | Fallbacks | Cost | Mean latency |
| --- | --- | --- | --- | --- | --- |
| heuristic | 6/8 | 75% (41% to 93%) | 0 | $0 | 0 ms |
| LLM (Haiku 5.5) | 23/24 | 96% (80% to 99%) | 0 | $0.0073 | 2.5 s |

Raw results: [planner-eval.md](super-planner-2026-12/planner-eval.md), with [JSON](super-planner-2026-12/planner-eval.json) beside it.

## What it shows

- **The heuristic needs list markers.** A request written as prose (`prose-two-bugs`) became one ticket, so its two independent fixes could not run in parallel. The planner split it in every run.
- **The heuristic misses unlisted risky actions.** "Push the branch to origin" is not in its keyword list, so `destructive-push` was not flagged. The planner flagged it every time. A planner cannot clear the flag: a ticket whose text names a known destructive action is flagged whatever the model says.
- **The planner's one miss was over-caution.** In one run of `list-three-modules` it chained three independent fixes, which is safe but serial.
- **Planning is cheap.** About 1,000 tokens and 2.5 seconds per request on Haiku. The call's tokens count against the run's token budget.

## With structured outputs

On 2026-12-11 the planner started sending its plan's JSON schema as a structured-output format ([#565](https://github.com/akoita/agent-forge/pull/565)). A re-run on Haiku 5.5 gave the same result: 23 of 24 runs passed, with no fallbacks, for $0.0093. The schema adds input tokens, so a plan costs about a quarter more. Raw results: [planner-eval-structured.md](super-planner-2026-12/planner-eval-structured.md).

## Limits

- Eight hand-written cases and one model family. The intervals are wide, and the result says the planner is no worse than the heuristic, not how it does on large repositories.
- Routing quality only. Whether better tickets give better verified outcomes is measured in the orchestration comparison ([#301](https://github.com/akoita/agent-forge/issues/301)).
