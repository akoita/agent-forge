# ADR-032: Evidence-Gated Orchestration and Core Package Boundary

- **Status:** Accepted
- **Date:** 2026-11-28
- **Issues:** [#274](https://github.com/akoita/agent-forge/issues/274)–[#277](https://github.com/akoita/agent-forge/issues/277) (Milestones 19–22) · Related: [#284](https://github.com/akoita/agent-forge/issues/284), [#291](https://github.com/akoita/agent-forge/issues/291), [#297](https://github.com/akoita/agent-forge/issues/297), [#301](https://github.com/akoita/agent-forge/issues/301)
- **Deciders:** `@akoita`
- **Amends:** delivery order, feature status, and packaging in [ADR-031](031-multi-agent-cloud-platform-and-super-agent.md)
- **Amended by:** [ADR-057](057-electron-desktop-window.md), which resumes Milestone 16
- **Restores:** the core package boundary set by decision 3 of [ADR-002](002-harness-first-reset.md)
- **Decision records:** `ABO-50`, `ABO-51`, `ABO-52`

## Context

[ADR-031](031-multi-agent-cloud-platform-and-super-agent.md) added the Super-Agent, the declarative system spec, and the control plane. Four facts about the repository at `v0.8.0` shape what comes next:

- **Live evidence is old.** The latest live-model benchmark is [`baseline-v0.4.0`](../eval/baseline-v0.4.0.md). The v0.6 to v0.8 baselines replay a scripted oracle, so they test harness plumbing and not model outcomes.
- **Orchestration is unmeasured with live models.** ADR-031 requires orchestration changes to match single-session baselines. That comparison has only run on deterministic suites.
- **Control-plane runs are simulated.** `agent-forge deploy run` executes the local simulator by default ([#283](https://github.com/akoita/agent-forge/issues/283), [#299](https://github.com/akoita/agent-forge/issues/299)).
- **Hosted code ships in the core wheel.** `agent_forge/service/`, `agent_forge/systems/`, and the Super-Agent modules install with `pip install agent-forge`. Only their third-party dependencies sit behind extras.

## Decision

Agent Forge is an open, model-agnostic, self-hostable agent runtime. Its results are independently verified and its policies are enforced on a laptop, in CI, or on any sandbox provider.

1. **Keep every gate.** Verification contracts, deterministic eval gates, the domain-agnostic boundary, and MCP and ACP interop from ADR-002 and ADR-031 stay mandatory.
2. **Deliver evidence first.** Milestone 19 publishes live benchmark results and aligns documented status with measured behavior before new surfaces are added.
3. **Gate orchestration on live results.** The Super-Agent, subagents, and `system.yaml` deployments stay opt-in and experimental. One becomes a default only when a live comparison shows parity or better against a single session at equal cost ([#301](https://github.com/akoita/agent-forge/issues/301)).
4. **Restore the package boundary.** The hosted service, control plane, system spec, and Super-Agent move to separately installable packages that import the core ([#297](https://github.com/akoita/agent-forge/issues/297)). `scripts/check_boundaries.py` enforces the import direction.
5. **Treat the control plane as a reference deployment.** It shows how to operate the runtime on managed infrastructure. It is one deployment target among several.
6. **Keep coding as the verified domain.** A general task contract (an artifact plus a verify command) and gated web tools arrive in Milestone 20 ([#291](https://github.com/akoita/agent-forge/issues/291)).
7. **Pause surface growth.** Milestone 16 (Electron desktop) and the Admin Console ([#254](https://github.com/akoita/agent-forge/issues/254)) are paused until Milestone 19 closes.
8. **Close the parked hosted-platform backlog.** [#28](https://github.com/akoita/agent-forge/issues/28), [#30](https://github.com/akoita/agent-forge/issues/30), [#35](https://github.com/akoita/agent-forge/issues/35)–[#39](https://github.com/akoita/agent-forge/issues/39), and [#41](https://github.com/akoita/agent-forge/issues/41) are closed as not planned, and Milestone 6 (invite-only pilot) is recorded as not run.

```mermaid
flowchart LR
    M19["19. Live evidence\nand honest status"] -->|"live suite exists"| M20["20. Open runtime\nSkills, hooks, SDK, standards"]
    M19 -->|"live suite exists"| M21["21. Hardened isolation\nand core package split"]
    M21 -->|"packages split"| M22["22. Evidence-gated orchestration\nand long-running runs"]
    M19 -.->|"closes"| Paused["Resume review:\nMilestone 16 and #254"]
```

## Consequences

- **Positive:** Documented capabilities match measured behavior. `pip install agent-forge` returns to a compact, embeddable harness. Orchestration defaults follow results.
- **Accepted costs:** Live benchmark runs cost model spend and may score below the deterministic suites at first. The package split changes import paths for service, system-spec, and Super-Agent code. Desktop packaging and the Admin Console ship later.
- **Compatibility:** `agent-forge` CLI commands keep working when the optional packages are installed and print a clear message when they are not.
- **Revisit when:** a concrete requirement for a hosted multi-tenant deployment is accepted, or live results show orchestration clearly ahead of a single session.
