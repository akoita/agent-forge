# Sessions in Studio

Find, rename and fork your agent sessions, and hear when one finishes or needs you (`available`).

## What it does

- **Sessions** in the activity bar (`Ctrl/Cmd+Shift+S`) opens a list of the folder's sessions beside the agent, newest first.
- Each row shows the title, a status, the number of turns and the last activity, such as `Verified · 3 turns · 5 min ago`.
- **Search** filters by title. **Rename** (double-click, `F2` or the pencil) saves the new title on the bridge.
- **Fork** on a turn starts a new session that keeps that turn and the ones before it. A forked row shows a fork icon; hover it to see where it came from.
- **Notifications** (the bell in the sidebar) tell you when a turn finishes, fails or needs an approval while Studio is in the background. The browser tab also shows a count, such as `(2) Agent Forge Studio`, until you come back.

| Status | Meaning |
| --- | --- |
| Working | A turn is running in this session. |
| Needs you | An approval is waiting. |
| Verified | The latest turn's check passed. |
| Failed | The latest turn failed, or its check failed. |
| Done | The latest turn ended with no check to run. |
| Stopped | You stopped the latest turn. |
| New | No turn yet. |

## Where it runs

Agent Forge Studio, on every execution target. The bridge records each turn's outcome in the session file and lists it in `session/list` under `_meta.outcome`. Rename and fork are Agent Forge ACP extensions, so other ACP clients see no extra traffic.

```mermaid
sequenceDiagram
    participant S as Studio
    participant B as Bridge
    participant C as Checkpoint store
    S->>B: _agentforge/session/fork {sessionId, turn, code}
    B->>B: copy the conversation up to the turn
    B->>C: rewind checkpoint, then restore the turn's files
    B-->>S: sessionId, code, restored, deleted
    S->>B: session/load (the new session)
```

## How to use it

1. Select **Sessions** in the activity bar.
2. Select a session to open it. Switching waits until the running turn ends.
3. To fork, hover a prompt in the timeline, or a turn receipt, and select **Fork**:
   - **Fork with files** puts the folder back to the end of that turn, then opens the new session.
   - **Fork conversation only** leaves the folder as it is.
4. The status bar reports the result, for example `Forked turn 2 into “Fork of Add tests”, 3 files put back to that turn`.
5. To turn notifications on, select the bell and allow notifications when the browser asks. The choice is saved with the layout on the bridge host, for every folder.

A fork with files saves the folder first in a rewind checkpoint, as a rewind does; the result's `undoCheckpointId` names it. The original session keeps all its turns. Commit or stash work you want to keep before forking with files.

## When it fails

| Message | What to do |
| --- | --- |
| `Turn N has no saved files, so only its conversation can be forked` | The turn ran before checkpoints were on. Fork the conversation only. |
| `This session works in a staged copy…` | Accept or discard the staged changes in **Changes**, or fork the conversation only. |
| `Stop the turn before forking` | Wait for the turn to end, or press `Esc`. |
| The bell is greyed out | The browser blocks notifications for Studio. Allow them in the site settings. |

## Protocol

| Method | Params | Result |
| --- | --- | --- |
| `_agentforge/session/rename` | `{sessionId, title}` (1 to 120 characters) | `{sessionId, title}` |
| `_agentforge/session/fork` | `{sessionId, turn, code: true \| false}` | `{sessionId, title, turnsKept, code: "restored" \| "unchanged" \| "kept", restored, deleted, undoCheckpointId}` |

`session/list` entries carry `_meta.outcome` (`verified`, `failed`, `done`, `stopped` or empty) and `_meta.forkedFrom`.

## Related

- [Checkpoints, rewind and change review](studio-rewind.md)
- [ACP IDE interop and Studio](acp-and-studio.md)
- [Studio layout, themes and activity bar](studio-layout.md)
