# Software Factory v0

Use `load_inputs(Path(...))` to load a local pilot input file and get validated records. Pass them to `evaluate_impact(...)` to see which decisions are open and which approvals still hold, and to `evaluate_checks(...)` to see whether saved evidence clears the required checks. Both implement the input contract in [ADR-053](../../docs/adr/053-software-factory-offline-impact-and-evidence.md). The loader reads one UTF-8 JSON file and raises `InputError` with the filename and problem if the input is invalid.

## Input contract

| Field | Meaning |
| --- | --- |
| `schema_version` | Required literal `software-factory-input-v0`. |
| `baseline`, `proposed` | Fact maps. A fact may appear on one side only, when it is added or removed. Values are strings, integers, booleans, or null. Consumers should compare values by both type and value. The synthetic example represents price in integer microdollars and retention in integer days. |
| `requirements` | Each record has an `id` and a `description`. |
| `decisions` | Each record has an `id`, `requirement_ids`, `fact_ids`, `check_ids`, and a `reviewer_role`. References are unique and resolve within the file. Fact IDs resolve against `baseline` or `proposed`. |
| `checks` | Each record has an `id` and the approved `command`. Commands are stored as data. |
| `prior_approvals` | Each record has an `id`, `decision_id`, `reviewer_role`, and `reviewed_inputs`. The role matches the decision and the reviewed inputs cover exactly its fact IDs. Values describe what the reviewer saw and can differ from current facts. |
| `candidate` | The expected `base_revision` (full lowercase 40- or 64-character Git object ID), submitted `patch` (inline diff string), and selected `check_id`. The three expectations come from the input records independently of any saved evidence. Use `candidate.patch_bytes` for byte comparison. |

IDs start with a lowercase letter and use lowercase letters, digits, hyphens, or underscores. Record IDs are unique within their collection. The loader rejects duplicate JSON keys, unsupported versions, unknown fields, invalid references, and malformed records. Reading inputs does not check whether the Git revision exists or the patch applies. Fixtures use invented revisions and terms.

## Evaluate decision impact

`evaluate_impact(inputs)` returns an `ImpactResult`. Call `to_dict()` for JSON. It reads approval records and never writes them or authorizes a release.

A decision is closed only when one of its prior approvals has `reviewed_inputs` equal, by type and value, to the proposed values of all its facts. Otherwise it is open and its reviewer role must approve again. The baseline only supplies the old value for the report.

| `reason` | Status | Meaning |
| --- | --- | --- |
| `approved` | closed | A prior approval covers the proposed values. A revert to an approved value lands here. |
| `fact_added_or_removed` | open | A fact the decision depends on exists on one side only. |
| `fact_changed` | open | A fact changed and no approval covers the new value. |
| `approval_stale` | open | No fact changed, but no approval covers the current values. |
| `no_approval` | open | The decision has no prior approval. |

Each decision lists its facts with `change` (`unchanged`, `changed`, `added` or `removed`), `old` and `new`. An absent side is omitted, so a removed fact differs from a `null` value. The `approvals` section lists the reviews `required`, the approval IDs `preserved` and those now `stale`.

Output sorts by decision, fact and approval ID. It holds no timestamps or local paths, so repeated runs give identical JSON.

## Match saved evidence

`load_report(path)` reads a saved `agent-forge run --verify-command ... --report-file ...` report as JSON and raises `EvidenceError` if the file is unreadable. `evaluate_checks(inputs, report)` returns one `CheckResult` per check that a decision requires, sorted by check ID. Pass `None` when there is no report. The report's command is never run.

The candidate's check is `satisfied` only when the report is a completed `agent-forge-run-result-v1` patch run with reason `verified`, integer exit code `0`, a nonempty patch, and a passed completion contract if one is present. Its base revision, patch bytes and command must also equal `candidate.base_revision`, `candidate.patch_bytes` and the approved command of `candidate.check_id`. Patch bytes use UTF-8 with `surrogateescape`, so line endings count.

| `reason` | Status | Meaning |
| --- | --- | --- |
| `verified` | satisfied | The report matches the candidate. |
| `missing` | blocked | No report was given. |
| `malformed` | blocked | A required field is absent or has the wrong type. |
| `unsupported` | blocked | Another report version or verification kind. |
| `failed` | blocked | The run, verification or completion contract did not succeed. |
| `mismatch` | blocked | `mismatches` lists each of `base_revision`, `patch` and `command` that differs. |
| `no_evidence_for_check` | not_evaluated | Another check a decision requires. The candidate carries evidence for one check only, so this also blocks. |

Every result carries `"evidence": "unsigned"`. A match shows what the file claims about the candidate. It does not establish that the report is authentic, where a deployment came from, or that a release is approved. Signed evidence is tracked in [#684](https://github.com/akoita/agent-forge/issues/684) and a patch digest in [#682](https://github.com/akoita/agent-forge/issues/682). Evidence results never change a human approval.

## Run the tests

Run from the repository root with the development dependencies installed.

```sh
python -m pytest -q plugins/software_factory/tests
```

The tests use the [price-only](fixtures/price-only.json), [retention-only](fixtures/retention-only.json), and [unrelated](fixtures/unrelated.json) cases, plus variants for combined changes, a revert, a stale approval, and added or removed facts. Each case has a matching saved report (`fixtures/<case>.run.json`). The unrelated candidate also pairs with successful reports for a [different base revision](fixtures/wrong-revision.run.json), a [different patch](fixtures/wrong-patch.run.json) and a [different command](fixtures/wrong-command.run.json).

## Follow-up interfaces

- [#678](https://github.com/akoita/agent-forge/issues/678) can compose `evaluate_impact` and `evaluate_checks`, using `load_inputs` and `load_report` at the file boundary, and exercise the offline command.
