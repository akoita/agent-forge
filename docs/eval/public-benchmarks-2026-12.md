# Public benchmarks: Terminal-Bench 2.0 and SWE-bench Pro, December 2026

**Result:** Agent Forge ran the same seeded subsets of two public benchmarks on two vendors' economy models. Both subsets ran locally through the [Harbor adapter](../../plugins/harbor_adapter/README.md) and are not leaderboard submissions.

| Benchmark | Claude Haiku 5.5 (Anthropic) | gpt-6-luna (OpenAI) |
| --- | --- | --- |
| Terminal-Bench 2.0, 15 tasks | 8 passed, 53% (95% CI 27% to 80%) | 6 passed, 40% (13% to 67%) |
| SWE-bench Pro, 50 tasks | 27 of the 43 graded correctly, 63% (49% to 77%) | 24 of 50, 48% (34% to 62%) |
| SWE-bench Pro, the 43 tasks graded for both | 27 | 21 |
| Cost of the graded trials | $0.92 | $1.03 |

- **No proven winner:** Haiku solved more, but on so few tasks the gap could be chance (paired exact test on SWE-bench Pro: p = 0.11).
- **Our token budget held gpt-6-luna back:** 27 of its 50 SWE-bench Pro runs stopped at the 1,000,000-token budget, against 7 of 43 for Haiku.

> **Corrected on 2026-12-22.** This report first gave Haiku 27 of 50 (54%) on SWE-bench Pro. Seven of the 23 failures were not the agent's: a bug in our adapter made the verifier fail them whatever the agent did. They are now excluded. See [the restore bug](#findings-that-changed-the-harness).

