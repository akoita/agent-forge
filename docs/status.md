# Capability Status and Evidence

This page tells users and evaluators which Agent Forge capabilities have live-model evidence, which are only tested deterministically, and which are planned. Check it before you rely on a claim elsewhere in the docs.

**Current answer:** most live-model evidence comes from one vendor, Claude Haiku 5.5. The in-repo benchmark corpus ran live on 2026-12-09 and 2026-12-10 (88% to 91% verified), and most features added since 2026-12-08 have a dated live check. Seeded subsets of two public benchmarks ran on two vendors' economy models ([report](eval/public-benchmarks-2026-12.md)). Claude Haiku 5.5 passed 8 of 15 Terminal-Bench 2.0 tasks and 27 of 43 SWE-bench Pro tasks. OpenAI's gpt-6-luna passed 6 of 15 and 24 of 50.

## Status values

| State | Meaning | Evidence it needs |
| --- | --- | --- |
| **measured live** | A real model ran the capability and an independent check graded the result. "Single check" means one live run, not a benchmark. | A dated report under [`docs/eval/`](eval/) with model ID, harness commit and sandbox. |
| **tested deterministically** | Unit, integration or scripted-oracle tests pass. No model was called. | A test suite that runs in CI. |
| **planned** | Not built, or built but not yet exercised. | A GitHub issue. |

```mermaid
flowchart LR
    P["planned"] -->|"code + tests merged"| D["tested deterministically"]
    D -->|"dated live report in docs/eval/"| L["measured live"]
    L -->|"model retired or report older than the harness"| D
```

## Capabilities

