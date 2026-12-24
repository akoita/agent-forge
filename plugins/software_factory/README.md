# Software Factory v0

An offline pilot that tells a release owner which decisions a change reopens, which human approvals still hold, and whether saved Verified Run evidence clears the required checks. It implements [ADR-053](../../docs/adr/053-software-factory-offline-impact-and-evidence.md).

Run it as a command, or call the library: `load_inputs(Path(...))` validates an input file (raising `InputError`), `evaluate_impact(...)` scopes decisions and approvals, and `evaluate_checks(...)` matches saved evidence.

The Software Factory continues as decision records prepared by a portable skill ([ADR-054](../../docs/adr/054-software-factory-decision-records-as-portable-skills.md), [feature page](../../docs/features/software-factory.md)). This evaluator is the earlier experiment.

**Status: stopped after v1.** Replayed over 234 changes of this repository, the evaluator surfaced no review that normal PR review missed, which meets the stop rule of ADR-053. See the [dogfood report](../../docs/eval/software-factory-dogfood-2026-12.md). The code stays as a documented experiment, and `dogfood/` reproduces the result.

A small follow-up trial ([#699](https://github.com/akoita/agent-forge/issues/699)) adds [probe facts](#read-facts-from-a-probe-command), which see a change in behaviour that leaves every file value untouched. It adds no gate, signing or UI.

**Probe trial result: stopped (2026-12-16).** One reviewer reviewed eight changes to a real TypeScript project blind, in two rounds, before seeing the pilot's report. Five changes hid a change in behaviour and three were controls.

| Detector | Hidden changes found (of 5) | False alerts (of 3 controls) |
| --- | --- | --- |
| Blind review | 5 | 0 |
| Pilot with three probes | 3 | 0 |

- The pilot flagged nothing the reviewer had missed. Both of its misses fell outside every probe.
- The project's own unit tests already failed on the three hidden changes of the first round. A probe on a decision that already has a test repeats that test.
- Review took 38 minutes. Writing the decisions, probes and changes took about 75.

The stop rule of ADR-053 is met again. Limits: one reviewer who knew a change might be hidden, and a well-tested project. Tracking: ABO-109.

## Run the pilot command

Run from the root of a repository checkout. The `plugins/` folder is not part of the installed package, so there is no console script.

```sh
python -m plugins.software_factory --inputs plugins/software_factory/fixtures/price-only.json --report plugins/software_factory/fixtures/price-only.run.json
```

The price change reopens the budget decision for the budget owner, keeps the data approval, and the saved report matches the candidate. The command prints this JSON and exits with exit code `1`:

```json
{
  "schema_version": "software-factory-report-v0",
  "evidence": "unsigned",
  "summary": {
    "clear": false,
    "open_decisions": [
      "budget"
    ],
    "blocking_checks": []
  },
  "decisions": [
    {
      "decision_id": "budget",
      "status": "open",
      "reason": "fact_changed",
      "reviewer_role": "budget-owner",
      "approval_id": null,
      "facts": [
        {
          "fact_id": "price_microusd",
          "change": "changed",
          "old": 1000,
          "new": 1250
        }
      ]
    },
    {
      "decision_id": "data-handling",
      "status": "closed",
      "reason": "approved",
      "reviewer_role": "data-reviewer",
      "approval_id": "previous-data",
      "facts": [
        {
          "fact_id": "retention_days",
          "change": "unchanged",
          "old": 7,
          "new": 7
        }
      ]
    }
  ],
  "approvals": {
    "required": [
      {
        "decision_id": "budget",
        "reviewer_role": "budget-owner"
      }
    ],
    "preserved": [
      "previous-data"
    ],
    "stale": [
      "previous-budget"
    ]
  },
  "checks": [
    {
      "check_id": "provider-check",
      "status": "satisfied",
      "reason": "verified",
      "detail": "report matches the candidate revision, patch and approved command",
      "mismatches": [],
      "evidence": "unsigned"
    }
  ]
}
```

| Exit code | Meaning |
| --- | --- |
| `0` | No decision is open and every required check is satisfied (`summary.clear` is `true`). |
| `1` | A decision is open, or a check is blocked or not evaluated. |
| `2` | The input or report file is missing or invalid. The error goes to stderr and nothing to stdout. |

Omit `--report` when there is no saved run: the check is then blocked as `missing`. `--repo PATH` names the Git repository for sourced facts (default: the current directory). The command never calls a model, never runs a command taken from a report, and never writes approvals. It runs a command only for a [probe fact](#read-facts-from-a-probe-command), only with `--run-probes`, and only in the sandbox. A CI step can use the exit code ([#683](https://github.com/akoita/agent-forge/issues/683)).

## Input contract

| Field | Meaning |
| --- | --- |
| `schema_version` | Required literal `software-factory-input-v0`. |
| `baseline`, `proposed` | Fact maps. A fact may appear on one side only, when it is added or removed. Values are strings, integers, booleans, or null. Consumers should compare values by both type and value. The synthetic example represents price in integer microdollars and retention in integer days. |
| `requirements` | Each record has an `id` and a `description`. |
| `decisions` | Each record has an `id`, `requirement_ids`, `fact_ids`, `check_ids`, and a `reviewer_role`. References are unique and resolve within the file. Fact IDs resolve against `baseline`, `proposed`, `fact_sources` or `fact_probes`. |
| `checks` | Each record has an `id` and the approved `command`. Commands are stored as data. |
| `prior_approvals` | Each record has an `id`, `decision_id`, `reviewer_role`, and `reviewed_inputs`. The role matches the decision and the reviewed inputs cover exactly its fact IDs. Values describe what the reviewer saw and can differ from current facts. |
| `candidate` | The expected `base_revision` (full lowercase 40- or 64-character Git object ID), submitted `patch` (inline diff string), and selected `check_id`. The three expectations come from the input records independently of any saved evidence. Use `candidate.patch_bytes` for byte comparison. |
| `fact_probes` | Optional. Each record has an `id` (the fact ID) and a `command`. See [Read facts from a probe command](#read-facts-from-a-probe-command). |
| `fact_sources` | Optional. Each record has an `id` (the fact ID), a repository-relative `path`, and an RFC 6901 JSON `pointer`. See [Read facts from the repository](#read-facts-from-the-repository). |

IDs start with a lowercase letter and use lowercase letters, digits, hyphens, or underscores. Record IDs are unique within their collection. The loader rejects duplicate JSON keys, unsupported versions, unknown fields, invalid references, and malformed records. Loading inputs does not check whether the Git revision exists or the patch applies; reading sourced facts does. Fixtures use invented revisions and terms.

## Read facts from the repository

Hand-written facts can disagree with the patch. Give a fact a source instead, and the command reads it from the repository:

```json
"fact_sources": [
  {"id": "price_microusd", "path": "provider.json", "pointer": "/price_microusd"}
]
```

- The baseline value comes from `candidate.base_revision`. The proposed value comes from that revision with `candidate.patch` applied to a temporary Git index. The working tree is never read or changed.
- `path` is relative to the repository root. Files ending in `.toml` are read as TOML, all others as JSON. `pointer` follows [RFC 6901](https://www.rfc-editor.org/rfc/rfc6901): `""` is the whole file, `~1` stands for `/` and `~0` for `~`.
- The value must be a string, integer, boolean or null.
- A sourced fact may also appear in `baseline` or `proposed`. The command then checks it and exits `2` if it differs from the repository, naming the fact and both values.

| Situation | Result |
| --- | --- |
| The file or pointer exists on one side only | The fact is `added` or `removed`, with a `note`, and dependent decisions open. |
| The file or pointer exists on neither side | `unavailable`, decision reason `source_unavailable`. |
| The patch does not apply, the file is not valid JSON or TOML, or the value has another type | `unavailable`, decision reason `source_unavailable`. |
| The repository is not a Git repository or lacks the base revision | Exit code `2`. |

## Read facts from a probe command

A file value cannot show a change in behaviour. Code can send data somewhere else while every setting stays the same. A probe fact asks the code directly:

```json
"fact_probes": [
  {"id": "document_destination", "command": "python helper/probe.py"}
]
```

The command prints one JSON value: a string, integer, boolean or null. Run the pilot with `--run-probes`:

```sh
python -m plugins.software_factory --inputs CASE.json --repo PATH --run-probes
```

```mermaid
flowchart LR
  Repo["Repository"] --> Base["Copy: base revision"]
  Repo --> Proposed["Copy: base revision + patch"]
  Base --> RunA["Sandbox, network off:\nrun the probe"]
  Proposed --> RunB["Sandbox, network off:\nrun the probe"]
  RunA --> Old["old value"]
  RunB --> New["new value"]
  Old --> Impact["Impact evaluator"]
  New --> Impact
```

- Each probe runs twice, in two temporary copies of the repository: the base revision, and the base revision with `candidate.patch` applied. The repository's working tree is never changed.
- Each copy also receives the repository's untracked files, such as installed dependencies or the probe script itself. Tracked files always come from Git, never from the working tree. Untracked files are copied, so keep secrets out of the repository folder.
- The command runs in the Agent Forge sandbox with the network off and no environment variables passed in. The backend follows the usual `auto` choice, and nothing ever runs unsandboxed. `--probe-timeout SECONDS` bounds each run (default 120).
- A probed fact must not also appear in `baseline`, `proposed` or `fact_sources`.
- The report gains a `probes` list. Each entry binds the value to its `command`, the `base_revision` and the `patch_sha256` of the candidate patch, and says whether it `ran`.

| Situation | Result |
| --- | --- |
| `--run-probes` is not given | `unavailable`, decision reason `source_unavailable`. No command runs. |
| The probe exits non-zero, times out or the sandbox cannot start | `unavailable`, decision reason `source_unavailable`. |
| The output is not one JSON value, has another type or is over 4096 bytes | `unavailable`, decision reason `source_unavailable`. |
| The patch does not apply | `unavailable`, decision reason `source_unavailable`. |

A probe is as deterministic as its command. Write it to call the code with fixed, synthetic input and no clock, network or random value.

## Evaluate decision impact

`evaluate_impact(inputs)` returns an `ImpactResult`. Call `to_dict()` for JSON. It reads approval records and never writes them or authorizes a release.

A decision is closed only when one of its prior approvals has `reviewed_inputs` equal, by type and value, to the proposed values of all its facts. Otherwise it is open and its reviewer role must approve again. The baseline only supplies the old value for the report.

| `reason` | Status | Meaning |
| --- | --- | --- |
| `approved` | closed | A prior approval covers the proposed values. A revert to an approved value lands here. |
| `source_unavailable` | open | A sourced fact could not be read. The fact's `note` says why. |
| `fact_added_or_removed` | open | A fact the decision depends on exists on one side only. |
| `fact_changed` | open | A fact changed and no approval covers the new value. |
| `approval_stale` | open | No fact changed, but no approval covers the current values. |
| `no_approval` | open | The decision has no prior approval. |

Each decision lists its facts with `change` (`unchanged`, `changed`, `added`, `removed` or `unavailable`), `old` and `new`. An absent side is omitted, so a removed fact differs from a `null` value. A sourced fact absent on one side, or unreadable, carries a `note`. The `approvals` section lists the reviews `required`, the approval IDs `preserved` and those now `stale`.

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

Run from the repository root with the development dependencies installed. `make test-unit` also discovers every `plugins/*/tests` folder.

```sh
python -m pytest -q plugins/software_factory/tests
```

The tests use the [price-only](fixtures/price-only.json), [retention-only](fixtures/retention-only.json), and [unrelated](fixtures/unrelated.json) cases, plus variants for combined changes, sourced facts read from a temporary Git repository, probe facts for a code-only change and a control change (`tests/test_probes.py`), a revert, a stale approval, and added or removed facts. `tests/test_cli.py` runs the command above on each acceptance case twice and checks the output is byte-identical. Each case has a matching saved report (`fixtures/<case>.run.json`). The unrelated candidate also pairs with successful reports for a [different base revision](fixtures/wrong-revision.run.json), a [different patch](fixtures/wrong-patch.run.json) and a [different command](fixtures/wrong-command.run.json).
