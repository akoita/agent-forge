# Agent Forge strategy

Start with one verified local fix and carry that same task through every deployment target. This gives contributors a baseline for separating model failures, harness failures, and deployment failures. The [vision](vision.md) defines the intended user experience, and [ADR-032](adr/032-evidence-gated-orchestration-and-core-package-boundary.md) sets the current order of work.

## Prove the local workflow

Grade changes on an independent checkout. Check that the patch applies to its declared base and that it changes the expected outcome. Keep a deterministic smoke test in pull-request CI and use separately reported live runs to measure verified fixes, latency, and cost.

## Keep model qualification repeatable

Use a shared provider factory for the CLI and service. Keep protocol details and continuation state inside adapters. Aim for configuration plus validation when a new model uses a supported protocol. Qualify current candidates from Google, OpenAI, Anthropic, and Meta when the benchmark starts, subject to API access. Record the model identifier, reasoning settings, harness revision, and budget. Promote one default using verified results.

## Deploy in stages

Extract a shared runner and preserve existing extension compatibility. Deploy an owner-operated GCP workflow with durable status, an authenticated canary, and private artifacts, then validate isolation, ownership, quotas, cancellation, and cleanup in the invite-only pilot.

The control plane is a reference deployment of the runtime. Keep three rules for it:

- **Declarative first:** Validate single- and multi-agent topologies (`system.yaml` / SDK) locally with dry-run parity before any deployment.
- **Controlled rollout:** Version every system revision with canary promotion, rollback, and tenant isolation.
- **Honest status:** Report a simulated run as simulated. A deployed run counts as verified only when real agents and independent verification executed it.

## Sequence the next milestones by evidence

Milestones 19 to 22 run in a gated order, and milestones 20 and 21 can run in parallel. Each gate is an exit criterion in the [delivery plan](delivery-plan.md).

```mermaid
flowchart LR
    Prove["19. Prove\nlive benchmarks, honest status"] --> Open["20. Open up\nSkills, hooks, SDK, OTel, MCP"]
    Prove --> Harden["21. Harden\nstrong isolation, package split"]
    Harden --> Orchestrate["22. Orchestrate\nlive comparison, long runs"]
```

1. **Prove.** Publish live results on public benchmarks with at least two vendors' models, and make every documented capability match measured behavior.
2. **Open up.** Add the surfaces that let others embed and extend the runtime: Agent Skills, lifecycle hooks, a public Python API, OpenTelemetry spans, and a current MCP client and server.
3. **Harden.** Add a strong-isolation sandbox path and move hosted and orchestration code out of the core package.
4. **Orchestrate.** Compare orchestration against a single session with live models, then set each feature's status from the result.

Measure each change in milestones 20 to 22 on the live suite built in Milestone 19.

## Scale from single agents to verified multi-agent systems

Project-level **Super-Agent** orchestration ([RFC-005](rfcs/005-super-agent-project-orchestration.md)) breaks multi-part project inputs into dependency-ordered, worktree-isolated tickets under an explicit admission matrix and human attention budget. It stays opt-in and experimental, with subagents and `system.yaml` deployments, until live results support a default. Measure each against single-session baselines on verified completion rate, merge-conflict rate, human-interruption count, and token cost at equal budget.

## Maintain the references

| Reference | Question it answers | When to update |
| --- | --- | --- |
| [Vision](vision.md) | Who is this for and what should they be able to do? | When the intended user, outcome, or product scope changes. |
| Strategy | How will the project reach that outcome and measure progress? | When evidence changes the delivery approach, priorities, or metrics. |
| [Roadmap](roadmap.md) and GitHub milestones | What will ship and how will we know it is ready? | When ordering, dependencies, or exit criteria change. |
| [Architecture](architecture.md) and operational guides | What does the delivered system do? | In the same change as the behavior they describe. |

For a substantial change, link the relevant vision or strategy objective and the evidence used to evaluate alignment in the issue or PR. If the proposal changes direction, update the affected reference with the decision.

Write an RFC for significant changes that still need a choice, such as the runner contract, provider state, or hosted execution boundary. Include the alternatives, trade-offs, compatibility and rollout, and verification. Once the choice is accepted, record it in an [ADR](adr/) and link the RFC when one exists. Link the implementation and update the living docs when the change ships. A later decision can supersede the ADR while retaining its rationale.
