# ADR-069: A failed check keeps the thread's work

- **Status:** Accepted
- **Date:** 2026-12-24
- **Deciders:** `@akoita`
- **Extends:** [ADR-066](066-checks-get-time-and-a-timeout-keeps-the-work.md), which keeps the work when a check runs out of time

## Context

When a thread's check failed, Agent Forge deleted the thread's commit. Every retry started again from the user's files, at full model cost. A check often fails for a reason outside the change, such as a stopped service or a flaky test. A user who asked to rerun only the check got a worker with nothing to check.

## Decision

1. **A failed check keeps the commit and its branch,** recorded on the ticket as kept work. The thread stays in **Needs you**.
2. **Kept work is never finished work.** Merge, apply and pull request refuse it, whatever the folder's setting. Only a check that passes on that exact commit makes it ready.
3. **The user can run only the check again,** with no worker and no model call. The Super-Agent can do it through `rerun_check`. The check runs in a new sandbox, as before. It may use the hosts the user allowed for that same change, and no others.
4. **A retry continues from the kept commit,** with the check's output. This covers an automatic retry, **Try to fix**, a message, and a new thread that continues a failed one.
5. **One branch per thread.** A retry deletes the previous kept branch once it commits its own. Stopping, cancelling or rejecting the thread deletes the branch. Agent Forge deletes a kept branch only while it still points at the kept commit.
6. **Stopping a check that runs again keeps the work.** The thread returns to its failed check.

```mermaid
flowchart LR
  W[Worker commits] --> C[Check]
  C -->|passes| R[Ready to land]
  C -->|fails| K[Needs you, commit kept]
  K -->|Check again| C
  K -->|Try to fix, or a message| W
  K -->|Cancel| D[Branch deleted]
```

## Alternatives considered

| Alternative | Why not |
| --- | --- |
| Let the user land the work despite the check | The check is the proof the product rests on. The branch is there for anyone who wants to take it by hand. |
| Mark the work unchecked, as after a timeout | A timeout proves nothing. A failure is evidence against the change. |
| Start each retry from the user's files | It pays for the same work twice and can lose a good change to a check that failed for another reason. |

## Consequences

- A worker can build on a wrong first attempt. It sees the check's output and may rewrite its change. A new thread starts clean.
- A thread that waits after a failed check holds one local branch until the user decides.
