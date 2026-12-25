# Evidence chain

A chain proves that a spec, a run, its approvals and its decision records belong to the same change. Change any of them afterwards and verification fails with that link's name (`partial`).

**Status:** key-signed chains in the terminal ([#851](https://github.com/akoita/agent-forge/issues/851)). Formats: [change chain](../attestations/change-chain-v1.md), [approval](../attestations/approval-v1.md). Design: [ADR-074](../adr/074-evidence-chain-is-a-signed-folder-of-links.md). Epic [#849](https://github.com/akoita/agent-forge/issues/849).

## What it does

- `agent-forge evidence approve` signs a person's approval or rejection of one [signed run report](signed-evidence.md).
- `agent-forge evidence chain` copies the run, its [approved spec](change-specs.md), approvals and [decision records](software-factory.md) into one folder and signs their digests.
- `agent-forge evidence verify-chain` checks every link offline and names the first one that fails. So does `forge-verify`, the Go binary, given the folder.

```mermaid
flowchart LR
    S["spec.md<br/>frozen digest"] --> R["run.intoto.jsonl<br/>checked against that digest"]
    R --> A["approval-1.intoto.jsonl<br/>names the run and the patch"]
    R --> C["chain.intoto.jsonl<br/>signs every file's SHA-256"]
    S --> C
    A --> C
    D["record-1-release.md"] --> C
    C --> V{"verify-chain"}
    V -->|"all links hold"| OK["VERIFIED"]
    V -->|"a link fails"| NO["NOT VERIFIED: link spec"]
```

## Where it runs

The terminal, on any machine with the files and the public keys. Install the signing extra: `pip install 'agent-forge[evidence]'`. To verify without Python, in CI for example, use [`forge-verify`](../../tools/forge-verify/README.md) or the [GitHub Action](signed-evidence.md#how-to-use-it). Studio, the SDK and the hosted service do not build chains yet.

## How to use it

Prerequisite: a run report signed with a key, such as `out/run.json.intoto.jsonl` ([how](signed-evidence.md#how-to-use-it)). The approver needs their own key: `agent-forge evidence keygen ~/.agent-forge/dana`.

1. The approver reads the change and signs:

   ```bash
   agent-forge evidence approve out/run.json.intoto.jsonl --as "Dana" --key ~/.agent-forge/dana.key
   ```

   Expected result: `Approval signed (key 3f…): out/run.json.approval-3f2a9c1e.intoto.jsonl`. Add `--reject` to record a rejection, and `--note` for a reason.

2. Build the chain:

   ```bash
   agent-forge evidence chain out/run.json.intoto.jsonl \
     --spec docs/specs/rounding.md \
     --approval out/run.json.approval-3f2a9c1e.intoto.jsonl \
     --record docs/product/release-1.2.md \
     --key ~/.agent-forge/evidence.key
   ```

   Expected result: `Chain of 4 links: out/run.json.chain/chain.intoto.jsonl`. `--spec` is required when the run used one. `--approval` and `--record` repeat.

3. Anyone with the folder and the public keys verifies:

   ```bash
   agent-forge evidence verify-chain out/run.json.chain \
     --key evidence.pub --approver-key dana.pub --require-approval
   ```

   Expected result:

   ```text
   ok   run: run 7c1e…, check verified
   ok   spec: frozen 9ab3c0d1e2f4
   ok   approval:1: Dana approved (key 3f2a9c1e0b7d)
   ok   record:1: Release 1.2
   VERIFIED: 4 links hold.
   ```

Exit codes: 0 verified, 1 not verified, 2 the input cannot be checked. `--format json` prints the [result](../attestations/change-chain-v1.md#result).

`verify-chain` runs `forge-verify` when it is installed, and the built-in Python verifier otherwise or with `--builtin`. Both follow the same order and return the same reason and link. The binary takes the same flags:

```bash
forge-verify --key evidence.pub --approver-key dana.pub --require-approval out/run.json.chain
```

In a workflow:

```yaml
- uses: akoita/agent-forge/.github/actions/verify-evidence@<release tag or commit>
  with:
    evidence: out/run.json.chain
    public-key: evidence.pub
    approver-key: dana.pub
    require-approval: "true"
```

| If it says | Meaning | What to do |
| --- | --- | --- |
| `chain_invalid`, link `chain` | The chain file is damaged or no `--key` signed it | Check you have the signer's public key |
| `link_changed` | A file differs from what was signed | Get the original file; do not trust this copy |
| `link_missing` | A file is gone, or the run used a spec that is not in the chain | Restore the file, or rebuild with `--spec` |
| `link_invalid`, link `run` | The run report's own signature or subjects fail | Verify it alone with `agent-forge verify-evidence` |
| `link_invalid`, an approval | No `--approver-key` signed it | Pass the approver's public key, if you trust them |
| `link_mismatch` | A valid file that belongs to another run, change or spec | Rebuild the chain from this change's files |
| `approval_missing` | No trusted approver approved | Ask an approver to sign |
| The spec is not the one the run was checked against | `chain` got another or an edited spec | Pass the spec file as it was approved |

## How to test it

```bash
pytest tests/unit/test_evidence_chain.py tests/unit/test_verify_evidence.py -v
(cd tools/forge-verify && go test ./...)
```

Both verifiers read the 27 shared cases in `tests/fixtures/evidence/chain_vectors.json`. Regenerate them with `python scripts/gen_chain_vectors.py`; the output is the same on every run.

## Surfaces

| Surface | Entry point | Purpose |
| --- | --- | --- |
| CLI | `agent-forge evidence approve`, `chain`, `verify-chain` | Sign an approval, build, verify |
| Binary | `forge-verify <folder>` with `--approver-key`, `--require-approval` | Verify without Python |
| GitHub Action | `.github/actions/verify-evidence` with `approver-key`, `require-approval` | Verify in a workflow |
| Python | `agent_forge.evidence.chain` (`build_approval`, `build_chain`, `verify_chain`) | The same, on bytes |

## Limits

- An approver is a key you choose to trust with `--approver-key`. The name in the approval is a label.
- The approval's time comes from the approver's machine.
- A decision record is linked by its digest. Its content and status are not judged.
- Run evidence signed keylessly (a Sigstore bundle) cannot be chained yet, and chains are signed with a key only.
- The chain proves the files belong together and are unchanged. It does not prove the run or the check were honest; see [signed run evidence](signed-evidence.md#limits).
