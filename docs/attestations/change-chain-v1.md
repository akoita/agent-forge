# Change chain predicate, v1

The predicate type for a signed chain that links one change's run, spec, approvals and decision records. This page is the specification. Its URL is the predicate type:

```text
https://github.com/akoita/agent-forge/blob/main/docs/attestations/change-chain-v1.md
```

**Reader:** someone writing a verifier or a policy that reads chains. To build and verify one, see [Evidence chain](../features/evidence-chain.md). The approval a chain can hold is specified in [Approval predicate, v1](approval-v1.md).

## Folder

A chain is a folder. Every link is a file in it, and `chain.intoto.jsonl` signs their digests.

| File | Link | Content |
| --- | --- | --- |
| `chain.intoto.jsonl` | the chain | A [DSSE envelope](run-report-v1.md#envelope) over the statement below |
| `run.intoto.jsonl` | `run` | The key-signed [run report](run-report-v1.md) |
| `spec.md` | `spec` | The approved change spec the run's check used |
| `approval-<n>.intoto.jsonl` | `approval:<n>` | A signed [approval](approval-v1.md) |
| `record-<n>-<file name>` | `record:<n>` | A decision record, as written |

## Statement

```json
{
  "_type": "https://in-toto.io/Statement/v1",
  "subject": [{"name": "change.patch", "digest": {"sha256": "…"}}],
  "predicateType": "https://github.com/akoita/agent-forge/blob/main/docs/attestations/change-chain-v1.md",
  "predicate": {
    "links": [
      {"kind": "spec", "name": "spec", "file": "spec.md", "sha256": "…", "frozen_sha256": "…"},
      {"kind": "run", "name": "run", "file": "run.intoto.jsonl", "sha256": "…", "run_id": "…", "spec_digest": "…"},
      {"kind": "approval", "name": "approval:1", "file": "approval-1.intoto.jsonl", "sha256": "…", "approver": "Dana", "decision": "approved", "keyids": ["…"]},
      {"kind": "record", "name": "record:1", "file": "record-1-release.md", "sha256": "…", "record": "release", "title": "…", "status": "decided"}
    ]
  }
}
```

| Field | Rule |
| --- | --- |
| `subject` | Exactly the subjects of the run's statement: the change |
| `links[].sha256` | SHA-256 of the link's file |
| `links[].kind` | `run` exactly once; `spec` at most once; any number of `approval` and `record` |
| `spec.frozen_sha256`, `run.spec_digest` | The digest of the spec's frozen sections; empty `spec_digest` when the run had no spec |
| Other link fields | Descriptive. A verifier reads the link's file, not these |

## Verification

A verifier checks in this order and stops at the first failure, reporting the reason and the link's name.

| Step | Check | Reason, link |
| --- | --- | --- |
| 1 | The chain envelope parses, a trusted key signed it, and it holds this predicate with one run | `chain_invalid`, `chain` |
| 2 | For each link, run first, then spec, approvals, records: the file is present | `link_missing`, the link |
| 3 | The file's SHA-256 equals the signed one | `link_changed`, the link |
| 4 | Run: it [verifies](run-report-v1.md#verification) with a trusted key | `link_invalid`, `run` |
| 5 | Run: its subjects are the chain's, and its report's `verification.spec.digest` is `spec_digest` | `link_mismatch`, `run` |
| 6 | Spec: its frozen sections give the digest in its header, in the link and in the run's report | `link_mismatch`, `spec` |
| 7 | Approval: a trusted approver key signed it | `link_invalid`, the approval |
| 8 | Approval: it names this run's envelope digest and the chain's subjects | `link_mismatch`, the approval |
| 9 | The run's report names a spec, and the chain has a spec link | `link_missing`, `spec` |
| 10 | When asked: a trusted approver's decision is `approved` | `approval_missing`, `approval` |

The spec's frozen digest is the SHA-256 that `frozen_sha256` records, computed over the sections `Goal`, `Non-goals`, `Acceptance checks` and `Check files`, as the `product-file` skill defines it.

## Result

```json
{"schema_version": "agent-forge-chain-verification-v1", "verified": false, "reason": "link_changed", "link": "spec", "detail": "…", "keyids": ["…"], "subjects": [], "links": [{"name": "run", "kind": "run", "detail": "…"}]}
```

`links` lists the links that held before the one that failed.

## Test vectors

`tests/fixtures/evidence/chain_vectors.json` lists chain folders with the keys to trust, the options, and the `expected_reason` and `expected_link`. The Python verifier and `forge-verify` both pass every case. A new verifier should too.
