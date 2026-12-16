# Software Factory v0 inputs

Use `load_inputs(Path(...))` to load a local pilot input file and get validated records. This foundation implements the input contract in [ADR-053](../../docs/adr/053-software-factory-offline-impact-and-evidence.md). The loader reads one UTF-8 JSON file and raises `InputError` with the filename and problem if the input is invalid.

## Input contract

| Field | Meaning |
| --- | --- |
| `schema_version` | Required literal `software-factory-input-v0`. |
| `baseline`, `proposed` | Maps with the same fact IDs in this version. [#677](https://github.com/akoita/agent-forge/issues/677) allows added and removed facts. Values are strings, integers, booleans, or null. Consumers should compare values by both type and value. The synthetic example represents price in integer microdollars and retention in integer days. |
| `requirements` | Each record has an `id` and a `description`. |
| `decisions` | Each record has an `id`, `requirement_ids`, `fact_ids`, `check_ids`, and a `reviewer_role`. References are unique and resolve within the file. |
| `checks` | Each record has an `id` and the approved `command`. Commands are stored as data. |
| `prior_approvals` | Each record has an `id`, `decision_id`, `reviewer_role`, and `reviewed_inputs`. The role matches the decision and the reviewed inputs cover exactly its fact IDs. Values describe what the reviewer saw and can differ from current facts. |
| `candidate` | The expected `base_revision` (full lowercase 40- or 64-character Git object ID), submitted `patch` (inline diff string), and selected `check_id`. The three expectations come from the input records independently of any saved evidence. Use `candidate.patch_bytes` for byte comparison. |

IDs start with a lowercase letter and use lowercase letters, digits, hyphens, or underscores. Record IDs are unique within their collection. The loader rejects duplicate JSON keys, unsupported versions, unknown fields, invalid references, and malformed records. Reading inputs does not check whether the Git revision exists or the patch applies. Fixtures use invented revisions and terms.

## Exercise the loader

Run from the repository root with the development dependencies installed.

```sh
python -m pytest -q plugins/software_factory/tests
```

The tests use the public loader with the [price-only](fixtures/price-only.json), [retention-only](fixtures/retention-only.json), and [unrelated](fixtures/unrelated.json) cases. The unrelated candidate also pairs with a [synthetic saved report](fixtures/wrong-revision.run.json) that records success for a different base revision.

## Follow-up interfaces

- [#676](https://github.com/akoita/agent-forge/issues/676) can match the saved report against `candidate.base_revision`, `candidate.patch_bytes`, and the command selected by `candidate.check_id`.
- [#677](https://github.com/akoita/agent-forge/issues/677) can compare `baseline` with `proposed` and apply each decision's `fact_ids` and approval scope.
- [#678](https://github.com/akoita/agent-forge/issues/678) can compose both consumers using `load_inputs` at the file boundary and exercise the offline command.
