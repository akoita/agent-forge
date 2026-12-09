# Harness ablation: tool set and verify rule, December 2026

**Result:** on the 12 benchmark tasks with Claude Haiku 5.5, removing three overlapping tools lost nothing and cut tokens per run by 21%. Removing the "verify your changes" rule saved nothing. Agent Forge now leaves the three tools out of the default coding set and keeps the rule.

This eval answers [#507](https://github.com/akoita/agent-forge/issues/507) and [#508](https://github.com/akoita/agent-forge/issues/508) in milestone 27 ([epic #510](https://github.com/akoita/agent-forge/issues/510)). It ran on 2026-12-09 under a $2 cap and spent $0.28.

## Setup

- **Harness:** `python -m agent_forge.eval.harness_ablation` ([source](../../agent_forge/eval/harness_ablation.py)), on the benchmark runner at revision `61df4f0`.
- **Model:** `claude-haiku-5-5`, temperature 0. No other model family was run.
- **Tasks:** the 12 benchmark corpus tasks (4 smoke, 8 full), 5 attempts each, so 60 runs per variant.
- **Limits:** 15 steps, 150,000 tokens, 300 s per run. The same for every variant.
- **Verified:** the change passes the task's visible and hidden tests in a clean checkout with the network off.

Each variant changes one thing from `default`:

| Variant | Change |
| --- | --- |
| `default` | The harness as it was: 17 tools, rule 3 asks the agent to verify its changes |
| `trimmed_tools` | No `apply_patch`, `list_directory` or `search_codebase` |
| `no_verify_rule` | Rule 3 keeps only the advice on exit statuses, not "verify they work" |

## Results

| Variant | Runs | Verified | 95% CI | Mean cost | Mean tokens | Mean steps | Tool errors |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `default` | 60 | 53 (88%) | 78% to 94% | $0.0016 | 26,878 | 3.72 | 61 |
| `trimmed_tools` | 60 | 55 (92%) | 82% to 96% | $0.0015 | 21,236 | 3.42 | 64 |
| `no_verify_rule` | 60 | 54 (90%) | 80% to 95% | $0.0017 | 27,438 | 3.80 | 88 |

Raw results: [summary](harness-ablation-2026-12/ablation.md), with each variant's JSON beside it. "Tool errors" counts tool calls that returned an error or a non-zero exit, such as a failing test run.

## What it shows

- **The overlapping tools cost tokens and bought nothing.** Without them, runs used 21% fewer tokens and 7% less money, and solved as many tasks. Most of the saving is the three tool definitions, which every model call carries, so it does not depend on the model.
- **The verify rule is cheap to keep.** Without it, cost rose 6% and failed tool calls rose, with no gain in solved tasks. Haiku 5.5 checked its work either way. The harness's own final verification runs regardless.
- **The same tasks failed everywhere.** `fix-lru-cache-eviction` failed every attempt in every variant, as in the [swarm pilot](swarms-2026-12.md). `fix-env-template-expander` passed 3, 5 and 4 times out of 5.
- **The sample is small.** The intervals overlap. The token saving is the robust finding; the verified-rate differences are not.

## Decisions

| Item | Decision | Why |
| --- | --- | --- |
| [#507](https://github.com/akoita/agent-forge/issues/507) tool set | Leave out `apply_patch`, `list_directory` and `search_codebase` by default | No loss, 21% fewer tokens |
| [#508](https://github.com/akoita/agent-forge/issues/508) verify rule | Keep it for every model | Removing it saved nothing |

Roles without a shell, such as research subagents and swarm reviewers, still get `list_directory` and `search_codebase`. Code that needs all three calls `create_default_registry(overlapping_tools=True)`.

## Next runs

- Harder tasks, where the variants can differ in solved rate.
- A second model family within its free quota, since the decisions apply to every provider.

To reproduce, start Docker, build the sandbox image, and run:

```bash
ANTHROPIC_API_KEY=... python -m agent_forge.eval.harness_ablation \
  --attempts 5 --concurrency 3 --max-usd 2 --output-dir /tmp/ablation
```

Expected: one JSON line per variant, then the table above in `/tmp/ablation/ablation.md`.
