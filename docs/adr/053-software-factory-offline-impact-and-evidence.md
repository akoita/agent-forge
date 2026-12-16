# ADR-053 — Offline impact and release evidence for Software Factory v0

- **Status:** Accepted (2026-12-16) as an offline pilot
- **Date:** 2026-12-14
- **Deciders:** `@akoita`
- **Tracking issue:** [#673](https://github.com/akoita/agent-forge/issues/673)

## Context

A successful patch check tells a release owner that a command passed for a particular change. The owner also needs to see which decisions need review, who owns them, and which checks still block release. This pilot builds on [verified local completion](004-verified-local-completion.md) and the [core package boundary](032-evidence-gated-orchestration-and-core-package-boundary.md).

- [Decision](#decision)
- [Verified Run evidence](#verified-run-evidence)
- [Command contract](#command-contract)
- [Acceptance cases](#acceptance-cases)
- [Alternatives and consequences](#alternatives-and-consequences)
- [Adoption and exit criteria](#adoption-and-exit-criteria)
- [Stages after the pilot](#stages-after-the-pilot)

## Decision

Build one optional extension under `plugins/software_factory/`. A single offline command reads a synthetic fixture and saved evidence files and emits a deterministic report. Agent Forge supplies the existing verification report. The core stays unchanged.

Use versioned, Git-tracked JSON. Give requirements, decisions, checks, and approval records stable IDs. Record which provider facts each decision depends on, the acceptance checks it requires, and the reviewer role responsible for it. Start with a budget decision that depends on price and a data-handling ADR that depends on retention.

1. Evaluate each decision against the proposed values of its declared facts. A decision is closed only when a prior approval's reviewed inputs equal those values, by type and value. Otherwise it is open: report the old and new values, the reason, and the responsible role. Use the baseline to report the old value. A fact present on one side only counts as changed.
2. Evaluate the technical check against the candidate. Report whether the check is satisfied or blocked, with the reason. A blocked check leaves each decision and approval in the state determined by impact. The candidate carries one check and one report, so report any other check a decision requires as not evaluated, which also blocks.
3. Report any human approvals still required. Scope approvals to a decision and its reviewed inputs, and require a fresh decision from the designated reviewer when that scope changes. The evaluator reads approval records. The release owner makes the release decision.

The approval rule means a revert to an approved value restores that approval, and an approval that was already stale stays open. Declared facts are written by hand in the pilot and are not derived from the patch. Milestone 31 reads them from the repository ([#680](https://github.com/akoita/agent-forge/issues/680)).

Sort output by stable IDs and derive it from inputs alone. Keep timestamps and machine-local paths out of the evaluator's result so repeated runs produce identical JSON.

```mermaid
flowchart TD
  Facts["Baseline, proposed facts, and decision rules"] --> Impact["Decision impact"]
  Impact --> Approval["Human approvals required or preserved"]
  Expected["Expected revision, patch, and command"] --> Technical["Technical check status"]
  Report["Saved Verified Run report"] --> Technical
  Approval --> Owner["Human release decision"]
  Technical --> Owner
```

## Verified Run evidence

Ingest the saved direct-mode JSON produced by `agent-forge run` with `--verify-command` and `--report-file`. The existing [payload builder](../../agent_forge/cli/run_support.py) emits `agent-forge-run-result-v1` and serializes the [verification result](../../agent_forge/agent/verification.py). The pilot accepts patch evidence for one configured check.

Take the expected full base revision and submitted patch bytes from the candidate. Take the approved command from the check definition. Both sources are independent of the report. Require exact equality with `verification.base_revision`, the bytes represented by `verification.patch`, and `verification.command`.

Decode the JSON and encode the inline patch with UTF-8 and `surrogateescape`, as in [patch persistence](../../agent_forge/agent/persistence.py). Preserve byte differences such as line endings. The evaluator reads the command as data.

Require these values in the report:

- `schema_version` is `agent-forge-run-result-v1` and `state` is `completed`.
- `verification.kind` is `patch` and `verification.patch` is nonempty.
- `verification.reason` is `verified` and `verification.exit_code` is the integer `0`.
- If `completion_contract` is present, its `passed` value is `true`.

Missing, malformed, failed, unsupported, or mismatched evidence leaves the technical check blocked. A mismatch names the input that differed.

The base revision identifies the source commit and the inline patch carries the checked diff. The top-level `artifacts.patch` value is a local path. Hashes under `verification.artifacts` cover declared output files. The report has no dedicated patch digest, signature, or authenticated repository identity.

A match establishes what the file claims about the candidate. Use controlled synthetic fixtures in the pilot and establish trusted report custody before operational use. Deployment provenance, compliance, and release approval each require their own evidence.

## Command contract

Run the pilot from a repository checkout with `python -m plugins.software_factory`. The `plugins/` folder is not part of the installed package.

| Item | Value |
| --- | --- |
| Report version | `schema_version` is `software-factory-report-v0`. |
| Exit code `0` | No decision is open and every required check is satisfied. |
| Exit code `1` | A decision is open, or a check is blocked or not evaluated. |
| Exit code `2` | The input or evidence file is invalid. |

The report labels its evidence as unsigned.

## Acceptance cases

| Change | Expected outcome |
| --- | --- |
| Price only | Reopen budget review for the budget owner and explain the price change. Preserve the data decision and approval. |
| Retention only | Reopen the data-handling ADR and require the designated data reviewer's approval. Preserve budget review. |
| Unrelated documentation edit | Reopen neither decision and require no new approval. |
| Price changes, then returns to the approved value | Reopen neither decision. The earlier budget approval still covers the proposed value. |
| A fact is added or removed | Reopen the decisions that depend on it. |
| Passing report for a different source revision or patch | Block the required technical check and explain the mismatch. Exercise wrong-revision and wrong-patch variants independently. Preserve unrelated approvals. |

Use matching evidence in the impact cases to isolate impact behavior. Include an approved-command mismatch as a check of the evidence contract.

## Alternatives and consequences

Git-tracked JSON makes rules, facts, and reviewer scopes visible in code review and works offline with the Python standard library. Cross-record references need explicit validation and concurrent edits use Git's merge workflow.

SQLite can also run offline and adds relational constraints, indexed history, and transactional updates. It requires schema migrations and a separate export for readable diffs. Revisit the choice if the pilot needs frequent concurrent writes or historical queries that are awkward with files.

## Adoption and exit criteria

Keep the current RFC in the tracking issue. Put future standalone RFCs in [`docs/rfcs/`](../rfcs/). The input contract shipped in [#675](https://github.com/akoita/agent-forge/issues/675). Impact, evidence matching and the command follow in [#677](https://github.com/akoita/agent-forge/issues/677), [#676](https://github.com/akoita/agent-forge/issues/676) and [#678](https://github.com/akoita/agent-forge/issues/678). Use one synthetic provider fixture and saved evidence throughout the pilot.

Exit the pilot when all acceptance cases produce the expected review reasons, roles, approvals, and check statuses. Repeated runs must produce byte-identical output, and every revision, patch, or command mismatch must leave the technical check blocked. Record the results in the tracking issue before considering wider adoption.

The pilot scope excludes a new runner, runtime changes, a UI, paid model calls, real data, deployment, and automatic approvals.

## Stages after the pilot

The pilot shows that the evaluator matches its specification. It does not show that the evaluator helps a release owner. Each later stage starts only after the previous one records its results.

```mermaid
flowchart LR
  V0["v0: offline evaluator\n(Milestone 30)"] --> V1["v1: facts from the repository,\ndogfood report (Milestone 31)"]
  V1 -->|"continue"| V2["v2: gate pull requests and\nSuper-Agent integration (#683)"]
  V1 -->|"stop rule met"| Stop["End the extension"]
  V2 --> Trust["Signed evidence and\napprover identity (#684)"]
```

| Stage | Outcome | Tracking |
| --- | --- | --- |
| v1 | Read each fact from a file location at the base revision and at base plus patch. Measure correct, false and missed reopens and authoring time on this repository's own change history. | [#680](https://github.com/akoita/agent-forge/issues/680), [#681](https://github.com/akoita/agent-forge/issues/681), [#682](https://github.com/akoita/agent-forge/issues/682) |
| v2 | Fail a pull request check or hold a Super-Agent integration while a decision is open. List open decisions in the existing inbox. | [#683](https://github.com/akoita/agent-forge/issues/683) |
| Trust | Verify signed evidence in an existing attestation format and bind approvals to identities. Reviewer roles are unauthenticated labels until then. | [#684](https://github.com/akoita/agent-forge/issues/684) |

**Probe trial (2026-12-16, [#699](https://github.com/akoita/agent-forge/issues/699)).** The v1 replay could only compare file values, so it could not measure a change in behaviour that leaves settings untouched. A probe fact runs a declared command at the base revision and with the patch, and compares the two values. This changes one guarantee: the pilot stays offline, but with `--run-probes` it executes repository code. The command therefore runs only in the sandbox with the network off, never on the host, and only when the flag is given. Without the flag a probed fact is unavailable and its decisions stay open. The trial adds no gate, signing or UI. Result: in a blind review of eight changes, the pilot flagged nothing the reviewer had missed, so the stop rule is met and the trial ended. The [plugin README](../../plugins/software_factory/README.md) has the numbers.

**Stop rule.** End the extension if the dogfood report shows no review that normal PR review missed, or if writing the records takes longer than the reviews they replace.
