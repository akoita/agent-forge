# Signed run evidence

Signs a verified run's report so a reviewer or CI can check, offline, who produced it and that nothing in it changed (`partial`).

**Status:** signing ([#850](https://github.com/akoita/agent-forge/issues/850)) and offline verification ([#852](https://github.com/akoita/agent-forge/issues/852)) are available. Linking spec, run and approvals in one chain is [#851](https://github.com/akoita/agent-forge/issues/851). Epic [#849](https://github.com/akoita/agent-forge/issues/849).

## What it does

- Writes the run report as an [in-toto](https://in-toto.io/) statement in a DSSE envelope. Its subjects are the patch and each declared output, by SHA-256.
- Signs with a local key (ECDSA P-256 or Ed25519), or keylessly through [Sigstore](https://www.sigstore.dev/) with an OpenID Connect identity, such as a GitHub Actions job.
- Checks a signed report offline with `agent-forge verify-evidence`, or with `forge-verify`, a single Go binary for CI that needs no Python.
- Leaves unsigned runs as they are. Signing is off until you turn it on.

The format is specified in [Run report predicate, v1](../attestations/run-report-v1.md). The design is [ADR-072](../adr/072-signed-run-evidence-in-toto-dsse.md).

```mermaid
flowchart LR
    Run["agent-forge run<br/>--verify-command"] --> Report["run.json"]
    Report --> Statement["in-toto statement<br/>subjects: patch, outputs"]
    Statement -->|"local key"| Envelope["run.json.intoto.jsonl"]
    Statement -->|"keyless, Sigstore"| Bundle["run.json.sigstore.json"]
    Envelope --> Verify["verify-evidence / forge-verify:<br/>signature, subjects, check passed"]
    Bundle --> Verify
```

## Where it runs

`agent-forge run` and `agent-forge resume` with `--report-file`, and `agent-forge evidence sign` for a saved report. Needs the `evidence` extra:

```bash
pip install 'agent-forge[evidence]'
```

## How to use it

Make a key pair once. Set `AGENT_FORGE_EVIDENCE_KEY_PASSWORD` first to encrypt the private key.

```bash
agent-forge evidence keygen ~/.agent-forge/evidence
```

Expected result: `~/.agent-forge/evidence.key` (mode 0600), `~/.agent-forge/evidence.pub` and the key id.

Turn signing on in `~/.agent-forge/config.toml`:

```toml
[evidence]
signing = "key"
signing_key = "~/.agent-forge/evidence.key"
```

Every run with `--verify-command` and `--report-file` is now signed next to its report:

```bash
agent-forge run --repo . --task "Fix the failing test" \
  --verify-command "python -m pytest -q" --report-file out/run.json
```

Expected result: `out/run.json` and `out/run.json.intoto.jsonl`. A run without `--verify-command` stays unsigned and says so. If signing fails, the run's output is still written and the command exits 1.

Sign a report you saved earlier:

```bash
agent-forge evidence sign out/run.json --key ~/.agent-forge/evidence.key
```

### Keyless signing in CI

In GitHub Actions, give the job `id-token: write` and sign keylessly:

```bash
agent-forge evidence sign out/run.json --keyless
```

Or set `signing = "keyless"` under `[evidence]`. The identity token comes from `SIGSTORE_ID_TOKEN` or the CI environment. No browser sign-in is started. Expected result: `out/run.json.sigstore.json`, a Sigstore bundle with a transparency-log entry. Set `keyless_staging = true` to test against Sigstore's staging instance.

## Verify a signed report

```bash
agent-forge verify-evidence out/run.json.intoto.jsonl \
  --key ~/.agent-forge/evidence.pub --subject-file change.patch --require-passed
```

Expected result: `VERIFIED (verified)` and exit 0. The command uses `forge-verify` when it is on `PATH` (or at `AGENT_FORGE_FORGE_VERIFY`), and the built-in Python verifier otherwise. `--builtin` forces the Python one.

| Option | Effect |
| --- | --- |
| `--key PEM` | Trust this public key. Repeat for several |
| `--subject-file FILE` | Fail unless FILE hashes to a signed subject, for example the patch you are about to apply |
| `--require-passed` | Fail unless the run's check ended `verified` |
| `--format json` | Print the JSON result below |

| Exit code | Meaning |
| --- | --- |
| 0 | Verified |
| 1 | Not verified: the `reason` says which check failed |
| 2 | The input could not be checked: a missing key, file or identity |

The JSON result (`agent-forge-evidence-verification-v1`) has `verified`, `reason`, `detail`, `keyids`, `subjects`, `run_id`, `run_state` and `check_reason`. The reasons, in the order they are checked, are in the [predicate specification](../attestations/run-report-v1.md#verifying).

### In CI, without Python

In GitHub Actions, use the `verify-evidence` action. It builds `forge-verify` from the action's revision and fails the step unless the evidence verifies:

```yaml
- uses: akoita/agent-forge/.github/actions/verify-evidence@<release tag or commit>
  with:
    evidence: out/run.json.intoto.jsonl
    public-key: evidence.pub
    subject-file: change.patch      # optional: the patch you will apply
    require-passed: "true"          # the default
```

For a keyless bundle, set `certificate-oidc-issuer` and `certificate-identity-regexp` instead of `public-key`. This repository's own [end-to-end workflow](../../.github/workflows/evidence-e2e.yml) signs a report keylessly and checks it this way.

Elsewhere, download `forge-verify` for your platform from a release (listed in `SHA256SUMS.txt`), or build it:

```bash
go install github.com/akoita/agent-forge/tools/forge-verify@latest
forge-verify --key evidence.pub --require-passed out/run.json.intoto.jsonl
```

For keyless bundles, flags and offline use, see [`tools/forge-verify`](../../tools/forge-verify/README.md).

Any DSSE library can check the envelope too: see the [predicate specification](../attestations/run-report-v1.md#envelope) for the key id.

## How to test it

```bash
pytest tests/unit/test_evidence.py tests/unit/test_evidence_cli.py tests/unit/test_verify_evidence.py -v
(cd tools/forge-verify && go test ./...)
python scripts/gen_evidence_vectors.py   # regenerate the shared test vectors
```

## Surfaces

| Surface | Entry point | Purpose |
| --- | --- | --- |
| CLI | `agent-forge evidence keygen`, `agent-forge evidence sign` | Make keys, sign a saved report |
| CLI | `agent-forge run` / `resume` with `--report-file` and `[evidence]` | Sign each run's report |
| CLI | `agent-forge verify-evidence` | Check a signed report |
| Binary | `forge-verify` (`tools/forge-verify`) | Check a signed report in CI without Python |
| Python | `agent_forge.evidence` (`build_statement`, `signing.sign_report`, `verify_envelope`) | Build, sign and check envelopes |

## Limits

- A signature proves who signed the report, not that the agent and the check ran as it says. Sign on a machine you trust to run them.
- A valid signature on a failed check is valid evidence of a failure. Require a passed check where that matters.
- Approvals and the frozen spec are not linked yet ([#851](https://github.com/akoita/agent-forge/issues/851)).
- Studio and the hosted service do not sign yet.
