# Software Factory: plan from an idea, and decision records

Describe an idea in plain words and get a plan: who decides what, what the product needs from direction to retirement, and work that coding agents can start. Around it, an agent drafts each important decision as a Markdown record and argues the opposite case. A named person decides.

**Start from an idea:** [see a plan made from four sentences](https://github.com/akoita/agent-toolkit/blob/main/docs/examples/rehearsal/README.md), then [use your own](#start-from-your-idea).

**See the records work:** [follow one small product from direction to release](https://github.com/akoita/agent-toolkit/blob/main/docs/examples/splitfair/README.md). In about ten minutes, with no model calls, a made-up product gets a direction, an approved change, a release that has to be adjusted and one that is kept.

**Status: partial and experimental.** Seven record types exist today. [ADR-054](../adr/054-software-factory-decision-records-as-portable-skills.md) records the design, [RFC-019](../rfcs/019-guided-software-factory.md) proposes the next steps and Epic [#704](https://github.com/akoita/agent-forge/issues/704) tracks the rest.

## What it does

| Record | Question it answers | Aligned with | Status |
| --- | --- | --- | --- |
| Plan | What has to happen for this idea to become software people can rely on, and who decides what? | ISO/IEC/IEEE 12207 life cycle processes | available |
| Direction | Why does this product exist, for whom, and what would make us stop? | TOGAF ADM Phase A | available |
| Change spec | What must be true for this change to be accepted, and who agreed? | ISO/IEC/IEEE 29148 verification criteria | available |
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

### Start from your idea

Run `/product-file` with your idea in Studio or `agent-forge chat`, in a new or existing project:

```text
/product-file I run a small bakery and want customers to order bread for Saturday
```

Expected result: a few questions at most, and `docs/product/plan.md` with its assumptions and a backlog. Answer in your own words. Then ask what can start, or run:

```bash
python3 .agents/skills/product-file/scripts/next_steps.py docs/product
```

It names the answers that hold up the most work, and the items that can start at the same time without editing the same place. Build one item, with the check that the plan gives it as the run's verification:

```bash
next_steps=.agents/skills/product-file/scripts/next_steps.py
agent-forge run --repo . \
  --task "$(python3 $next_steps docs/product --brief B1)" \
  --verify-command "<the command under 'Done when'>"
```

The brief carries every decision and assumption, so each agent builds on the same answers. Set the item to `Done` in the plan once it is merged.

### Keep the decision records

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

It exits 1 when a record has a missing field, a missing section, an invalid verdict, an undated obligation, an edited frozen plan or a review that is due. From agent-toolkit 0.8.1 it also exits 1 when a release check is due and its signal is still pending.

Keep a record outside the repository when it holds strategy you do not publish. The checker takes any folder.

## Limits

- The skill has unit tests for its scripts and one recorded live Agent Forge run, for a Retire record. The guided start has not been tried yet by anyone but its author.
- A record cites evidence by path or link. To tie a record to a run's signed report, put both in an [evidence chain](evidence-chain.md).
- The records have been tried by one person on two products. They are not shown to save time.

## Tried and stopped

Each experiment had a stop rule written first. These met it, so no more work is planned on them:

| Experiment | Why it stopped |
| --- | --- |
| Guess a change's impact from declared facts ([`plugins/software_factory/`](../../plugins/software_factory/README.md), [ADR-053](../adr/053-software-factory-offline-impact-and-evidence.md)) | Over 234 merged changes it surfaced nothing that normal review had missed ([dogfood run](../eval/software-factory-dogfood-2026-12.md)). The code stays as an example. |
| A second AI review before merging | It found nothing the person reviewing had missed. |
| An alert for outdated release approvals | A plain checklist caught every case, and the tool raised a false alarm. |
| More work on change specs | On 60 runs of ten small bug fixes, no wrong change passed its check, with a spec or without one ([trial](../eval/spec-trial-2026-12.md)). Running against a spec stays available. |
| A generated map of standards | A plain chat found the same gaps. The table above is maintained by hand. |

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| The agent does not use the skill | Run `agent-forge skills list` and confirm `product-file` appears. Skills load from `.agents/skills/` of the project or your home directory. |
| `records_check.py` prints "No records found" | Point it at the folder that holds the records. A record starts with a header that has a `record:` field. |
| The checker reports a due review | Ask the agent to review the record, decide, then set a new `review_by`. |
