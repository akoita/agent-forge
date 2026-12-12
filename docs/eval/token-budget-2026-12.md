# Token budget sizing, December 2026

**Result:** the old default of 200,000 tokens per run stopped both measured runs on Claude Haiku 5.5 at step 9 or 10, far before the 25-step limit. Defaults now allow 40,000 tokens per step, so the default run budget is 1,000,000 tokens and the step limit ends a normal run.

This note is for maintainers who change run limits. It records the measurements behind `agent_forge/token_budget.py`.

## Why the old budget ran out early

`max_tokens_per_run` counts every token of every model call. Each step sends the whole conversation again, so the prompt grows with the history and the run total grows faster than the step count.

```mermaid
flowchart LR
    S1["Step 1: 7.5k prompt"] --> S5["Step 5: 19k prompt"] --> S10["Step 10: 31k prompt"] --> S18["Step 18: 38k prompt"]
    S10 -. "running total passes 200k" .-> Stop["Old budget stops the run"]
```

## Setup

- **Model:** `claude-haiku-5-5`, default effort, Anthropic prompt caching on.
- **Harness:** `agent-forge run` at revision `01aa1b8`, Docker sandbox, 25 steps, token budget raised to 5,000,000 so it could not stop the run.
- **Repository:** a scratch Git repository holding a copy of the `packaging` library (about 4,000 lines) as `src/pkgver`.
- **Tasks:** two realistic multi-file changes with tests:
  1. Add `Version.bump(part)` and `SpecifierSet.max_satisfying(versions)`, write tests, fix failures, document both.
  2. Add a requirements-file parser with includes, cycle detection, line continuations and markers, with tests.

## Results

| Task | Steps | Total tokens | Mean per step | Last prompt | Passes 200k at step | Cost |
| --- | --- | --- | --- | --- | --- | --- |
| 1. bump and max_satisfying | 18 | 487,055 | 27,058 | 38,092 | 10 | $0.044 |
| 2. requirements parser | 10 | 244,906 | 24,490 | 29,337 | 9 | $0.024 |

Both runs completed. Under the old default both would have stopped mid-task. Per-call numbers are in [token-budget-2026-12/runs.json](token-budget-2026-12/runs.json).

The 12 short benchmark tasks in the [harness ablation](harness-ablation-2026-12.md) finish in 3 to 6 steps and 16,000 to 48,000 tokens, so they never reached the old limit. That is why the benchmark did not show the problem.

## Decision

| Budget | Steps | Old default | New default |
| --- | --- | --- | --- |
| `agent.max_tokens_per_run` | 25 | 200,000 | 1,000,000 |
| `subagents.max_tokens` | 10 | 60,000 | 400,000 |
| `super_agent.default_ticket_max_tokens` | 12 | 80,000 | 480,000 |
| `super_agent.thread_max_tokens` | 40 | 500,000 | 1,600,000 |
| `super_agent.max_total_tokens` | 12 tickets | 4,000,000 | 6,000,000 |

- **40,000 tokens per step** sits above the late-run prompt size measured here (38,000) and covers the 25-step projection of task 1, about 830,000 tokens.
- **The token budget stays a runaway guard.** It still stops a run whose prompts balloon. Use `max_cost_usd` to cap spend, since cached prompt tokens cost a tenth of fresh ones.
- **Explicit settings win.** A project that sets any of these keys keeps its value.

## Follow-up: history caching

In the runs above, only the 7,248-token system prompt and tool prefix was cached. The conversation history was sent uncached on every step, so most prompt tokens were billed at the full rate. [#521](https://github.com/akoita/agent-forge/issues/521) marks the last message of each request for caching, so the next step reads the history back.

Two runs on 10 December 2026 with that change, on the same model and limits:

| Task | Steps | Prompt tokens | Read from cache | Before #521 | Cost | Cost with only the prefix cached |
| --- | --- | --- | --- | --- | --- | --- |
| 1. bump and max_satisfying | 16 | 443,283 | 91% | 26% | $0.015 | $0.035 |
| 2. requirements parser | 17 | 469,737 | 93% | 30% | $0.017 | $0.039 |

Both runs completed. Caching the history cut the cost by about 55%. Per-call numbers and the task prompts are in [token-budget-2026-12/runs-history-cache.json](token-budget-2026-12/runs-history-cache.json).

- **The runs are not a like-for-like repeat.** The task prompts were rewritten from the descriptions above, and the `packaging` copy was larger (about 13,700 lines). The last column therefore prices the new runs' own tokens, counting the whole first prompt as the cached prefix. It is an estimate, not a second set of runs.
- **One run per task, on Haiku 5.5 only.**
- **Measured on a development branch.** The runs used v0.12.0 plus a separate implementation that marks the same last message. The merged change is [#546](https://github.com/akoita/agent-forge/pull/546), which also groups parallel tool results. The 4,096-token output cap still applied; it has since been raised ([#549](https://github.com/akoita/agent-forge/pull/549)).
- **Reported cost is slightly low.** Agent Forge prices cache writes as normal input, but Anthropic charges 1.25 times that. The costs in this table include the extra charge. The run summaries and `--max-cost` do not, and came out up to 6% lower.

## Reproduce

Start Docker and have a sandbox image, then run with the budget lifted:

```bash
AGENT_FORGE_AGENT_MAX_TOKENS_PER_RUN=5000000 ANTHROPIC_API_KEY=... \
  agent-forge run --repo /path/to/scratch-repo --provider anthropic \
  --model claude-haiku-5-5 --max-iterations 25 --max-cost 1.0 \
  --output-format json --task "..."
```

Expected: the JSON result lists the run directory. Its `journal.jsonl` holds one `llm_response` entry per step with `usage.prompt_tokens`, `usage.cached_prompt_tokens` and `usage.completion_tokens`.
