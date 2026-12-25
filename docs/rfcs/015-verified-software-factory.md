# RFC 015 — Software Factory v2: The Verified Pipeline

**Status:** Accepted · 2026-12-23 · Milestones [37](https://github.com/akoita/agent-forge/milestone/37) to [46](https://github.com/akoita/agent-forge/milestone/46); decisions in [ADR-068](../adr/068-protected-checks-fail-the-run-and-specs-stay-records.md)
**Related:** [ADR-053](../adr/053-software-factory-offline-impact-and-evidence.md) (the evaluator and its stop rule), [ADR-054](../adr/054-software-factory-decision-records-as-portable-skills.md) (decision records), [Verified coding runs](../features/verified-coding-runs.md), [RFC-005](005-super-agent-project-orchestration.md) (tickets and admission), [#684](https://github.com/akoita/agent-forge/issues/684) (signed evidence), Epic [#704](https://github.com/akoita/agent-forge/issues/704)

**Reader:** the maintainer deciding what the Software Factory does next, and a contributor who will build it.

**Recommendation:** make the next Software Factory step about the strength of the check, not about decisions. First show, on every verified run, whether the check was left intact and how much it would catch. Then let a person freeze a short spec whose checks the agent cannot edit. Build intake, signed evidence and autonomy levels only after those two record results on this repository.

## Problem

A verified run proves that a command passed on a clean checkout. It does not prove that the command tests the change.

| Today | Effect |
| --- | --- |
| In patch mode, `verify()` applies the agent's whole diff to the verifier checkout, test files included ([`verification.py`](../../agent_forge/agent/verification.py)) | An agent that weakens or deletes a test still gets `verified` |
| Hidden tests exist, through `extra_verifier_files`, but only the benchmark corpus uses them | An ordinary `agent-forge run --verify-command` has no check the agent cannot touch |
| The run report records the exit code, not how much the check would catch | A passing check that exercises none of the changed lines looks the same as a strong one |
| The decision-reopen evaluator stopped by its own rule ([dogfood report](../eval/software-factory-dogfood-2026-12.md)) | #683 and #684 are parked, and the factory has no next stage |

The evaluator found nothing that normal review missed, because reviewers already read decisions. Reviewers do not see whether a passing check would have failed on a wrong change. That is the gap this RFC targets.

## Proposal

```mermaid
flowchart LR
  I[Ticket or issue] --> S[Spec<br/>acceptance checks frozen by digest]
  S --> R[Agent run<br/>in its sandbox]
  R --> V[Verifier<br/>integrity, frozen checks, strength]
  V --> E[Evidence<br/>run report, later signed]
  E --> H{Person or lane policy}
  H -->|merge| M[Release record]
  H -->|send back| R
```

### 1. Check integrity (first)

- A run can declare `verify.protected_paths` (globs). When the patch touches one, the result is `check_tampered`, unless the run allows it and the report lists the files.
- The verifier also runs the **base revision's** copy of the changed test files against the patched code. A test the agent edited that now passes, but whose original fails, is reported.
- Both results go in `verification` in the run report. No new runner.

### 2. Check strength

- **Affected tests:** map changed lines to the tests that execute them, from per-test coverage. Python first (coverage.py contexts), TypeScript second.
- **Mutation on the diff:** mutate only changed lines and run only the affected tests. It ships as a plugin with an existing engine per language, not in the core. The report carries killed, survived and timed-out counts.
- **Feedback:** surviving mutants go back to the agent as a next step, inside the same budget.

### 3. Specs that freeze the checks

- A **change spec** is a new record in the `product-file` skill: goal, non-goals, acceptance checks, owner.
- When the owner approves it, its checks are frozen by digest, with the same mechanism as the Release record. The verifier writes them over the agent's copy through `extra_verifier_files`, so the agent cannot edit what decides success.
- The Super-Agent planner reads the spec when it splits a ticket.

### 4. Later stages, each gated by the one before

| Stage | Starts when | Outcome |
| --- | --- | --- |
| Intake, risk lanes, one queue per person | 1 to 3 recorded | GitHub issues enter the ticket ledger by label; lanes such as always-human for migrations, auth, payments and dependencies; report-back on the issue |
| Signed evidence (#684, revived) | The dogfood month shows lower reviewer time | The run report as an in-toto statement in a DSSE envelope; spec, run and approvals linked; `agent-forge verify-evidence` offline |
| Autonomy levels | Signed evidence has a reader | Each change category moves up a level only from its recorded results |

## Alternatives

| Option | For | Against |
| --- | --- | --- |
| **Check strength first** (recommended) | Targets what reviewers cannot see; small; each step is measurable alone | Mutation can be slow on large suites |
| Resume #683 and #684 as planned | Already designed | The stop rule said the evaluator added nothing; signing weak evidence makes it look stronger than it is |
| Build intake and lanes first | Visible quickly | Moves more unproven changes faster |
| Leave it to CI tools (Stryker, PIT, cargo-mutants) | No work here | They do not know which tests the agent edited, and they are not in the run report |

## Delivery

One pull request each, in this order, as Milestones 37 and 38:

1. `verify.protected_paths` and `check_tampered`, with tampered-check fixtures in the deterministic eval.
2. Base-revision test comparison.
3. Affected tests for Python.
4. Mutation-on-diff plugin and its report fields.
5. Mutant feedback to the agent.
6. Change-spec record in agent-toolkit, then frozen checks in the verifier.

Steps 1 and 2 change the run report schema additively; old reports still load. Each step can be reverted alone.

## Verification

- **Benchmark:** tasks with planted weak and tampered checks, run on two model vendors. Publish the share of passing runs whose check was tampered with or weak.
- **Dogfood:** 20 real agent changes on this repository.
- **Stop rule:** stop the strength work if it finds fewer than 3 weak or tampered checks that a passing run hid in those 20 changes. Stop specs if writing them costs more reviewer time than they save on the same tasks.

## Risks

| Risk | Answer |
| --- | --- |
| Mutation runs are slow | Changed lines only, affected tests only, a time budget, and the result says when it was cut short |
| Legitimate test edits are flagged | The run can allow protected paths; the report still lists them for the reviewer |
| Coverage is missing for a language | The report says "strength unknown" instead of a score |
| Core grows | Mutation engines stay in plugins; `check_boundaries.py` and `check_module_size.py` still apply |

## Open questions

[ADR-068](../adr/068-protected-checks-fail-the-run-and-specs-stay-records.md) answers both: a tampered check fails the run, and the spec lives in agent-toolkit only.

- Should `check_tampered` fail the run by default, or only warn, for the first release?
- Should the change spec live in agent-toolkit only, like other records, or also have a core schema the verifier reads?
