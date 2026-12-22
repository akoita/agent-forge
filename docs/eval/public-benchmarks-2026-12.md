# Public benchmarks: Terminal-Bench 2.0 and SWE-bench Pro, December 2026

**Result:** on Claude Haiku 5.5, Agent Forge passed 8 of 15 Terminal-Bench 2.0 tasks (53%, 95% CI 27% to 80%) and 27 of the 43 SWE-bench Pro tasks that were graded correctly (63%, 95% CI 49% to 77%). Both are seeded subsets, run locally through the [Harbor adapter](../../plugins/harbor_adapter/README.md), and are not leaderboard submissions. Gemini 4 Hydrogen, the second vendor, could not be measured: its free-tier quota ran out after 5 model calls. The campaign settled $1.64 of a $5 cap; trials cancelled mid-run count at their full per-trial caps, so the ledger's upper bound is $3.19.

> **Corrected on 2026-12-22.** This report first gave SWE-bench Pro as 27 of 50 (54%). Seven of the 23 failures were not the agent's: a bug in our adapter made the verifier fail them whatever the agent did. They are now excluded. See [the restore bug](#findings-that-changed-the-harness).

This report answers [#279](https://github.com/akoita/agent-forge/issues/279) and [#280](https://github.com/akoita/agent-forge/issues/280) in part. It is the first public-benchmark evidence for Agent Forge. It is not yet the two-vendor baseline those issues ask for.

## Setup

| Item | Value |
| --- | --- |
| Date | 2026-12-16 |
| Model | `claude-haiku-5-5` (profile `anthropic-haiku55`), temperature 0, default reasoning settings |
| Harness | Agent Forge 0.18.0. Terminal-Bench at `1fcf632` plus the spend ledger; SWE-bench Pro at `7542d85` (prompt caching fix) |
| Runner | Harbor 0.28.0, Docker environment, agent on the host, tools in the task container |
| Terminal-Bench | `harbor-framework/terminal-bench-2` at `2fd12b8`; 15 of 89 tasks, `random.Random(279).sample` |
| SWE-bench Pro | public split from `harbor-framework/harbor-datasets` at `37db108`; 50 of 731 tasks, `random.Random(280).sample` |
| Budgets per trial | Terminal-Bench: 50 turns, $0.15. SWE-bench Pro: 75 turns, $0.20. Both: 1,000,000 tokens, each task's own agent timeout |
| Spend cap | $5 for every trial together, enforced by the adapter's [spend ledger](../../plugins/harbor_adapter/README.md#cap-total-spend-across-trials) |
| Attempts | 1 per task (pass@1) |

Task lists, per-trial outcomes, tokens and cost are in [`public-benchmarks-2026-12/`](public-benchmarks-2026-12/). Confidence intervals are 10,000-sample bootstrap intervals over tasks.

## Terminal-Bench 2.0 subset

| Model | Passed (95% CI) | Cost | Cost per solved task | Tokens per solved task | Cache hit rate |
| --- | --- | --- | --- | --- | --- |
| Claude Haiku 5.5 | 8/15, 53% (27% to 80%) | $0.31 | $0.039 | 316,000 | 0% (before the fix below) |
| Gemini 4 Hydrogen | not measured | $0.01 | n/a | n/a | n/a |

| Task | Difficulty | Result | Turns | Cost | Failure category |
| --- | --- | --- | --- | --- | --- |
| caffe-cifar-10 | medium | fail | n/a | $0.00 | Agent timeout (20 min) during model training |
| code-from-image | medium | pass | 8 | $0.006 | |
| compile-compcert | medium | pass | 36 | $0.062 | |
| distribution-search | medium | pass | 7 | $0.010 | |
| dna-assembly | hard | fail | 14 | $0.048 | Wrong answer, stopped early |
| extract-moves-from-video | hard | fail | 8 | $0.006 | Wrong answer, stopped early |
| financial-document-processor | medium | pass | 17 | $0.025 | |
| kv-store-grpc | medium | pass | 8 | $0.008 | |
| mailman | medium | pass | 15 | $0.034 | |
| make-mips-interpreter | hard | fail | 14 | $0.066 | Wrong answer, stopped early |
| mteb-retrieve | medium | fail | 7 | $0.006 | Environment: needs `huggingface.co`, blocked here |
| multi-source-data-merger | medium | pass | 4 | $0.004 | |
| protein-assembly | hard | fail | 6 | $0.008 | Environment: needs `rcsb.org` and `uniprot.org`, blocked here |
| prove-plus-comm | easy | pass | 5 | $0.005 | |
| reshard-c4-data | medium | fail | 11 | $0.027 | Wrong answer, stopped early |

**Diagnosis.** The top failure category is the agent declaring a hard task done after a few turns with a wrong result (4 of 7 failures). It never used most of its 50-turn budget. Two failures came from this run's network allowlist, not the agent. Without them the rate is 8 of 13.

## SWE-bench Pro subset

| Model | Passed (95% CI) | Cost | Cost per solved task | Tokens per solved task | Cache hit rate |
| --- | --- | --- | --- | --- | --- |
| Claude Haiku 5.5 | 27/43, 63% (49% to 77%) | $0.61 | $0.023 | 706,000 | 92% |
| Gemini 4 Hydrogen | not run (no quota) | n/a | n/a | n/a | n/a |

| Repository | Passed |
| --- | --- |
| qutebrowser | 7/7 |
| internetarchive/openlibrary | 5/8 |
| tutao/tutanota | 3/3 |
| ansible | 2/5 |
| element-hq/element-web | 2/2 |
| future-architect/vuls | 2/4 |
| navidrome | 2/5 |
| nodebb | 2/3 |
| protonmail/webclients | 1/1 (3 excluded) |
| gravitational/teleport | 1/4 (4 excluded) |
| flipt-io/flipt | 0/1 |

| Run outcome | Passed | Failed |
| --- | --- | --- |
| Agent finished on its own | 24 | 12 |
| Agent hit the 1,000,000-token budget | 3 | 4 |

**Diagnosis.** As on Terminal-Bench, most failures (12 of 16) are the agent finishing with a patch that fails the hidden tests. The median run used 14 of its 75 turns. Go repositories did worst: `teleport`, `vuls`, `navidrome` and `flipt` passed 5 of 14. Seven runs hit the token budget, and three of those still passed because the patch was already in place.

**Integrity checks.**

- **Later history hidden:** every trial ran with `isolate_git_history`. Between 223 and 57,975 commits were hidden per task. Spot checks of trajectories found `git log` and `git diff` only on the task's own history.
- **Verifier audit:** Harbor's `nop` agent, which changes nothing, ran on 10 of the 27 passed tasks, sampled with `random.Random(2801)`. It failed all 10, so the verifier does not pass an untouched repository. The list is in `swe-bench-pro-null-audit.json`.
- **Infrastructure reruns:** three trials failed outside the agent (two on a full disk while hiding history, one Docker Compose failure) and were rerun once. The first graded trial without an infrastructure error counts.
- **Seven tasks excluded:** their verifier could not check out its own tests, so it always reported a failure (finding 4). The patches were not kept, so they could not be graded again. `swe-bench-pro-haiku.json` lists them under `invalid`.

## Gemini 4 Hydrogen: not measured

The Gemini run started right after the Haiku run. The first trial got HTTP 503 ("high demand") five times. The next trial used 5 calls and then got `quota exhausted`, and every later trial stopped at its first call. The key is on the free tier, whose daily quota is small. Following the campaign rule, the run was not moved to a paid or larger model. A second-vendor result needs either a paid Gemini key or another vendor's economy model.

## Findings that changed the harness

1. **Later Git history was visible.** SWE-bench Pro images ship the full upstream clone. In the first task, `git log --all` reached 16,032 commits past the task's base, including the fixing commit. The adapter's new `isolate_git_history` option hides them while the agent runs and restores the objects for the verifier. Every SWE-bench Pro trial here ran with it; the deterministic oracle still scores 1.0 with it on.
2. **Prompt caching was off.** Harbor trials run without the context engine, so no cache key was sent and Anthropic cached nothing: 0% cache hits over 2.4 million input tokens on Terminal-Bench. Commit `7542d85` sends the run id as the cache key when there is no context engine. On SWE-bench Pro, the cache hit rate went from 0% to 88%, and the cost per task fell about four times. Ten SWE-bench Pro trials that ran before the fix were discarded and rerun, so the reported subset is all on one harness.
3. **Cost is the ledger's estimate.** It prices tokens with the repository's table. Cache writes are priced as plain input, which understates them by 25% of a small share; the real invoice may be slightly higher.
4. **Hidden Git history was not restored on Alpine images.** The adapter put the pruned objects back with `cp -n`. BusyBox `cp`, used by Alpine, skips the whole tree and still exits 0. The verifier then failed to check out its tests and graded the trial as a wrong answer. Seven of the 50 SWE-bench Pro tasks use such an image. The adapter now restores with `tar` and checks that every original ref is readable. A failed restore stops the trial with an error instead of a false failure. The bug was found on 2026-12-22, during a second run.

## Limits of this evidence

- **One vendor.** Every result is Claude Haiku 5.5, an economy model. A frontier model would likely score higher.
- **Subsets.** 15 of 89 Terminal-Bench tasks and 43 of 731 SWE-bench Pro tasks, one attempt each. The intervals are wide.
- **Not leaderboard-eligible.** The run used a local network shim, below, and a subset.
- **No network in most SWE-bench Pro containers.** The proxy's port changed when the cloud container restarted, so 40 of the 50 graded SWE-bench Pro trials ran with no working network inside the task container. The agent still reached the model; only commands in the container were offline. SWE-bench Pro images ship their dependencies, and the official harness also runs offline.
- **Network shim.** The cloud container that ran this campaign reaches only allowlisted hosts through a proxy. Task containers used host networking with the proxy and its CA, and the agent wrapper copied `uv` into the container after the agent finished, because the official verifier installs `uv` from `astral.sh`, which is blocked. Test assertions were unchanged. Plain-HTTP `apt` was refused by the proxy, in the agent's commands and in verifier setup.

## Reproduce

Run on a machine with Docker and normal internet access; no shim is needed:

```bash
pip install -e ".[dev]" "harbor>=0.28,<0.29"
git clone https://github.com/harbor-framework/terminal-bench-2 tb2
git -C tb2 checkout 2fd12b88aafdd04a52c298e3940bcb189f9766d6
export ANTHROPIC_API_KEY=...   # never commit or print it
mkdir -p tb2-sub && for t in $(cat docs/eval/public-benchmarks-2026-12/terminal-bench-tasks.txt); do ln -s "$PWD/tb2/$t" tb2-sub/$t; done
harbor run -p tb2-sub --agent plugins.harbor_adapter.agent:AgentForgeHarborAgent \
  --model anthropic-haiku55 --ak max_iterations=50 --ak max_cost_usd=0.15 \
  --ak spend_ledger=$HOME/bench/ledger.json --ak spend_cap_usd=5 \
  -o jobs --job-name tb2-haiku -n 3 -y
```

For SWE-bench Pro, take the task directories listed in `swe-bench-pro-tasks.txt` from `harbor-framework/harbor-datasets` at `37db108` (`datasets/swebenchpro/`), and add `--ak max_iterations=75 --ak max_cost_usd=0.20 --ak isolate_git_history=true`. Each image is 1.5 to 6 GB; delete images between batches if disk is short.

Expected result: Harbor prints `Trials`, `Exceptions` and `Mean` per job, and each trial writes `agent/agent-forge-result.json`. If a trial fails at start with `Spend cap reached`, the ledger is spent: use a new ledger file.
