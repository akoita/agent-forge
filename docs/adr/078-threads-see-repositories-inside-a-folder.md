# ADR-078: Threads see the repositories inside a folder as one commit each

- **Status:** Accepted
- **Date:** 2026-12-25
- **Deciders:** `@akoita`

## Context

Studio can open a folder that is not a repository but holds several. Its threads work on a private copy of the files, without any nested `.git`. A build that asks git about its own repository then fails in the thread and in its check, although it passes in the user's folder ([#984](https://github.com/akoita/agent-forge/issues/984)).

Two options were compared:

| Option | Why it was not taken |
| --- | --- |
| One worktree for each nested repository | A thread would land as several branches. Check, apply and undo work on one patch |
| The user's own `.git`, read-only | It shows threads history, remotes and settings that the user never chose to share with them, and git commands that write would fail |

## Decision

1. **Each nested repository gets a new git folder with one commit:** its files as the thread started. It has no earlier history, other branches, tags, remotes, hooks or user settings.
2. **The names come from the user's folder.** Refreshing the private copy records which subfolders have git data, beside the copy and never in it. At most 50 get a git folder.
3. **The objects come from the copy's repository,** from the commit the thread starts at. Files in a worktree are never read for it.
4. **Each sandbox gets its own.** The check of finished work never sees a git folder a thread could write.
5. **They are mounted, not written into the worktree,** at `<folder>/.git`. They lie in a private folder outside your folder and every folder a sandbox may write. The host runs git in them only before the sandbox starts, and deletes them after it stops. Those of a crashed process are deleted by the next one.
6. **The checks of finished mounts cover them** ([ADR-039](039-os-native-sandbox-default.md)). A folder that is missing, or is a link by then, gets no mount.
7. **A backend without mounts shows no git data.** On macOS and on remote machines the worker is told which folders are repositories.

```mermaid
flowchart LR
  F[Your folder] -->|files and names| C[Private copy]
  C -->|start commit| G1[Git folders for the thread]
  C -->|start commit| G2[Git folders for the check]
  G1 --> T[Thread's sandbox]
  G2 --> K[Check's sandbox]
  T -->|changed files| K
```

## Consequences

- `git status`, `git diff` and tools that look for a repository work in each nested project, on Docker and bubblewrap.
- A version taken from tags or history differs from the one in the user's folder. Studio says that the history is not copied.
- What a worker commits in a nested repository is dropped. Its changes to the files are the thread's work.
- A worker can empty a nested repository but cannot delete its folder: the mount point stays until the sandbox stops.
- Each sandbox start packs the nested projects' files once more.
