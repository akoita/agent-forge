# Capability Status and Evidence

This page tells users and evaluators which Agent Forge capabilities have live-model evidence, which are only tested deterministically, and which are planned. Check it before you rely on a claim elsewhere in the docs.

**Current answer:** a single session, subagents and the Super-Agent have current live-model evidence on Claude Haiku 5.5 ([orchestration comparison](eval/orchestration-2026-12.md), 2026-12-10): a single session is the default, and the other two stay experimental. The corpus benchmark's only live run is stale: it ran on 2026-11-22 against three retired Gemini models. Most other rows rely on scripted oracles or unit and integration tests. Milestone 19 ([#274](https://github.com/akoita/agent-forge/issues/274)) restores the live benchmark.

## Status values

| State | Meaning | Evidence it needs |
| --- | --- | --- |
| **measured live** | A real model ran the capability and an independent check graded the result. | A dated report under [`docs/eval/`](eval/) with model ID, harness commit and sandbox. |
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
| Verified coding run on the in-repo corpus | measured live, **stale** | 2026-11-22 | [baseline-v0.4.0](eval/baseline-v0.4.0.md): 1/4 verified, 3 retired Gemini models, harness `92a8541` |
| Clean-checkout verification and the 12-task corpus | tested deterministically | 2026-11-25 | [baseline-v0.8.0](eval/baseline-v0.8.0.md) replays a scripted oracle: `python -m agent_forge.eval --suite full --include-paired --assert-gates` |
| Code Mode (`--code-mode`) | tested deterministically | 2026-11-25 | Same oracle replay. The token difference compares two hand-written scripts, not model behavior. |
| Bounded subagents (`spawn_subagent`) | measured live; opt-in, experimental | 2026-12-10 | [Orchestration comparison](eval/orchestration-2026-12.md): same outcome as a single session (21/21) for 24% more cost; Haiku 5.5 never delegated. `pytest tests/integration/test_subagents_and_code_mode_integration.py` |
| Docker and Bubblewrap sandboxes | tested deterministically | every CI run | `make test-integration` (needs Docker) |
| Interactive chat and sessions | tested deterministically | every CI run | `make test-unit` |
| ACP server and Studio | tested deterministically | every CI run | `make test-unit`; `cd apps/studio && npm test && npm run test:e2e` |
| Hosted service (`/v1/runs`) | tested deterministically | every CI run | `make test-unit` |
| Super-Agent orchestration | measured live; experimental | 2026-12-10 | [Orchestration comparison](eval/orchestration-2026-12.md): 17/21 verified against 21/21 for a single session, 5/9 on multi-part tasks ([#545](https://github.com/akoita/agent-forge/issues/545)). Scripted: `pytest tests/eval/test_super_agent_eval.py` |
| `system.yaml` validation and planning | tested deterministically | every CI run | `pytest tests/unit/test_system_spec.py` |
| `agent-forge system run` | tested deterministically | every CI run | Runs the stub simulator unless you pass a real worker and check. Reports `outcome: simulated`. See [system spec](system-spec.md). |
| Control plane dispatch (`agent-forge deploy run`) | tested deterministically | every CI run | `pytest tests/cloud/test_control_plane.py tests/cloud/test_system_executor.py`. `--live` runs real workers and independent checks (scripted model in CI); `--dry-run`, the default, simulates. See [control plane](control-plane.md#live-runs). |
| Frontier model profiles in `agent-forge.toml` | planned: configured, not yet qualified | — | No checked-in run of `agent-forge models validate <profile> --live` |
| Harbor benchmark adapter | tested deterministically | 2026-11-29 | `harbor run -p plugins/harbor_adapter/smoke_task --agent plugins.harbor_adapter.agent:AgentForgeHarborAgent --model agent-forge/oracle ...` scores 1.0 with no model call; see the [adapter README](../plugins/harbor_adapter/README.md). No live-model run yet. |
| Live Terminal-Bench baseline | planned | — | [#279](https://github.com/akoita/agent-forge/issues/279), runs through the Harbor adapter |
| Live SWE-bench Pro or DeepSWE subset | planned | — | [#280](https://github.com/akoita/agent-forge/issues/280) |
| Scheduled live qualification | planned | — | [#281](https://github.com/akoita/agent-forge/issues/281). The only real-model workflow, `e2e-tests.yml`, is manual and Gemini-only. |
| Real execution on the control plane | planned | — | Milestone 22 ([#277](https://github.com/akoita/agent-forge/issues/277)) |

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
