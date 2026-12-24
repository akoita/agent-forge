# ADR-067: Signed run evidence is an in-toto statement in a DSSE envelope

- **Status:** Accepted
- **Date:** 2026-12-24
- **Deciders:** `@akoita`
- **Issues:** [#850](https://github.com/akoita/agent-forge/issues/850), [#852](https://github.com/akoita/agent-forge/issues/852), Epic [#849](https://github.com/akoita/agent-forge/issues/849), from [#684](https://github.com/akoita/agent-forge/issues/684)

## Context

The run report (`agent-forge-run-result-v1`) is unsigned JSON. Its `patch_sha256` identifies the checked change but not who produced the report. #684 asked for an existing attestation format rather than a custom scheme. CI and reviewers should check evidence offline, without a Python install.

## Decision

1. **Format:** an [in-toto Statement v1](https://github.com/in-toto/attestation/blob/main/spec/v1/statement.md) in a [DSSE v1](https://github.com/secure-systems-lab/dsse) envelope, with an Agent Forge predicate type specified in [`docs/attestations/run-report-v1.md`](../attestations/run-report-v1.md).
2. **Subjects are what the run produced and checked:** the patch, or each declared output, by SHA-256. A report without a check is not signed.
3. **The predicate carries the run report as it is,** minus fields that name local paths. Verifiers ignore unknown fields, so report fields added later, such as check strength (Milestone 37), are signed without a new predicate version.
4. **Two signers, configured by the user,** off by default: a local ECDSA P-256 or Ed25519 key, or keyless Sigstore with an OIDC identity. Signing stays in the Python core, as an optional extra (`evidence`).
5. **One verification order and set of reason codes,** shared by the Python verifier and the Go `forge-verify` binary (#852) through test vectors in `tests/fixtures/evidence/`. The vector keys are derived from fixed seeds, so no private key is committed.

```mermaid
flowchart LR
  R[run report] --> S[in-toto statement]
  S --> K{evidence.signing}
  K -->|key| E[DSSE envelope .intoto.jsonl]
  K -->|keyless| B[Sigstore bundle .sigstore.json]
  E --> V[Python verifier / forge-verify]
  B --> V
```

## Alternatives considered

| Alternative | Why not |
| --- | --- |
| SLSA Provenance v1 as the predicate | It describes a build's inputs and builder. A run report's check result, budget use and contract do not fit its fields. A run can still be referenced from SLSA provenance later. |
| Sign the report file with a detached signature | No subject binding, and no standard tooling reads it as an attestation. |
| Keyless only | Needs network access and an OIDC identity; local pilots and air-gapped runs could not sign. |
| Verify in Python only | CI would need a Python install to check evidence. |

## Consequences

- The repository gains a Go module for the verifier, with its own CI job.
- A signature shows who signed a report, not that the run happened as reported. The signing machine must be trusted.
- The Python verifier and `forge-verify` can drift; the shared vectors fail CI when they do.
