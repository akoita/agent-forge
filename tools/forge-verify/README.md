# forge-verify

Checks a signed Agent Forge run report offline, as one static binary for CI. It reads the DSSE envelopes that `agent-forge evidence sign` writes and the keyless Sigstore bundles signed in CI.

**Reader:** someone wiring evidence checks into CI. For signing and the Python command, see [Signed run evidence](../../docs/features/signed-evidence.md).

## Install

Prerequisite: Go 1.27 or later.

```bash
go install github.com/akoita/agent-forge/tools/forge-verify@latest
```

Or build from a checkout: `cd tools/forge-verify && go build .`

## Use

```bash
forge-verify --key evidence.pub --require-passed --subject-file change.patch run.json.intoto.jsonl
```

Keyless bundles need the signer's identity:

```bash
forge-verify --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity-regexp '^https://github.com/acme/app/' run.json.sigstore.json
```

| Flag | Effect |
| --- | --- |
| `--key PEM` | Trusted public key, ECDSA P-256 or Ed25519 (repeatable) |
| `--subject-file FILE` | FILE must hash to a signed subject (repeatable) |
| `--require-passed` | Fail unless the run's check ended `verified` |
| `--certificate-oidc-issuer[-regexp]`, `--certificate-identity[-regexp]` | Keyless: who must have signed |
| `--trusted-root FILE` | Keyless: Sigstore `trusted_root.json`, to work offline |
| `--format json\|text` | Output, JSON by default |

Keyless verification fetches Sigstore's trusted root through TUF. Pass `--trusted-root` to work without network access.

Exit codes: 0 verified, 1 not verified, 2 input or usage error. The checks and reason codes are in the [predicate specification](../../docs/attestations/run-report-v1.md#verifying).

## Check an evidence chain

Give a folder instead of a file to check an [evidence chain](../../docs/features/evidence-chain.md): the run, its spec, approvals and records.

```bash
forge-verify --key evidence.pub --approver-key dana.pub --require-approval run.json.chain
```

The result names the link that failed, for example `"reason": "link_changed", "link": "spec"`. The format and the order of checks are in [change-chain-v1.md](../../docs/attestations/change-chain-v1.md).

## Test

```bash
go test ./...
```

The tests read the vectors shared with the Python signer in `tests/fixtures/evidence/`. `tests/unit/test_verify_evidence.py` builds this binary and checks that it agrees with the Python verifier on every vector.

## Libraries

DSSE verification uses [go-securesystemslib](https://github.com/secure-systems-lab/go-securesystemslib). Keyless bundles are checked by [sigstore-go](https://github.com/sigstore/sigstore-go): certificate chain, identity, transparency-log entry and timestamps.