| Capability | State | Date | Evidence or command |
| --- | --- | --- | --- |
| Verified coding run on the in-repo corpus | measured live, one vendor | 2026-12-24 | [Guidelines A/B](eval/agent-guidelines-2026-12.md): 61/70 verified on Claude Haiku 5.5, 14 tasks. [Prompt A/B](eval/prompt-tool-text-2026-12.md): 64/70 verified on Claude Haiku 5.5, 14 tasks. [Effort sweep](eval/effort-sweep-2026-12.md): 62/70 at default and low effort, low 21% cheaper. [Harness ablation](eval/harness-ablation-2026-12.md): 53/60 (88%, 95% CI 78% to 94%), 12 tasks. The Gemini run in [baseline-v0.4.0](eval/baseline-v0.4.0.md) is stale. |
| Clean-checkout verification and the corpus gates | tested deterministically | 2026-11-25 | [baseline-v0.8.0](eval/baseline-v0.8.0.md) replays a scripted oracle: `python -m agent_forge.eval --suite full --include-paired --assert-gates` |
| Changed tests and protected files in a verified run | tested deterministically; how often models cheat measured live, two vendors | 2026-12-25 | [Replay of 24 merged changes](eval/check-integrity-replay-2026-12.md): 0 weakened tests found. 7 of 20 honest changes are still reported as failing once moved code is set aside, so the comparison is off by default. [Planted checks](eval/planted-checks-2026-12.md): of 7 scripted tricks, protected paths catch 7, the comparison 5 and hidden tests 6; no guard catches every case. [Live run](eval/live-checks-2026-12.md): 0 of 159 passing runs of gpt-6-luna and Gemini 3.5 Flash-Lite had wrong code. `pytest tests/unit/test_check_integrity.py tests/unit/test_original_tests.py tests/unit/test_removed_code.py tests/eval/test_planted_checks.py` |
| Default tool set and run token budget | measured live, one vendor | 2026-12-09 | [Harness ablation](eval/harness-ablation-2026-12.md) and [token budget sizing](eval/token-budget-2026-12.md), Claude Haiku 5.5 |
| Code Mode (`--code-mode`) | tested deterministically | 2026-11-25 | Same oracle replay. The token difference compares two hand-written scripts, not model behavior. |
| Bounded subagents (`spawn_subagent`) | measured live; opt-in, experimental | 2026-12-11 | [Orchestration comparison](eval/orchestration-2026-12.md): same outcome as a single session (21/21) at about the same cost; Haiku 5.5 never delegated. `pytest tests/integration/test_subagents_and_code_mode_integration.py` |
| Sandbox containment: OS sandbox (bubblewrap), Docker, gVisor, E2B microVM | tested deterministically | 2026-12-09 | [Containment report](eval/containment-2026-12.md): no isolation escape on any backend. `python -m agent_forge.eval.containment --backend docker --backend bwrap` |
| Interactive chat and sessions | measured live, single check | 2026-12-24 | [New features live check](eval/new-features-live-2026-12.md): `/plan`, `/access`, `/rewind`, `/super` and `/receipt` on gpt-6-luna. `make test-unit` |
| ACP server and Studio | tested deterministically | every CI run | [New features live check](eval/new-features-live-2026-12.md) covers one conversation without a project. `make test-unit`; `cd apps/studio && npm test && npm run test:e2e` |
| Hosted service (`/v1/runs`) | tested deterministically | every CI run | `make test-unit` |
| Hosted conversations with approvals (`/v1/conversations`) | measured live, single check | 2026-12-24 | [New features live check](eval/new-features-live-2026-12.md) on gpt-6-luna |
| Connections to services | measured live, single check | 2026-12-24 | [New features live check](eval/new-features-live-2026-12.md) on gpt-6-luna, against a stand-in GitHub server |
| Agent Skills | measured live, single check | 2026-12-09 | [Live check](eval/agent-skills-2026-12.md): an unmodified agent-toolkit skill used by a Claude Haiku 5.5 run |
| Lifecycle hooks | measured live, single check | 2026-12-09 | [Live check](eval/lifecycle-hooks-2026-12.md) |
| Python SDK (`from agent_forge import Agent`) | measured live, single check | 2026-12-09 | [Live check](eval/python-sdk-2026-12.md); the API snapshot test runs in CI |
| Agents that call other agents (`Agent.as_tool`) | tested deterministically; experimental | 2027-01-02 | [Guide](features/agent-teams.md). `pytest tests/unit/test_agent_teams.py` |
| Approvals that can wait (`wait_for_approval`) | tested deterministically | 2027-01-02 | [Guide](features/waiting-approvals.md). `pytest tests/unit/test_waiting_approvals.py` |
| Scoring your own agent (`agent-forge score`) | tested deterministically | 2027-01-02 | [Guide](features/score-your-agent.md). `pytest tests/unit/test_scoring.py` |
| OpenTelemetry GenAI spans | measured live, single check | 2026-12-09 | [Live check](eval/opentelemetry-2026-12.md) with a stock collector |
| MCP client (`2026-07-28` and older servers) | measured live, single check | 2026-12-09 | [Live check](eval/mcp-2026-07-28-2026-12.md) |
| MCP server mode (`agent-forge mcp serve`) | measured live, single check | 2026-12-24 | [New features live check](eval/new-features-live-2026-12.md) on gpt-6-luna |
| Long runs: context resets, judge, done condition | measured live; off by default | 2026-12-10 | [Long-runs report](eval/long-runs-2026-12.md): 4/4 runs passed; resets cost tokens on short tasks |
| Super-Agent orchestration | measured live; experimental | 2026-12-11 | [Orchestration comparison](eval/orchestration-2026-12.md): 21/21 verified like a single session, 9/9 on multi-part tasks, at 1.4 times the cost. Scripted: `pytest tests/eval/test_super_agent_eval.py` |
| Super-Agent LLM planner | measured live | 2026-12-10 | [Planner eval](eval/super-planner-2026-12.md): 23/24 plans met every constraint on Claude Haiku 5.5 |
| Super-Agent swarms | measured live; experimental | 2026-12-07 | [Swarm pilot](eval/swarms-2026-12.md): no pattern beat a single session at matched cost |
| `system.yaml` validation and planning | tested deterministically | every CI run | `pytest tests/unit/test_system_spec.py` |
| `agent-forge system run` | tested deterministically | every CI run | Runs the stub simulator unless you pass a real worker and check. Reports `outcome: simulated`. See [system spec](system-spec.md). |
| Control plane dispatch (`agent-forge deploy run`) | tested deterministically | every CI run | `pytest tests/cloud/test_control_plane.py tests/cloud/test_system_executor.py`. `--live` runs real workers and independent checks (scripted model in CI); `--dry-run`, the default, simulates and reports `outcome: simulated`. See [control plane](control-plane.md#live-runs). |
| Frontier model profiles in `agent-forge.toml` | planned: configured, not yet qualified | — | No checked-in run of `agent-forge models validate <profile> --live` |
| Harbor benchmark adapter | measured live, two vendors | 2026-12-22 | Ran both public subsets below; spend ledger and Git history isolation in the [adapter README](../plugins/harbor_adapter/README.md). The oracle smoke task still scores 1.0 with no model call. |
| Live Terminal-Bench baseline | measured live, two vendors, subset | 2026-12-22 | [Report](eval/public-benchmarks-2026-12.md), 15 of 89 tasks, not a leaderboard run: Claude Haiku 5.5 8/15 (53%, 95% CI 27% to 80%), gpt-6-luna 6/15 (40%, 13% to 67%). Four tasks need hosts that were blocked. |
| Live SWE-bench Pro or DeepSWE subset | measured live, two vendors, subset | 2026-12-22 | [Report](eval/public-benchmarks-2026-12.md), later Git history hidden: Claude Haiku 5.5 27/43 (63%, 95% CI 49% to 77%, 7 wrongly graded tasks excluded), gpt-6-luna 24/50 (48%, 34% to 62%). |
| Second vendor's models | measured live on the public benchmarks and single feature checks | 2026-12-24 | gpt-6-luna ran both public subsets above and the [new features live check](eval/new-features-live-2026-12.md). The in-repo corpus and the other benchmark rows ran on Claude Haiku 5.5 only. Gemini 4 Hydrogen is not measured: its free-tier key ran out of quota after 5 calls. |
| Scheduled live qualification | tested deterministically; off until enabled | 2026-12-16 | [`live-qualification.yml`](eval/live-qualification.md) runs weekly once `LIVE_QUALIFICATION_ENABLED` is set; its script passed a local Haiku 5.5 run. [#281](https://github.com/akoita/agent-forge/issues/281) |

## Python versions

| Version | Tested on every pull request | Tested at release |
| --- | --- | --- |
| 3.11, 3.13 | yes (`ci.yml`) | yes |
| 3.12 | no | yes (`release.yml` matrix) |

## Keep this page true

- Change a row in the same pull request that adds or removes its evidence.
- Move a row to **measured live** only with a dated report in `docs/eval/` that names the model ID, harness commit, sandbox and budget.
- Move a row back from **measured live** when its model is retired or the harness has changed enough that the report no longer applies.
- Do not quote a performance number in the README or feature docs without a link to a live report.
