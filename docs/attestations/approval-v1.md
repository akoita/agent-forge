# Approval predicate, v1

The predicate type for a person's signed approval or rejection of one checked change. This page is the specification. Its URL is the predicate type:

```text
https://github.com/akoita/agent-forge/blob/main/docs/attestations/approval-v1.md
```

**Reader:** someone writing a verifier or a policy that reads approvals. To sign one, see [Evidence chain](../features/evidence-chain.md).

## Statement

An approval is an in-toto Statement v1 in a [DSSE envelope](run-report-v1.md#envelope), saved as one JSON line.

```json
{
  "_type": "https://in-toto.io/Statement/v1",
  "subject": [{"name": "change.patch", "digest": {"sha256": "…"}}],
  "predicateType": "https://github.com/akoita/agent-forge/blob/main/docs/attestations/approval-v1.md",
  "predicate": {
    "approver": "Dana",
    "decision": "approved",
    "note": "",
    "approved_at": "2026-12-25T10:00:00Z",
    "run": {"envelope_sha256": "…", "run_id": "…"}
  }
}
```

| Field | Rule |
| --- | --- |
| `subject` | The subjects of the run's statement. The approval covers that patch and those outputs only |
| `decision` | `approved` or `rejected` |
| `approver` | A display name. The approver's identity is the key that signed the envelope |
| `approved_at` | UTC time the approver's machine reported. It is a claim, not a trusted timestamp |
| `run.envelope_sha256` | SHA-256 of the signed run report file the approver read |

## Verification

1. A key the verifier trusts as an approver signed the envelope.
2. The subjects equal the run's subjects.
3. `run.envelope_sha256` equals the SHA-256 of the run evidence at hand.

A chain verifier applies these as steps 7 and 8 of the [change chain](change-chain-v1.md#verification).
