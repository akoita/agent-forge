# ADR-036: Interactive Sessions on Their Own Git Worktrees

- **Status:** Accepted
- **Date:** 2026-12-07
- **Issues:** [#345](https://github.com/akoita/agent-forge/issues/345) · Epic [#322](https://github.com/akoita/agent-forge/issues/322)
- **Deciders:** `@akoita`
- **Builds on:** [ADR-033](033-execution-targets-for-interactive-sessions.md) (execution targets), [ADR-034](034-checkpoints-rewind-and-staged-mode.md) (checkpoints and staged mode)

## Context

Every Studio session in a folder edits that folder. Two sessions running at once would overwrite each other's files and test each other's half-finished changes. Staged mode (ADR-034) isolates one session in a plain copy, but a copy has no branch, so two copies cannot be merged back as two changes.

Super-Agent threads already run on git worktrees with `WorktreeManager` (`agent_forge/orchestration/worktree.py`), and merge their branches without touching the user's uncommitted work.

## Decision

1. **Opt-in per session.** `session/new` with `_meta.agentForge.worktree: true` checks out branch `agent-forge/session/<id>` from `HEAD` in a worktree under `~/.agent-forge/worktrees/`. A folder that is not a git repository with a commit gets an error; it keeps the shared folder.
2. **The worktree is the session's home.** The session's turns, tools, sandbox mount and checkpoints use the worktree. Editor buffers are not read, because they belong to the user's folder. Staged mode is off for such a session: the worktree already isolates it.
3. **Merge is explicit.** `_agentforge/session/merge` commits the worktree's changes on the branch (hooks off, tool caches excluded), then merges the branch into the checked-out branch with `--no-ff`. It reuses `WorktreeManager.integrate_branch`, so uncommitted changes that overlap the branch block the merge, and nothing is stashed or rewritten.
4. **After a merge** the worktree and branch are removed. The session carries on in the user's folder.
5. **Sandboxes stay warm** for every loaded session of the folder: opening a session no longer stops the sandbox of another session's worktree.
6. **Receipts are kept** in the session file (the newest 30), so `_agentforge/session/receipts` can compare two sessions after a reload.

```mermaid
sequenceDiagram
    participant S as Studio
    participant B as Bridge
    participant G as git
    S->>B: session/new {worktree: true}
    B->>G: worktree add -b agent-forge/session/<id>
    S->>B: session/prompt (runs in the worktree)
    S->>B: _agentforge/session/merge
    B->>G: commit on branch, merge --no-ff into checked-out branch
    B->>G: remove worktree and branch
    B-->>S: merged, targetBranch
```

## Consequences

- Several sessions can run turns at the same time on one repository; each merges as its own commit.
- The user's folder, file tree and editor show a worktree session's work only after the merge. The Changes view shows it before.
- Fork with files is refused for a worktree session; forking the conversation still works.
- A merge that conflicts is aborted and reported; the branch keeps the work. Resolving conflicts in Studio is not part of this decision.
- Pull-request delivery for sessions, as Super-Agent threads have, is a later step.
