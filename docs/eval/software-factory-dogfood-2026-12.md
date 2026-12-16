# Software Factory dogfood on this repository, December 2026

**Outcome: stop.** Replayed over 234 merged changes of this repository, the evaluator reopened a decision 4 times when it should have. Each of those changes was the stated purpose of its pull request, so normal PR review had already seen it. It surfaced no review that PR review missed, which meets the [stop rule](../adr/053-software-factory-offline-impact-and-evidence.md#stages-after-the-pilot). Most changes to what the decisions cover happened in code, where declared facts cannot see them.

This report answers [#681](https://github.com/akoita/agent-forge/issues/681) for the [Software Factory pilot](../../plugins/software_factory/README.md). It ran offline on 2026-12-16, with no model calls.

## Setup

- **History:** the 234 first-parent commits in `b2619f7a2403..0cfd92407c10`, from the commit that added the Super-Agent integration settings to `main` on 2026-12-16.
- **Candidates:** each commit is a candidate. Its parent is the base revision and its diff is the patch.
- **Decisions:** six accepted default-setting decisions, each with a reviewer role and facts read from `agent-forge.toml` ([records](../../plugins/software_factory/dogfood/records.json)).
- **Approvals:** every decision starts approved with its values at the first commit. A merged change counts as accepted, so the approvals move forward after each commit.
- **Oracle:** a decision needed review when the value of one of its settings changed. The `effective` oracle reads `agent-forge.toml`, else the code default. The `code` oracle reads the `ForgeConfig` default that users get. Both gave the same results.

| Decision | Reviewer role | Facts |
| --- | --- | --- |
| `sandbox-isolation` | security owner | `sandbox` `backend`, `network_enabled`, `memory_limit`, `cpu_limit` |
| `tool-approval` | security owner | `agent.approval_mode`, `super_agent.approval_mode` |
| `super-agent-integration` | security owner | `super_agent` `admission_mode`, `auto_integrate`, `merge_strategy` |
| `run-budget` | budget owner | `agent` `max_tokens_per_run`, `max_iterations` |
| `super-agent-budget` | budget owner | `super_agent` `max_total_tokens`, `default_ticket_max_tokens`, `default_ticket_max_iterations` |
| `default-model` | budget owner | `agent` `default_provider`, `default_model` |

```mermaid
flowchart LR
  History["Merged commit"] --> Inputs["records.json + parent + diff"]
  Inputs --> Sources["Facts read at parent and parent + diff"]
  Sources --> Impact["Decision open or closed"]
  History --> Oracle["Did a setting value change?"]
  Impact --> Score["correct, false, missed, quiet"]
  Oracle --> Score
  Impact --> Approve["Approvals move to the merged values"]
```

## Results

| Records | Decision-commit pairs | Correct reopens | False reopens | Missed reopens | Quiet |
| --- | --- | --- | --- | --- | --- |
| As first written | 1,404 | 4 | 355 | 0 | 1,045 |
| Maintained | 1,170 | 4 | 0 | 0 | 1,166 |

Raw results: [as written](software-factory-dogfood-2026-12/as-written.json), [maintained](software-factory-dogfood-2026-12/maintained.json).

| Correct reopen | Decision | Change |
| --- | --- | --- |
| `929bd2a` (#414) "size thread budgets for real tasks" | `super-agent-budget` | `max_total_tokens` 400,000 to 4,000,000 |
| `291558d` (#486) "default sandbox becomes auto" | `sandbox-isolation` | `backend` `docker` to `auto` |
| `f55c9db` (#522) "size default token budgets from the step limit" | `run-budget` | `max_tokens_per_run` 200,000 to 1,000,000 |
| `f55c9db` (#522), same change | `super-agent-budget` | `max_total_tokens` 4,000,000 to 6,000,000, `default_ticket_max_tokens` 80,000 to 480,000 |

**Authoring time.** An agent wrote the records and the replay harness in about 7 minutes. That is not a measure of human effort. The records needed one round of maintenance, described below. The evaluator replaced no review, so any authoring time exceeds what it saved.

## What it shows

- **No review that PR review missed.** All four correct reopens name the setting change in the pull request title. A reviewer reading the PR already knew which decision it touched.
- **False reopens came from two model gaps, not from the patches.** `sandbox.cpu_limit` is `1.0`, and facts may not be floats, so `sandbox-isolation` was unreadable and open on 233 commits. Commit `be3df44` (#483) removed `default_provider` and `default_model` from the file, and an approval cannot record an absent value, so `default-model` stayed open on the 121 commits after it.
- **The records need upkeep.** Removing the float fact and the `default-model` decision gives the maintained records and no false reopens. Every new setting, such as `on_thread_ready` in #412 or `thread_max_tokens` in #414, also needs a new record before the evaluator can see it.
- **Most decision changes were in code, not settings.** A title screen of the same history finds about 23 merged changes that altered what these decisions cover without changing any setting. Examples: network modes and egress enforcement (#421, #422, #423), new sandbox backends (#484, #496, #534, #535), access levels and inline approvals (#425, #367), and threads that merge on their own (#387, #412). The evaluator and both oracles stay quiet on all of them, so the missed-reopen count of 0 overstates coverage.

## Limitations

- One maintainer and one repository. A team where the person changing a setting is not its owner could see different results.
- The oracle reads setting values only. It cannot judge behaviour changes, so the 23 code changes above are a title-level estimate, not a measured count.
- The code default comes from importing `ForgeConfig` at each commit. Values chosen at run time, such as the provider picked from the keys that are set, are outside it.

## Decision

The stop rule is met: the evaluator surfaced no review that normal PR review missed. Do not start v2 ([#683](https://github.com/akoita/agent-forge/issues/683)) or the trust stage ([#684](https://github.com/akoita/agent-forge/issues/684)) on this evidence. The patch digest from [#682](https://github.com/akoita/agent-forge/issues/682) is a generic core field and stays useful without the extension.

Reopening the question needs a history where changes routinely touch decisions their authors do not own, and facts that cover behaviour, not only settings.

## Reproduce

Run from a full clone of the repository root, with the development dependencies installed. Each run takes about 90 seconds.

```sh
python -m plugins.software_factory.dogfood.replay --start b2619f7 --end 0cfd92407c10 > as-written.json
python -m plugins.software_factory.dogfood.replay --start b2619f7 --end 0cfd92407c10 \
  --records plugins/software_factory/dogfood/records-maintained.json > maintained.json
```

The output matches the raw results above byte for byte. The replay imports this repository's own historical `agent_forge` package in an isolated interpreter to read code defaults. A shallow clone fails with `unknown revision`: fetch the full history first with `git fetch --unshallow`.
