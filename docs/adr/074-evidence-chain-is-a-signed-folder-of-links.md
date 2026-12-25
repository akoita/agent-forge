# ADR-074: The evidence chain is a signed folder of links

- **Status:** Accepted
- **Date:** 2026-12-25
- **Deciders:** `@akoita`
- **Issues:** [#851](https://github.com/akoita/agent-forge/issues/851), Epic [#849](https://github.com/akoita/agent-forge/issues/849)

## Context

A run report is signed alone ([ADR-072](072-signed-run-evidence-in-toto-dsse.md)), a spec is frozen alone ([ADR-068](068-protected-checks-fail-the-run-and-specs-stay-records.md)), and approvals and decision records are not signed at all. Nothing proves they belong to the same change. #851 asks that tampering with any link breaks verification and names the link.

## Decision

1. **A chain is a folder** with a copy of every link's file and `chain.intoto.jsonl`, a DSSE envelope over an in-toto statement. The statement's subjects are the run's subjects, and its predicate lists each link's file and SHA-256 ([format](../attestations/change-chain-v1.md)).
2. **Links are checked by content, not by the chain's description of them.** The run must verify on its own. The spec's frozen digest is recomputed and must equal the digest in the run's signed report. An approval must name the run's envelope digest and the same subjects.
3. **An approval is its own signed statement** ([format](../attestations/approval-v1.md)). The approver's identity is their key; the verifier is told which approver keys to trust, apart from the keys trusted to sign runs and chains.
4. **Verification has a fixed order and reason codes,** and every failure carries the link's name.
5. **Decision records are linked by digest only.** Their format belongs to the `product-file` skill and is not judged here.

```mermaid
flowchart LR
  SP[spec.md] -->|frozen digest in the run report| RUN[run.intoto.jsonl]
  RUN -->|envelope digest and subjects| AP[approval-n.intoto.jsonl]
  SP & RUN & AP & REC[record-n] -->|SHA-256 of each file| CH[chain.intoto.jsonl]
```

## Alternatives considered

| Alternative | Why not |
| --- | --- |
| Put approvals and the spec inside the run report | The report is signed when the run ends; approvals come later and from other people |
| A hash chain where each link names the previous one | The links are not a sequence: several approvals and records hang off one run |
| A transparency log entry per link | Needs a service; a folder verifies offline and can be logged later |
| Trust the chain's own `approver` and `frozen_sha256` fields | Whoever signs the chain could describe links falsely; reading the files cannot be faked that way |

## Consequences

- A reviewer or a CI job can require "this change, checked against this spec, approved by one of these keys" offline.
- `forge-verify` and the Python verifier both read chains, and share test vectors in `tests/fixtures/evidence/chain_vectors.json`, as they do for run reports.
- Keyless run evidence and keyless approvals are not chained yet.
- The verifier reads the spec's header and sections with the reader in `agent_forge.agent.frozen_spec`, so both agree on the frozen digest.
