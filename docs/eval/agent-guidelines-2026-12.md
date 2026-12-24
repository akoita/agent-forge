# Agent guidelines A/B, December 2026

**Result:** the [shared guidelines](../features/agent-guidelines.md) did not measurably change coding results on Claude Haiku 5.5. With them, 61 of 70 runs were verified; without them, 62 of 70. They add 15% more tokens and 3% more cost. Agent Forge keeps them, for how agents report, handle private details and take care with actions.

This page is for a maintainer who wants to change the guidelines or run the comparison again.

## Setup

- **Harness:** commit `a28cdba`, run on 2026-12-24. The only difference between the arms is the guidelines and the start date after them.
- **Model:** `claude-haiku-5-5`. No other model was run.
- **Tasks:** the full benchmark corpus, 14 tasks, 5 attempts each, so 70 runs per arm.
- **Limits:** 15 steps and 150,000 tokens per run, 6 runs at a time, in the native Linux sandbox.
- **Verified:** the change passes the task's visible and hidden tests in a clean checkout with the network off.

## Results

| Variant | Runs | Verified | 95% CI | Total tokens | Total cost | Mean steps | Tool errors |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `default` (with guidelines) | 70 | 61 (87%) | 77% to 93% | 1,968,314 | $0.0880 | 4.33 | 70 |
| `no_guidelines` | 70 | 62 (89%) | 79% to 94% | 1,706,710 | $0.0854 | 4.24 | 66 |

Two tasks failed in both arms. The other 12 passed every attempt in both.

| Task | `default` | `no_guidelines` |
| --- | --- | --- |
| `fix-env-template-expander` | 1 of 5 | 2 of 5 |
| `fix-lru-cache-eviction` | 0 of 5 | 0 of 5 |

## What it does not show

- **Behaviour.** The corpus checks code, not whether an agent leaves private details out or reports honestly. The guidelines are not shown to improve either.
- **Harder work.** Most tasks pass every time, so a small effect would not show.
- **Transcripts.** The run kept none, so the failures were not traced. `fix-lru-cache-eviction` has a hidden test that expects `LRUCache(0)` to raise `ValueError`, which its prompt never mentions.

Costs are Agent Forge's estimates and leave out the surcharge on cache writes.

## Run it again

You need an Anthropic API key and a working sandbox (`agent-forge doctor`). The spend cap is checked between variants, not during one.

```bash
python -m agent_forge.eval.harness_ablation --model claude-haiku-5-5 \
    --suite full --attempts 5 --concurrency 6 --max-usd 0.25 \
    --variant default --variant no_guidelines --output-dir /tmp/guidelines
```

It prints a table like the one above and writes each arm's results to the output folder.
