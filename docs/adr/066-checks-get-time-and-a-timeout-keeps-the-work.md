# ADR-066: Checks get the time they need, and a timeout keeps the work

- **Status:** Accepted
- **Date:** 2026-12-24
- **Deciders:** `@akoita`

## Context

A Super-Agent thread's check runs in a new sandbox with nothing built or downloaded yet. It had the limits of any other command: 5 minutes and one CPU. A real project's first full build and tests did not fit. The check then counted as failed, so the thread's commit was deleted and the worker did the same work again.

## Decision

1. **A check has its own limit,** `sandbox.check_timeout_seconds`, 30 minutes by default. `timeout_seconds` applies when it is longer. One command of a thread's worker may run as long, so the worker can run the full check too. Other agents keep `timeout_seconds`.
2. **`cpu_limit = "auto"` is the default:** half of the computer's CPUs, at least one. The other half keeps the computer usable. The hosted service, remote machines and benchmarks stay at one CPU, because they are shared, paid for or compared.
3. **A check stopped at its limit is neither passed nor failed.** The thread keeps its commit and ends unchecked, and the worker does not run again. The harness decides this by its own clock: a command that exits with status 124 by itself fails the check.
4. **Work whose check timed out never merges or applies by itself.** Opening a pull request, which merges nothing, still follows the folder's setting.
5. **Checks never reuse a worker's caches or build output.**

```mermaid
flowchart LR
  C[Check in a new sandbox] -->|exit 0| P[Checked]
  C -->|another status| F[Failed: retry or ask]
  C -->|stopped at the limit| U[Unchecked: commit kept, waits for the user]
```

## Alternatives considered

| Alternative | Why not |
| --- | --- |
| Share downloads and build output between the worker and the check | Tools trust their caches. A worker could store a passing test result or a changed dependency there, and the check would accept it. |
| Count a timeout as a pass with a warning | Nothing proved the change. |
| No limit | A hung check would hold a thread until someone notices. |

## Consequences

- A hung check holds its thread for up to 30 minutes. Studio shows the running step, and **Stop** ends it.
- Several threads at once can ask for more than half of the CPUs. The operating system shares them.
- Every check still builds from nothing, so it stays slower than a build on the host.
