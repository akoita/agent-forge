# Factory report

See what one month of agent work cost a project, and what it asked of people (`available`).

## How to use it

```bash
agent-forge factory-report --repo . --month 2026-12
```

```text
Factory report for 2026-12
  Changes that ended:                   7
  Verified:                             5
  Not verified:                         1
  Failed or cancelled:                  1
  Merged on main:                       4
  Model cost:                           $9.40 (threads $7.90, chats $1.50)
  Cost per verified change:             $1.88
  Interruptions:                        6 (approval 4, clarification 2)
  Interruptions per verified change:    1.2
  Requests answered:                    5
  Time requests waited for a person:    3.2 h
  Median wait:                          12 min
  Requests still waiting:               1
  Rollbacks:                            1
  Rolled back 2026-12-20: Fix the date filter (b5e26f3 reverted by 90c1d2e)
```

- Leave out `--month` for the current month.
- `--output-format markdown` prints a page you can keep, for example `> docs/eval/factory-2026-12.md`.
- `--output-format json` prints the same data for a script.

In Studio, click the branch name in the top bar. The section named after the month shows verified changes, cost, requests and rollbacks.

## What each number means

| Measure | Definition |
| --- | --- |
| Changes that ended | Super-Agent threads whose work ended in the month. A swarm is one change. Threads that only answer a question are left out. |
| Verified | The change passed its check. A split swarm needs every part to pass. A swarm of competing attempts needs one. |
| Not verified | The change is ready, but it had no check or the check timed out. |
| Failed or cancelled | The thread failed or was cancelled. |
| Merged | Changes made with Agent Forge that reached main in the month, counted as in [merged changes](merged-changes.md). |
| Model cost | Model calls of the month, in threads last active in the month and in chat turns started in it. |
| Cost per verified change | Model cost divided by verified changes. Failed and unverified work stays in the cost. |
| Interruptions | Times a thread put a request in **Needs you** during the month, by kind. |
| Time requests waited | For requests answered in the month, the time from the request to the answer. |
| Rollbacks | Merged changes that a commit on main reverted in the month. |

## Where the data comes from

```mermaid
flowchart LR
  L[Thread ledger: tickets, swarms, requests] --> R[factory_report]
  S[Saved chats: cost per turn] --> R
  M[Merged changes record] --> R
  G[Commits on main that revert a commit] --> R
  R --> T[Terminal]
  R --> P[Markdown page]
  R --> U[Studio branch card]
```

`factory_report` in `agent_forge/factory_metrics.py` reads files on this computer. Nothing is sent, and the remote is not asked. A month starts and ends in this computer's time zone.

## How to test it

```bash
python -m pytest tests/unit/test_factory_metrics.py
(cd apps/studio && npx vitest run src/__tests__/GitRepoChip.test.tsx)
```

## Limits

- **Waiting time is not attention.** Agent Forge records when it asked and when you answered, not how long you looked. Read the total as an upper bound and prefer the median.
- **A thread's cost falls in the month of its last activity**, also when it started the month before.
- **Models without a known price add no cost.** The report says how many tokens that leaves out.
- **A rollback is a commit whose message says `This reverts commit <id>`**, as `git revert` and the revert button of a Git host write it. A change undone by hand is not seen.
- **Chats count for cost and merged changes only.** Approvals inside a chat are not stored, so they are not interruptions here.
