# Software Factory decision records

Agent Forge executes and verifies a change. The Software Factory prepares the decisions around it: why the product exists, for whom, and when to stop. An agent drafts each decision as a Markdown record and argues the opposite case. A named person decides.

**Status: partial and experimental.** Five record types exist today. [ADR-054](../adr/054-software-factory-decision-records-as-portable-skills.md) records the design and Epic [#704](https://github.com/akoita/agent-forge/issues/704) tracks the rest.

## What it does

| Record | Question it answers | Aligned with | Status |
| --- | --- | --- | --- |
| Direction | Why does this product exist, for whom, and what would make us stop? | TOGAF ADM Phase A | available |
| Release | Did the release do its job: keep, adjust or roll back? | ISO/IEC/IEEE 12207 validation and transition | available |
| Obligations and delegation | Which legal and security duties apply, and who decides each? | ISO/IEC 27001:2022 control 5.31, NIST SSDF PO.1 | available |
| Retire | How does the product, service or deployment stop without leaving anything behind? | ISO/IEC/IEEE 12207 disposal, ITIL service retirement | available |
| Architecture horizons | Does the architecture still serve the goals now and later? | TOGAF transition architectures | available |

Every record names its owner, audience, limits and review date. Records say "aligned with" a standard. They are not a certification and not legal advice.

```mermaid
flowchart LR
    Read["Agent reads the project"] --> Draft["Drafts the record"]
    Draft --> Challenge["Argues the opposite case"]
    Challenge --> Owner{"Owner decides"}
    Owner -->|"decided"| Record["Record with a review date"]
    Record -->|"review date reached"| Review["Agent reports goals<br/>and stop conditions"]
    Review --> Owner
```

## Where it runs

The records and the `product-file` skill live in [`akoita/agent-toolkit`](https://github.com/akoita/agent-toolkit). The skill runs in `agent-forge run`, `agent-forge chat` and ACP sessions through [Agent Skills](agent-skills.md), and in Claude Code and Codex.

## How to use it

Prerequisite: Node.js for the skills CLI, or copy the skill folder by hand.

Install the skill for the current project:

```bash
npx skills add akoita/agent-toolkit --skill product-file -a universal
```

Draft a Direction record:

```bash
agent-forge run --repo . --task "Use the product-file skill to draft a Direction record for this project in docs/product/."
```

Expected result: `docs/product/direction.md` with `status: draft`, the questions the agent could not answer from the repository, and an opposite case for you to answer. Set `status: decided`, `decided_on` and `review_by` yourself once you have decided.

Plan a release before you tag it, then freeze the plan:

```bash
agent-forge run --repo . --task "Use the product-file skill to draft a Release record for the next release in docs/product/release-X.Y.Z.md. Read signals from the published package, not the checkout."
python3 .agents/skills/product-file/scripts/records_check.py --digest docs/product/release-X.Y.Z.md
```

Put the printed value in the record's `frozen_sha256` field and set `released_on`. The checker then reports any change to the plan.

After the release, `agent-forge release-review` reads the signals that have a command on the published package and proposes keep, adjust or roll back. See [release review](release-review.md).

Replay a retirement, with the checker as the run's verification:

```bash
agent-forge run --repo . --task "Use the product-file skill to draft a Retire record for the dev deployment in docs/product/retire-dev.md." \
  --output docs/product/retire-dev.md \
  --verify-command "python3 .agents/skills/product-file/scripts/records_check.py docs/product --check"
```

Expected result: a record whose checklist rows each carry a verdict and evidence, and a run that ends `verified`. A recorded run of this command found three stale documents ([#704](https://github.com/akoita/agent-forge/issues/704)).

Check the records, for example in CI:

```bash
python3 .agents/skills/product-file/scripts/records_check.py docs/product --check
```

It exits 1 when a record has a missing field, a missing section, an invalid verdict, an undated obligation, an edited frozen plan or a review that is due.

Keep a record outside the repository when it holds strategy you do not publish. The checker takes any folder.

## Limits

- There is no generated standards map. The table above is maintained by hand: in a trial, a generated map showed nothing a plain chat missed.
- The skill has unit tests for its checker and one recorded live Agent Forge run.
- A record cites evidence by path or link. To tie a record to a run's signed report, put both in an [evidence chain](evidence-chain.md).
- The earlier evaluator in [`plugins/software_factory/`](../../plugins/software_factory/README.md) is a separate, stopped experiment ([ADR-053](../adr/053-software-factory-offline-impact-and-evidence.md)).

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| The agent does not use the skill | Run `agent-forge skills list` and confirm `product-file` appears. Skills load from `.agents/skills/` of the project or your home directory. |
| `records_check.py` prints "No records found" | Point it at the folder that holds the records. A record starts with a header that has a `record:` field. |
| The checker reports a due review | Ask the agent to review the record, decide, then set a new `review_by`. |
