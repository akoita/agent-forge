# Capability Status and Evidence

This page tells users and evaluators which Agent Forge capabilities have live-model evidence, which are only tested deterministically, and which are planned. Check it before you rely on a claim elsewhere in the docs.

**Current answer:** live-model evidence exists on one vendor only, Claude Haiku 5.5. The in-repo benchmark corpus ran live on 2026-12-09 and 2026-12-10 (88% to 91% verified), and most features added since 2026-12-08 have a dated live check. No public benchmark (Terminal-Bench, SWE-bench Pro or DeepSWE) has run, and no second vendor has been measured. Milestone 19 ([#274](https://github.com/akoita/agent-forge/issues/274)) adds both; its runs are not yet scheduled.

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
| Verified coding run on the in-repo corpus | measured live, one vendor | 2026-12-10 | [Prompt A/B](eval/prompt-tool-text-2026-12.md): 64/70 verified on Claude Haiku 5.5, 14 tasks. [Effort sweep](eval/effort-sweep-2026-12.md): 62/70 at default and low effort, low 21% cheaper. [Harness ablation](eval/harness-ablation-2026-12.md): 53/60 (88%, 95% CI 78% to 94%), 12 tasks. The Gemini run in [baseline-v0.4.0](eval/baseline-v0.4.0.md) is stale. |
| Clean-checkout verification and the corpus gates | tested deterministically | 2026-11-25 | [baseline-v0.8.0](eval/baseline-v0.8.0.md) replays a scripted oracle: `python -m agent_forge.eval --suite full --include-paired --assert-gates` |
| Default tool set and run token budget | measured live, one vendor | 2026-12-09 | [Harness ablation](eval/harness-ablation-2026-12.md) and [token budget sizing](eval/token-budget-2026-12.md), Claude Haiku 5.5 |
| Code Mode (`--code-mode`) | tested deterministically | 2026-11-25 | Same oracle replay. The token difference compares two hand-written scripts, not model behavior. |
| Bounded subagents (`spawn_subagent`) | measured live; opt-in, experimental | 2026-12-11 | [Orchestration comparison](eval/orchestration-2026-12.md): same outcome as a single session (21/21) at about the same cost; Haiku 5.5 never delegated. `pytest tests/integration/test_subagents_and_code_mode_integration.py` |
| Sandbox containment: OS sandbox (bubblewrap), Docker, gVisor, E2B microVM | tested deterministically | 2026-12-09 | [Containment report](eval/containment-2026-12.md): no isolation escape on any backend. `python -m agent_forge.eval.containment --backend docker --backend bwrap` |
| Interactive chat and sessions | tested deterministically | every CI run | `make test-unit` |
| ACP server and Studio | tested deterministically | every CI run | `make test-unit`; `cd apps/studio && npm test && npm run test:e2e` |
| Hosted service (`/v1/runs`) | tested deterministically | every CI run | `make test-unit` |
| Agent Skills | measured live, single check | 2026-12-09 | [Live check](eval/agent-skills-2026-12.md): an unmodified agent-toolkit skill used by a Claude Haiku 5.5 run |
| Lifecycle hooks | measured live, single check | 2026-12-09 | [Live check](eval/lifecycle-hooks-2026-12.md) |
| Python SDK (`from agent_forge import Agent`) | measured live, single check | 2026-12-09 | [Live check](eval/python-sdk-2026-12.md); the API snapshot test runs in CI |
| OpenTelemetry GenAI spans | measured live, single check | 2026-12-09 | [Live check](eval/opentelemetry-2026-12.md) with a stock collector |
| MCP client (`2026-07-28` and older servers) | measured live, single check | 2026-12-09 | [Live check](eval/mcp-2026-07-28-2026-12.md) |
| MCP server mode (`agent-forge mcp serve`) | tested deterministically | every CI run | `make test-unit`. No live-model check yet. |
| Long runs: context resets, judge, done condition | measured live; off by default | 2026-12-10 | [Long-runs report](eval/long-runs-2026-12.md): 4/4 runs passed; resets cost tokens on short tasks |
| Super-Agent orchestration | measured live; experimental | 2026-12-11 | [Orchestration comparison](eval/orchestration-2026-12.md): 21/21 verified like a single session, 9/9 on multi-part tasks, at 1.4 times the cost. Scripted: `pytest tests/eval/test_super_agent_eval.py` |
| Super-Agent LLM planner | measured live | 2026-12-10 | [Planner eval](eval/super-planner-2026-12.md): 23/24 plans met every constraint on Claude Haiku 5.5 |
| Super-Agent swarms | measured live; experimental | 2026-12-07 | [Swarm pilot](eval/swarms-2026-12.md): no pattern beat a single session at matched cost |
| `system.yaml` validation and planning | tested deterministically | every CI run | `pytest tests/unit/test_system_spec.py` |
| `agent-forge system run` | tested deterministically | every CI run | Runs the stub simulator unless you pass a real worker and check. Reports `outcome: simulated`. See [system spec](system-spec.md). |
| Control plane dispatch (`agent-forge deploy run`) | tested deterministically | every CI run | `pytest tests/cloud/test_control_plane.py tests/cloud/test_system_executor.py`. `--live` runs real workers and independent checks (scripted model in CI); `--dry-run`, the default, simulates and reports `outcome: simulated`. See [control plane](control-plane.md#live-runs). |
| Frontier model profiles in `agent-forge.toml` | planned: configured, not yet qualified | — | No checked-in run of `agent-forge models validate <profile> --live` |
| Harbor benchmark adapter | tested deterministically | 2026-11-29 | `harbor run -p plugins/harbor_adapter/smoke_task --agent plugins.harbor_adapter.agent:AgentForgeHarborAgent --model agent-forge/oracle ...` scores 1.0 with no model call; see the [adapter README](../plugins/harbor_adapter/README.md). No live-model run yet. |
| Live Terminal-Bench baseline | planned, not scheduled | — | [#279](https://github.com/akoita/agent-forge/issues/279), runs through the Harbor adapter |
| Live SWE-bench Pro or DeepSWE subset | planned, not scheduled | — | [#280](https://github.com/akoita/agent-forge/issues/280) |
| Second vendor's models | planned, not scheduled | — | Every live row above ran on Claude Haiku 5.5 only. [#279](https://github.com/akoita/agent-forge/issues/279) and [#280](https://github.com/akoita/agent-forge/issues/280) add a second vendor. |
| Scheduled live qualification | planned, not scheduled | — | [#281](https://github.com/akoita/agent-forge/issues/281). The only real-model workflow, `e2e-tests.yml`, is manual and Gemini-only. |

## Python versions

| Version | Tested on every pull request | Tested at release |
| --- | --- | --- |
| 3.13 | yes (`ci.yml`) | yes |
| 3.11, 3.12 | no | yes (`release.yml` matrix) |

## Keep this page true

- Change a row in the same pull request that adds or removes its evidence.
- Move a row to **measured live** only with a dated report in `docs/eval/` that names the model ID, harness commit, sandbox and budget.
- Move a row back from **measured live** when its model is retired or the harness has changed enough that the report no longer applies.
- Do not quote a performance number in the README or feature docs without a link to a live report.
