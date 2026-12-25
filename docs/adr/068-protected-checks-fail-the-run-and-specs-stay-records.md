# ADR-068: Protected checks fail the run, and specs stay records

- **Status:** Accepted
- **Date:** 2026-12-24
- **Deciders:** `@akoita`
- **Records:** [RFC-015](../rfcs/015-verified-software-factory.md), whose open questions it answers
- **Builds on:** [ADR-053](053-software-factory-offline-impact-and-evidence.md), [ADR-054](054-software-factory-decision-records-as-portable-skills.md)

## Context

A verified run applies the agent's whole patch before the check runs, test files included. An agent that weakens a test can therefore pass its own check, and the report looks the same as for an honest change.

[RFC-015](../rfcs/015-verified-software-factory.md) makes the strength of the check the next Software Factory step. It left two questions open: whether a tampered check fails the run, and where the change spec's schema lives.

## Decision

1. **Changing a protected file fails the run.** The result is `check_tampered`, even when the check passes. Only the user can allow it, for one run or in their own config, and the report still lists the files. A repository's own config can add protected paths, never remove them or allow changes.
2. **Nothing is protected until someone names it.** Real fixes often change tests, so a default list would fail honest runs.
3. **An edited test is compared only when the user asks, and never fails the run.** The check then runs again with the original versions. An original that fails may mean a weakened test, a changed requirement or renamed code. Only a person can tell, so the run stays `verified` and names the file. In a [replay of 24 merged changes](../eval/check-integrity-replay-2026-12.md), all 10 reports were false alarms, so it is off by default.
4. **The change spec's format lives only in [agent-toolkit](https://github.com/akoita/agent-toolkit),** like the other records. Agent Forge reads an approved spec and recomputes its digest with the published algorithm. It does not define a second schema.
5. **A spec's digest covers its check files,** so approving the spec approves their exact content. A digest that does not match stops the run. An agent's edit to a frozen check has no effect and is reported.
6. **The strength layer waits.** The same replay found no change with a weak check, which meets the stop rule of [Milestone 37](https://github.com/akoita/agent-forge/issues/826). If it is reopened, coverage and mutation tools are plugins behind a generic interface, and a language without one reports `strength unknown`.

```mermaid
flowchart TD
  P[Agent's patch] --> C[Check on a clean checkout]
  C --> T{Protected file changed,<br/>and not allowed?}
  T -->|yes| X[check_tampered]
  T -->|no| R{Check passed?}
  R -->|no| F[check_failed]
  R -->|yes| V[verified]
  V -->|existing tests edited, comparison on| O[Check again with the original tests]
  O --> N[verified, and the report says<br/>whether the originals pass]
```

Rules 1 to 3 are implemented ([#827](https://github.com/akoita/agent-forge/issues/827), [#828](https://github.com/akoita/agent-forge/issues/828)). Rules 4 and 5 are for [#836](https://github.com/akoita/agent-forge/issues/836). Rule 6 covers [#829](https://github.com/akoita/agent-forge/issues/829) to [#831](https://github.com/akoita/agent-forge/issues/831).

## Order of work

RFC-015 starts each later stage after the one before it. In practice, Milestones 39, 40, 41 and 46 started alongside 37 and 38. Every milestone keeps its own stop rule. Milestones 42 to 45 come later. The [delivery plan](../delivery-plan.md) holds the current state.

## Alternatives considered

| Alternative | Why not |
| --- | --- |
| Warn about a protected file instead of failing | A script or CI job reads the exit code, so nobody would see the warning. |
| Protect usual test folders by default | Every fix that adds or updates a test would fail. |
| Compare the original tests in every run | Every report in the replay was a false alarm, and each cost extra runs of the check. |
| Fail when an original test fails | A task that changes behaviour must change its tests, and would never pass. |
| Copy the spec schema into the core | Two definitions would drift, and a drifted digest blocks valid specs. |

## Consequences

- By default, a run that loosens a test can still be `verified`. Protect the tests when the task should not change them.
- With the comparison on, a run that edits existing tests costs 2 to 12 runs of its check instead of one, inside the same time limit.
- The original tests do not reveal a new file, or changed runner settings, that turns tests off. Protected paths do.
- Super-Agent threads follow the same rules ([#920](https://github.com/akoita/agent-forge/issues/920)). A thread that changes a protected file keeps its work and cannot land. Once the user allows the change, its check runs again without a model.
- A change to the spec's digest algorithm in agent-toolkit needs a matching change here.
