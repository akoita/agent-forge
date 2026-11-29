# ADR 003 — Deliver a local coding agent and a hosted pilot

**Status:** Superseded by [ADR-031](031-multi-agent-cloud-platform-and-super-agent.md) and [ADR-032](032-evidence-gated-orchestration-and-core-package-boundary.md) · proposed 2026-11-21, settled 2026-11-28

> **Outcome:** the local-first order was delivered. Milestones 1–5 shipped the verified local fix, the shared runner contract and the hosted service. The invite-only pilot (Milestone 6) was not run. ADR-031 replaced the single-agent scope cap, and ADR-032 makes the hosted service a reference deployment rather than a pilot product. The text below is the original proposal.

## Context

[ADR 002](002-harness-first-reset.md) established a small, measurable harness and parked the hosted control plane. The project now also aims to exercise that harness as a real cloud service. The [vision](../vision.md) defines the intended developer experience and the [strategy](../strategy.md) defines the evidence for each release.

## Proposed decision

Deliver a verified local fix first and use that fixture as the hosted canary. Include an owner-operated GCP service and an invite-only pilot in the delivery plan. Give the CLI and service a shared runner contract. Keep tenancy, deployment, dispatch, and artifact access in the hosted application.

If accepted, this decision supersedes the parked status of the hosted product in ADR 002. The evaluation gates, domain-agnostic core, and separation of deployment responsibilities still apply.

## Alternatives and consequences

Keeping the cloud work parked would concentrate effort on local quality, with fewer opportunities to learn about durability and service operation. Starting in the cloud would expose operational constraints sooner, while a missing local baseline would make failures harder to attribute.

Local-first delivery makes the initial proof small. It requires a runner contract that can survive migration to a remote worker. The [delivery proposal](../delivery-plan.md) stages that work and the [hosted runner RFC](../rfcs/002-hosted-runner.md) captures the remaining design choices.