This report answers [#279](https://github.com/akoita/agent-forge/issues/279) and [#280](https://github.com/akoita/agent-forge/issues/280).

## Setup

| Item | Value |
| --- | --- |
| Dates | Haiku on 2026-12-16, gpt-6-luna on 2026-12-22 |
| Models | `claude-haiku-5-5` (profile `anthropic-haiku55`) and `gpt-6-luna` (profile `openai-gpt6-luna`), temperature 0, default reasoning settings |
| Harness, Haiku | Agent Forge 0.18.0. Terminal-Bench at `1fcf632` plus the spend ledger; SWE-bench Pro at `7542d85` (prompt caching fix) |
| Harness, gpt-6-luna | Agent Forge 0.20.0 at `01f1666`. Most SWE-bench Pro trials also had the Git restore fix of [#774](https://github.com/akoita/agent-forge/pull/774), which changes only what the verifier sees |
| Runner | Harbor 0.28.0, Docker environment, agent on the host, tools in the task container |
| Terminal-Bench | `harbor-framework/terminal-bench-2` at `2fd12b8`; 15 of 89 tasks, `random.Random(279).sample` |
| SWE-bench Pro | public split from `harbor-framework/harbor-datasets` at `37db108`; 50 of 731 tasks, `random.Random(280).sample` |
| Budgets per trial | Terminal-Bench: 50 turns, $0.15. SWE-bench Pro: 75 turns, $0.20. Both: 1,000,000 tokens, each task's own agent timeout |
| Spend cap | $5 per campaign, one campaign per date, enforced by the adapter's [spend ledger](../../plugins/harbor_adapter/README.md#cap-total-spend-across-trials) |
| Attempts | 1 per task (pass@1) |

Task lists, per-trial outcomes, tokens and cost are in [`public-benchmarks-2026-12/`](public-benchmarks-2026-12/). Confidence intervals are 10,000-sample bootstrap intervals over tasks.

## Terminal-Bench 2.0 subset

| Model | Passed (95% CI) | Cost | Cost per solved task | Tokens per solved task | Cache hit rate |
| --- | --- | --- | --- | --- | --- |
| Claude Haiku 5.5 | 8/15, 53% (27% to 80%) | $0.31 | $0.039 | 316,000 | 0% (before the fix below) |
| gpt-6-luna | 6/15, 40% (13% to 67%) | $0.20 | $0.034 | 1,242,000 | 93% |
| Gemini 4 Hydrogen | not measured | $0.01 | n/a | n/a | n/a |

| Task | Difficulty | Haiku 5.5 | gpt-6-luna | Why it failed |
| --- | --- | --- | --- | --- |
| caffe-cifar-10 | medium | fail | fail | Haiku: agent timeout (20 min) during model training. Luna: token budget |
| code-from-image | medium | pass | fail | Luna: token budget |
| compile-compcert | medium | pass | fail | Luna: token budget |
| distribution-search | medium | pass | pass | |
| dna-assembly | hard | fail | fail | Haiku: wrong answer, stopped early. Luna: token budget |
| extract-moves-from-video | hard | fail | fail | Environment: needs `youtube.com`, blocked here |
| financial-document-processor | medium | pass | pass | |
| kv-store-grpc | medium | pass | pass | |
| mailman | medium | pass | pass | |
| make-mips-interpreter | hard | fail | fail | Haiku: wrong answer, stopped early. Luna: token budget |
| mteb-retrieve | medium | fail | fail | Environment: needs `huggingface.co`, blocked here |
| multi-source-data-merger | medium | pass | pass | |
| protein-assembly | hard | fail | fail | Environment: needs `rcsb.org` and `uniprot.org`, blocked here |
| prove-plus-comm | easy | pass | pass | |
| reshard-c4-data | medium | fail | fail | Environment: its test downloads from `huggingface.co`, blocked here |

Turns, tokens and cost per trial are in the data files.

**Diagnosis.** Four of the 15 tasks could not pass on this network. On the other 11, Haiku passed 8 and gpt-6-luna 6. All 5 of gpt-6-luna's remaining failures hit the 1,000,000-token budget. Haiku instead stopped early with a wrong answer twice and timed out once.

## SWE-bench Pro subset

| Model | Passed (95% CI) | Cost | Cost per solved task | Tokens per solved task | Cache hit rate |
| --- | --- | --- | --- | --- | --- |
| Claude Haiku 5.5 | 27/43, 63% (49% to 77%) | $0.61 | $0.023 | 706,000 | 92% |
| gpt-6-luna | 24/50, 48% (34% to 62%) | $0.82 | $0.034 | 1,601,000 | 94% |
| Gemini 4 Hydrogen | not run (no quota) | n/a | n/a | n/a | n/a |

On the 43 tasks graded for both models, 19 passed on both, 8 only on Haiku, 2 only on gpt-6-luna, and 14 on neither.

| Repository | Haiku 5.5 | gpt-6-luna |
| --- | --- | --- |
| qutebrowser | 7/7 | 5/7 |
| internetarchive/openlibrary | 5/8 | 6/8 |
| tutao/tutanota | 3/3 | 2/3 |
| ansible | 2/5 | 2/5 |
| element-hq/element-web | 2/2 | 2/2 |
| future-architect/vuls | 2/4 | 2/4 |
| navidrome | 2/5 | 0/5 |
| nodebb | 2/3 | 1/3 |
| protonmail/webclients | 1/1 (3 excluded) | 2/4 |
| gravitational/teleport | 1/4 (4 excluded) | 2/8 |
| flipt-io/flipt | 0/1 | 0/1 |

| Run outcome | Haiku passed | Haiku failed | gpt-6-luna passed | gpt-6-luna failed |
| --- | --- | --- | --- | --- |
| Agent finished on its own | 24 | 12 | 16 | 7 |
| Agent hit the 1,000,000-token budget | 3 | 4 | 8 | 19 |

**Diagnosis.** The two models fail differently.

- **Haiku** mostly finishes with a patch that fails the hidden tests (12 of 16 failures). Its median run used 14 of 75 turns.
- **gpt-6-luna** mostly runs out of tokens (19 of 26 failures). Its median run used 26 turns, and its mean trial read 759,000 input tokens against 430,000 for Haiku. When it finished on its own, it passed 16 of 23.
- **The budget counts cached input at full weight.** 94% of gpt-6-luna's input came from the cache and a trial cost about $0.016, so the token budget stopped runs long before the $0.20 cost cap. Whether a larger budget would raise its score has not been measured. Since [#788](https://github.com/akoita/agent-forge/issues/788), cached input counts at a tenth, so a rerun would not be comparable with these scores.
- **Go repositories did worst for both:** `teleport`, `vuls`, `navidrome` and `flipt` passed 5 of 14 on Haiku and 4 of 18 on gpt-6-luna.

**Integrity checks.**

- **Later history hidden:** every trial ran with `isolate_git_history`. Between 223 and 57,975 commits were hidden per task. Spot checks of trajectories found `git log` and `git diff` only on the task's own history.
- **Verifier audit:** Harbor's `nop` agent, which changes nothing, ran on 10 of Haiku's 27 passed tasks, sampled with `random.Random(2801)`, and on four of the five tasks that only gpt-6-luna passed. It failed all of them, so the verifier does not pass an untouched repository. The lists are in `swe-bench-pro-null-audit.json`.
- **Infrastructure reruns:** trials that failed outside the agent were rerun. The causes were a full disk, Docker Hub's pull limit, restarts of the cloud container, and, for one gpt-6-luna trial, the restore bug. The first correctly graded trial counts.
- **Seven Haiku tasks excluded:** their verifier could not check out its own tests, so it always reported a failure (finding 4). The patches were not kept, so they could not be graded again. `swe-bench-pro-haiku.json` lists them under `invalid`.

## Gemini 4 Hydrogen: not measured

The Gemini run started right after the Haiku run. The first trial got HTTP 503 ("high demand") five times. The next trial used 5 calls and then got `quota exhausted`, and every later trial stopped at its first call. The key is on the free tier, whose daily quota is small. Following the campaign rule, the run was not moved to a paid or larger model. OpenAI's economy model, `gpt-6-luna`, became the second vendor instead.

## Findings that changed the harness

1. **Later Git history was visible.** SWE-bench Pro images ship the full upstream clone. In the first task, `git log --all` reached 16,032 commits past the task's base, including the fixing commit. The adapter's new `isolate_git_history` option hides them while the agent runs and restores the objects for the verifier. Every SWE-bench Pro trial here ran with it; the deterministic oracle still scores 1.0 with it on.
2. **Prompt caching was off.** Harbor trials run without the context engine, so no cache key was sent and Anthropic cached nothing: 0% cache hits over 2.4 million input tokens on Terminal-Bench. Commit `7542d85` sends the run id as the cache key when there is no context engine. On SWE-bench Pro, the cache hit rate went from 0% to 88%, and the cost per task fell about four times. Ten SWE-bench Pro trials that ran before the fix were discarded and rerun, so the reported subset is all on one harness.
3. **Cost is the ledger's estimate.** It prices tokens with the repository's table. Cache writes are priced as plain input, which understates them by 25% of a small share; the real invoice may be slightly higher.
4. **Hidden Git history was not restored on Alpine images.** The adapter put the pruned objects back with `cp -n`. BusyBox `cp`, used by Alpine, skips the whole tree and still exits 0. The verifier then failed to check out its tests and graded the trial as a wrong answer. Seven of the 50 SWE-bench Pro tasks use such an image. The adapter now restores with `tar` and checks that every original ref is readable. A failed restore stops the trial with an error instead of a false failure. The bug was found on 2026-12-22, during a second run.

## Limits of this evidence

- **Economy models only.** Both are their vendor's cheap tier. A frontier model would likely score higher.
- **Two harness versions.** The models ran six days and two releases apart, so a small part of the gap may come from the harness.
- **Subsets.** 15 of 89 Terminal-Bench tasks and 50 of 731 SWE-bench Pro tasks (43 graded for Haiku), one attempt each. The intervals are wide.
- **Not leaderboard-eligible.** The run used a local network shim, below, and a subset.
- **No network in most of Haiku's SWE-bench Pro containers.** The proxy's port changed when the cloud container restarted, so 40 of the 50 trials ran with no working network inside the task container. The agent still reached the model; only commands in the container were offline. SWE-bench Pro images ship their dependencies, and the official harness also runs offline. gpt-6-luna's containers could reach the allowlisted hosts.
- **Network shim.** The cloud container that ran both campaigns reaches only allowlisted hosts through a proxy. Task containers used host networking with the proxy and its CA, and the agent wrapper copied `uv` into the container after the agent finished, because the official verifier installs `uv` from `astral.sh`, which is blocked. Test assertions were unchanged. Plain-HTTP `apt` was refused by the proxy, in the agent's commands and in verifier setup.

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

For gpt-6-luna, export `OPENAI_API_KEY` and pass `--model openai-gpt6-luna`.

For SWE-bench Pro, take the task directories listed in `swe-bench-pro-tasks.txt` from `harbor-framework/harbor-datasets` at `37db108` (`datasets/swebenchpro/`), and add `--ak max_iterations=75 --ak max_cost_usd=0.20 --ak isolate_git_history=true`. Each image is 1.5 to 6 GB; delete images between batches if disk is short.

Expected result: Harbor prints `Trials`, `Exceptions` and `Mean` per job, and each trial writes `agent/agent-forge-result.json`. If a trial fails at start with `Spend cap reached`, the ledger is spent: use a new ledger file.
