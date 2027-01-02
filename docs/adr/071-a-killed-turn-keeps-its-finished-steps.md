# ADR-071: A killed turn keeps its finished steps

- **Status:** Accepted
- **Date:** 2026-12-24
- **Deciders:** `@akoita`

## Context

A session records a turn when the turn ends. When the program was killed before that, by a crash, an update or a full memory, the conversation kept only the prompt. The next message started from nothing, although the files were already changed. A Super-Agent thread also lost its files.

Every run already writes each finished step to its journal (`~/.agent-forge/runs/<id>/journal.jsonl`) before the next one starts.

## Decision

1. **The session names the run of its turn in flight.** The core saves this before the run starts, for Studio, the terminal chat and thread workers.
2. **Loading a session records the cut turn from the run's journal,** with the state `interrupted`. A step that had not returned is marked unfinished. Every interface loads sessions this way, so none has its own recovery.
3. **A lock on the run folder says whether the turn is still alive.** The operating system drops it when the program dies, so a process id that was given to another program cannot mislead. A turn that another program still runs is left alone.
4. **A thread continues from its files too.** When you message or retry it, the worktree its killed worker left is committed on the thread's own branch. The next run starts there and gets the list of finished steps.

```mermaid
flowchart LR
  T[Turn starts] --> P[Session names the run] --> S[Each finished step goes to the journal]
  S -->|turn ends| R[Turn recorded in the session]
  S -->|program killed| L[Session loaded again]
  L --> Q{Run still locked?}
  Q -->|yes| W[Left alone]
  Q -->|no| J[Turn recorded from the journal]
```

## Alternatives considered

| Alternative | Why not |
| --- | --- |
| Save the whole session after each step | It writes the whole conversation again each time, and the journal already has the step. |
| Continue the killed run by itself at the next start | It would spend money and run commands that nobody asked for at that moment. |
| Compare process ids to see whether the turn is alive | Ids are reused after a reboot and inside containers. |

## Consequences

- Files changed before the kill stay changed. Rewind works on the cut turn as on any other.
- The text that the model was still writing is lost.
- A hosted conversation keeps the steps too, also when a turn is cancelled, fails or is stopped by a restart of the service.
- A Python SDK session that is saved keeps the steps too: `resume=` loads it like every other interface. A session with `persist=False` cannot be resumed, so it keeps nothing.
- Native Windows has no such lock. A conversation opened in a second program there can show a running turn as cut off.
