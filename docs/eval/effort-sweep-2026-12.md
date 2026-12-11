# Reasoning effort sweep on Haiku 5.5, December 2026

**Result:** on the 14 benchmark tasks with Claude Haiku 5.5, `low` effort verified as many runs as the default (62 of 70) for 21% less cost, 18% fewer tokens and 15% less time. `medium` matched the default within noise. Agent Forge keeps sending no effort by default; set `agent.reasoning_effort = "low"` for cheap Haiku runs.

This answers finding 10 of the December 2026 Claude API audit. The sweep ran on 2026-12-11 under a $1 cap and spent $0.25. The audit named Sonnet 5.5; the sweep ran on Haiku 5.5 to keep cost down, so it says nothing about Sonnet.

## Setup

- **Harness:** `python -m agent_forge.eval.harness_ablation --variant default --variant effort_medium --variant effort_low --attempts 5` ([guide](../testing.md#compare-reasoning-effort-levels)), on `main` at `c2940c9`.
- **Model:** `claude-haiku-5-5`, temperature 0. `default` sends no effort, so the model uses its own default (`high`). The other arms send `output_config.effort` on every call.
- **Tasks:** the full benchmark corpus, 14 tasks, 5 attempts each, so 70 runs per arm.
- **Limits:** 15 steps and 150,000 tokens per run, the same for every arm.
- **Verified:** the change passes the task's visible and hidden tests in a clean checkout with the network off.

## Results

| Arm | Runs | Verified | Total tokens | Total cost | Mean steps | Tool calls | Mean latency |
| --- | --- | --- | --- | --- | --- | --- | --- |
| default (`high`) | 70 | 62 (89%) | 1,666,793 | $0.0897 | 4.19 | 391 | 10.3 s |
| `medium` | 70 | 61 (87%) | 1,725,014 | $0.0914 | 4.29 | 400 | 10.5 s |
| `low` | 70 | 62 (89%) | 1,374,741 | $0.0704 | 3.64 | 361 | 8.7 s |

Raw results: [ablation.md](effort-sweep-2026-12/ablation.md), with each arm's JSON beside it.

## What it shows

- **Low effort costs less and loses nothing here.** Every arm failed the same two tasks: `fix-lru-cache-eviction` in every attempt, as in the [harness ablation](harness-ablation-2026-12.md), and `fix-env-template-expander` in 3 or 4 of 5.
- **Medium is not a middle ground on Haiku.** It used slightly more tokens than the default, which suggests Haiku 5.5 already thinks little at `high` on tasks this small.
- **The corpus is easy.** Most tasks pass at every level, so this sweep cannot show what low effort costs on harder work. Measure on harder tasks before lowering effort for long multi-file runs.

## Not measured

- Sonnet 5.5 and Opus 5.5. Run the same command with `--model claude-sonnet-5-5` when a budget allows.
- Studio sessions, which do not use the benchmark limits.
