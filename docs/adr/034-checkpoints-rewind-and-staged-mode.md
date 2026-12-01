# ADR-034: Checkpoints, Rewind and Staged Mode for Interactive Sessions

- **Status:** Accepted
- **Date:** 2026-12-01
- **Issues:** [#338](https://github.com/akoita/agent-forge/issues/338) · Epic [#322](https://github.com/akoita/agent-forge/issues/322) · Implements in [#339](https://github.com/akoita/agent-forge/issues/339), [#340](https://github.com/akoita/agent-forge/issues/340), [#341](https://github.com/akoita/agent-forge/issues/341)
- **Deciders:** `@akoita`
- **Builds on:** [ADR-033](033-execution-targets-for-interactive-sessions.md) (execution targets)

## Context

In an interactive session the agent writes straight into the user's folder. Studio can undo a whole file the agent edited, and nothing else. The user cannot:

- go back to the folder as it was before a turn, or before one tool call;
- drop the conversation after a bad turn and ask again;
- keep some of an edit and reject the rest;
- see which lines the agent wrote.

`agent/checkpoint.py` exists, but it serves a different job: resuming an unattended run from a patch against a git base revision. It needs the folder to be a git repository and records one partial patch, not a history of states.

## Decision

### 1. Snapshots live in a shadow git store on the bridge host

The bridge takes snapshots of the workspace folder in a private git object store **outside** the folder.

- Location: `~/.agent-forge/checkpoints/<workspace-hash>/`, used as `GIT_DIR` with the folder as the work tree and a private index. `AGENT_FORGE_CHECKPOINT_DIR` moves it.
- A snapshot is `git add -A` into the private index, then `write-tree` and `commit-tree`. Unchanged files cost nothing, because git stores each content once.
- The folder's own `.gitignore` files apply, and `.git/` is never captured. Files over a size cap (10 MB) are skipped and listed on the checkpoint.
- The user's own repository, branches, index and stash are never touched. A folder that is not a git repository works the same way.
- It runs on the host, where the folder is, so it works for every execution target: the sandbox bind-mounts the same folder. The sandbox cannot reach the store.

`agent/checkpoint.py` stays the resume mechanism for unattended runs. The two share run ids, not storage.

### 2. When a checkpoint is taken

| Checkpoint | Taken | Purpose |
| --- | --- | --- |
| Turn | Before each prompt starts | Rewind a whole turn |
| Edit | After each tool call that changed the tree | Rewind to one tool call; attribution |
| Rewind | Before any rewind | Undo the rewind |

Each checkpoint records the session, turn, tool call id, tree id, time and skipped files. The run journal gets a `checkpoint` event per checkpoint and a `rewind` event per rewind, and the turn receipt lists the turn's checkpoints.

### 3. Rewind scope: code, conversation or both

The user picks the scope from the timeline or the receipt.

- **Code:** every captured path returns to its content at the checkpoint, byte for byte. Paths created since are deleted. Ignored and skipped files are left alone.
- **Conversation:** the session history is cut back to before the turn. The cut turns stay in the session file as an archived branch, and the turn's prompt goes back into the prompt box.
- **Both:** code, then conversation.

Rewind refuses while a turn is running. Processes the agent started keep running; Studio says so, since a rewind does not restart them.

### 4. Review is live by default; staged mode is opt-in

- **Live (default).** The agent's writes land in the folder, so its own commands and tests see them. The changes view lists each turn's hunks against the turn checkpoint. Rejecting a hunk reverses it in the folder; accepting it only marks it reviewed.
- **Staged (opt-in per session).** The agent works in a scratch copy at `~/.agent-forge/staging/<session>/`, mounted at `/workspace` in the sandbox or used as the working folder on `host`. Hunks reach the real folder only when the user accepts them. Staged mode is refused for folders over a size cap (500 MB of captured files), and it shows that the agent's servers run from the copy.

### 5. Attribution comes from edit checkpoints

The lines a tool call wrote are the diff between its edit checkpoint and the one before it. The bridge carries those lines forward through later checkpoints and the file on disk, so a line the user edits loses its mark. It keeps a clear time per session in the checkpoint store, so marks survive reloads; a change of the user's git `HEAD` or an explicit clear moves that time forward. Studio asks for the open file's marks and lets the editor move them as the user types.

### 6. Protocol surface

ACP extension methods on the bridge, in the style of `_agentforge/check_model`:

| Method | Does |
| --- | --- |
| `_agentforge/checkpoints/list` | Checkpoints of a session, newest first |
| `_agentforge/checkpoints/diff` | Files and hunks between two checkpoints, or a checkpoint and the folder |
| `_agentforge/rewind` | `{sessionId, checkpointId, scope: code \| conversation \| both}` |
| `_agentforge/hunks/reject` | Reverse chosen hunks in the folder (live) |
| `_agentforge/hunks/accept` | Mark hunks reviewed (live) or apply them to the folder (staged) |
| `_agentforge/attribution` | Lines of one file the agent wrote, by turn and tool call |
| `_agentforge/attribution/clear` | Forget the marks so far |

Edit checkpoints record the turn and the `toolCallId` of their tool call, so Studio matches them to timeline entries. Studio lists checkpoints when it needs them; there is no extra notification, so editors that do not know the methods see no extra traffic.

```mermaid
sequenceDiagram
    participant U as Studio
    participant B as Bridge
    participant S as Shadow store
    participant A as Agent (sandbox or host)
    U->>B: session/prompt
    B->>S: turn checkpoint
    A->>A: edit files in /workspace
    B->>S: edit checkpoint per changing tool call
    U->>B: _agentforge/checkpoints/list
    U->>B: _agentforge/rewind (scope: both)
    B->>S: rewind checkpoint, then restore tree
    B-->>U: files restored, history cut, prompt returned
```

## Consequences

- Every turn and edit can be undone exactly, in every execution target, without touching the user's git state.
- Disk use grows with changed content only. Checkpoints older than 14 days, or beyond 2 GB per folder, are pruned oldest first; Studio shows the store size.
- Snapshot time adds to each tool call that writes. The target is under 150 ms for a 10,000-file folder with a warm index; #339 measures it.
- Hunk review and the gutter build on the same data, so there is one source of truth for "what the agent changed".
- Staged mode doubles disk use for the copy and can surprise a user whose server runs from the copy. That is why it is opt-in and labelled.

## Alternatives considered

- **Reuse `agent/checkpoint.py`.** It needs a git repository and stores one patch per run. Extending it to many states would duplicate git. Rejected.
- **Commits or stashes in the user's repository.** Simple, but pollutes their history and fails outside git. Rejected.
- **Copy changed files before each tool call.** Needs a write hook in every tool, misses shell commands, and stores full copies. Rejected.
- **Filesystem overlay (overlayfs) for staged mode.** Exact and fast on Linux, but not available on macOS, Windows or every container runtime. Rejected for now; a scratch copy works everywhere.
- **Staged by default.** Safest for the folder, but the agent's own tests would run on a copy the user never sees, and live sync (#348) would show nothing until accepted. Rejected as the default.
