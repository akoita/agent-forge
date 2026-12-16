# Software Factory v0

Use `load_inputs(Path(...))` to load a local pilot input file and get validated records. Pass them to `evaluate_impact(...)` to see which decisions are open and which approvals still hold. Both implement the input contract in [ADR-053](../../docs/adr/053-software-factory-offline-impact-and-evidence.md). The loader reads one UTF-8 JSON file and raises `InputError` with the filename and problem if the input is invalid.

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

## Run the tests

Run from the repository root with the development dependencies installed.

```sh
python -m pytest -q plugins/software_factory/tests
```

The tests use the [price-only](fixtures/price-only.json), [retention-only](fixtures/retention-only.json), and [unrelated](fixtures/unrelated.json) cases, plus variants for combined changes, a revert, a stale approval, and added or removed facts. The unrelated candidate also pairs with a [synthetic saved report](fixtures/wrong-revision.run.json) that records success for a different base revision.

## Follow-up interfaces

- [#676](https://github.com/akoita/agent-forge/issues/676) can match the saved report against `candidate.base_revision`, `candidate.patch_bytes`, and the command selected by `candidate.check_id`.
- [#678](https://github.com/akoita/agent-forge/issues/678) can compose `evaluate_impact` with evidence matching, using `load_inputs` at the file boundary, and exercise the offline command.
