# Run report predicate, v1

The predicate type for a signed Agent Forge run report. This page is the specification. Its URL is the predicate type:

```text
https://github.com/akoita/agent-forge/blob/main/docs/attestations/run-report-v1.md
```

**Reader:** someone writing a verifier or a policy that reads signed run reports. To sign and verify, see [Signed run evidence](../features/signed-evidence.md).

## Envelope

A signed report is an [in-toto Statement v1](https://github.com/in-toto/attestation/blob/main/spec/v1/statement.md) in a [DSSE v1](https://github.com/secure-systems-lab/dsse/blob/v1.0.2/envelope.md) envelope.

| Field | Value |
| --- | --- |
| `payloadType` | `application/vnd.in-toto+json` |
| `payload` | The statement as JSON with sorted keys, no spaces and ASCII escapes, base64 with padding |
| `signatures[].keyid` | Lowercase hex SHA-256 of the signer's DER SubjectPublicKeyInfo. When set, the signature is checked only against the key with that id; when empty, against every trusted key |
| `signatures[].sig` | ECDSA P-256 over SHA-256 (DER), or Ed25519, over the DSSE pre-authentication encoding |

Standard DSSE libraries check the envelope once their key carries this key id: `SSlibKey.from_crypto(public_key, keyid=...)` in Python's `securesystemslib`, or a `dsse.Verifier` whose `KeyID()` returns it in `go-securesystemslib`.

A key-signed envelope is saved as one JSON line, `<report>.intoto.jsonl`. A keyless one is inside a [Sigstore bundle](https://docs.sigstore.dev/about/bundle/), `<report>.sigstore.json`.

## Statement

```json
{
  "_type": "https://in-toto.io/Statement/v1",
  "subject": [
    {"name": "change.patch", "digest": {"sha256": "…"}},
    {"name": "outputs/out/summary.json", "digest": {"sha256": "…"}}
  ],
  "predicateType": "https://github.com/akoita/agent-forge/blob/main/docs/attestations/run-report-v1.md",
  "predicate": {
    "run_report": {"schema_version": "agent-forge-run-result-v1", "…": "…"},
    "omitted_fields": ["artifacts", "repo_path"]
  }
}
```

### Subjects

| Run kind (`verification.kind`) | Subjects |
| --- | --- |
| `patch` | `change.patch`: SHA-256 of the patch bytes, equal to `verification.patch_sha256` |
| `artifacts` | `outputs/<path>` for each declared output, with the SHA-256 from `verification.artifacts` |

Only a report with a `verification` section is signed. Without a check there is no checked change to attest.

### Predicate

| Field | Meaning |
| --- | --- |
| `run_report` | The [`agent-forge-run-result-v1`](../features/verified-coding-runs.md) report, minus `omitted_fields` |
| `omitted_fields` | Top-level report fields left out because they name paths on the machine that ran the agent |

`run_report` is signed as it is. A field added to the report later, such as a check-strength score, is covered without a new predicate version.

## Verifying

A verifier runs these checks in order and stops at the first failure. Each failure has a reason code.

| Order | Check | Reason on failure |
| --- | --- | --- |
| 1 | The envelope is JSON with base64 fields | `malformed_envelope` |
| 2 | `payloadType` is `application/vnd.in-toto+json` | `wrong_payload_type` |
| 3 | A trusted key made one of the signatures | `no_valid_signature` |
| 4 | The payload is a JSON object with subjects and `predicate.run_report` | `malformed_statement` |
| 4 | `_type` is Statement v1 | `wrong_statement_type` |
| 4 | `predicateType` is this page | `wrong_predicate_type` |
| 5 | The subjects are exactly those the report implies, with equal digests | `subject_mismatch` |
| 6 | Each file the caller names hashes to some subject | `subject_file_mismatch` |
| 7 | When required, `verification.reason` is `verified` | `check_not_passed` |

A valid signature on a failed check is valid evidence of a failed check. Require a passed check where that matters, for example in CI.

Verifiers ignore fields they do not know. The shared test vectors are in [`tests/fixtures/evidence/`](../../tests/fixtures/evidence/vectors.json).

## Limits

- A patch that is not valid UTF-8 is carried with JSON escapes for its lone surrogates. A verifier that replaces them will report `subject_mismatch`.
- The signature says who signed the report, not that the run happened as the report says. Sign on a machine you trust to run the agent and the check.
