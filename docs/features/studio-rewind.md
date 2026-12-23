# Checkpoints, rewind and change review in Studio

Undo a turn the agent took, review its changes hunk by hunk, and see which lines it wrote (`available`).

## What it does

- Before each prompt, the bridge takes a **turn checkpoint** of the folder. After each tool call that changed a file, it takes an **edit checkpoint** named after that tool call.
- **Rewind** on a prompt in the timeline offers three scopes:

| Scope | What changes |
| --- | --- |
| Code and conversation | Both of the rows below |
| Code only | Every captured file returns to its bytes before the turn. Files created since are deleted. |
| Conversation only | The turn and every later turn leave the history. Their prompt goes back into the prompt box. |

- A rewind takes a **rewind checkpoint** first, so the rewind can itself be undone.
- Cut turns stay in the session file under `archived_turns`. They are not lost.
- The **Changes** view lists every change you have not reviewed yet, grouped by the turn that made it, then by file and hunk. **Accept** marks a hunk reviewed. **Reject** reverses only that hunk in the folder and keeps every other change.
- Your own git repository, branches, index and stash are never touched. A folder that is not a git repository works the same way.

## Where it runs

Agent Forge Studio and any ACP client, on every execution target. Terminal chat shares the history through [`/undo` and `/rewind`](interactive-chat-and-sessions.md#go-back), but has no hunk review or staged mode. Snapshots live on the bridge host in a private git store outside the folder, so the sandbox cannot reach them. The design is in [ADR-034](../adr/034-checkpoints-rewind-and-staged-mode.md).

```mermaid
sequenceDiagram
    participant S as Studio
    participant B as Bridge
    participant C as Checkpoint store
    S->>B: session/prompt
    B->>C: turn checkpoint
    Note over B: tool call writes files
    B->>C: edit checkpoint (toolCallId)
    S->>B: _agentforge/checkpoints/list
    S->>B: _agentforge/rewind {checkpointId, scope}
    B->>C: rewind checkpoint, then restore
    B-->>S: restored, deleted, turnsKept, prompt
```

## How to use it

1. Hover a prompt in the agent timeline. The [proof trail](studio-proof-trail.md) on the left jumps to an earlier one.
2. Select **Rewind** and pick a scope.
3. Studio reports the result in the status bar, for example `Rewound turn 3: 2 files restored, conversation back to turn 2`, and puts the prompt back in the prompt box to edit and send again.

To review changes:

1. Select **Changes** at the top right, or **Review** on a tool call that edited a file.
2. Walk the hunks with `j` and `k` (or the arrow keys). Press `a` to accept the selected hunk or `r` to reject it. **Accept file**, **Reject file** and **Accept all** act on several at once.
3. Select a file name to open it in the editor at the hunk.

### Staged mode

By default review is **live**: the agent writes straight into your folder, so its own commands and tests see the changes. Switch the Changes view to **Staged** to keep them out of your folder until you accept them:

- The agent works in a copy at `~/.agent-forge/staging/<id>/` (moved by `AGENT_FORGE_STAGING_DIR`). Its edits, commands and servers use the copy.
- **Accept** writes the hunk into your folder. **Reject** drops it from the copy.
- The agent header shows **Staged · N**, the number of changes waiting.
- Switching back to **Live** with changes still staged asks first, then discards them and deletes the copy.
- The mode is saved with the conversation, so a reload keeps it.

### Agent lines in the editor

The editor marks the lines the agent wrote in this conversation with a bar in the gutter. The bar is red when the turn's verification failed.

- Hover the bar to see the turn, its prompt and its verification result. **Show the turn's receipt** scrolls the agent chat to that turn's receipt.
- A line you edit and save loses its mark. Lines the agent wrote and you then accepted keep theirs.
- Marks survive reloads. A commit in your repository clears them, and so does **Clear the agent's line marks** in the command palette (`Ctrl+Shift+P`).
- In staged mode, only lines you have accepted into your folder are marked.

A rejected hunk is reversed byte for byte, line endings included. If the file changed since the list was loaded, the hunk is left alone and the status bar says so.

Rewind and reject are refused while a turn is running. Processes the agent started keep running: stop them from the Processes tray if they serve the old code.

ACP methods for other clients:

| Method | Params | Result |
| --- | --- | --- |
| `_agentforge/checkpoints/list` | `{sessionId}` | `{enabled, checkpoints: [{id, sessionId, turn, kind, createdAt, toolCallId, label, skipped}]}`, newest first |
| `_agentforge/rewind` | `{sessionId, checkpointId, scope: "code" \| "conversation" \| "both"}` | `{restored, deleted, undoCheckpointId, turnsKept, prompt}` |
| `_agentforge/checkpoints/diff` | `{sessionId}` | `{enabled, baseId, turns: [{turn, prompt}], files: [{path, status, binary, turn, hunks: [{id, oldStart, oldLines, newStart, newLines, lines: [{kind, text}]}]}]}` |
| `_agentforge/hunks/accept` | `{sessionId, hunks: [id]}` | `{applied, stale}`: the hunks join the review base |
| `_agentforge/hunks/reject` | `{sessionId, hunks: [id]}` | `{applied, stale}`: the hunks are reversed in the folder (the copy when staged) |
| `_agentforge/staged` | `{sessionId, enabled, discard?}` | `{staged, workDir}`; turning it off with unreviewed changes is refused unless `discard` |
| `_agentforge/attribution` | `{sessionId, path}` | `{enabled, ranges: [{start, end, turn, toolCallId}], turns: [{turn, prompt, verification}]}`; lines are 1-based and inclusive |
| `_agentforge/attribution/clear` | `{sessionId}` | `{cleared}` |

Hunks are measured against the session's **review base**. It starts at the first turn checkpoint and moves forward as you accept hunks. It is a private ref in the checkpoint store, so it survives reloads. In staged mode, hunks compare your folder with the copy instead.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `AGENT_FORGE_CHECKPOINT_DIR` | `~/.agent-forge/checkpoints` | Root of the checkpoint stores, one per folder |
| `AGENT_FORGE_STAGING_DIR` | `~/.agent-forge/staging` | Root of the scratch copies used by staged mode |

Checkpoints need `git` on the bridge host. Without it, `list` returns `enabled: false` with no checkpoints, and **Rewind** says the turn has no checkpoint.

## How to test it

```bash
pytest tests/unit/test_checkpoints.py tests/unit/test_hunk_review.py tests/unit/test_staged_mode.py tests/unit/test_attribution.py
(cd apps/studio && npm run build && npx playwright test e2e/rewind.spec.ts e2e/changes.spec.ts e2e/attribution.spec.ts)
```

`test_attribution.py` checks that marks follow later edits, survive a bridge restart and clear on commit or by command. `test_checkpoints.py` checks byte-for-byte restores (CRLF, binary, executable bit, `.gitattributes` line-ending rules), that ignored and large files are left alone, that the user's repository is untouched, and a full two-turn rewind through ACP.

## Limits

- `.gitignore`d files, `.git/` and files over 10 MB are not captured, so a rewind leaves them as they are. A checkpoint lists the large files it skipped.
- Checkpoints older than 14 days are pruned.
- Binary, added, deleted and symlinked files are one hunk for the whole file. A change of only the executable bit is not listed; rewind covers it.
- Staged mode copies the whole folder, `.git` and ignored files included, and is refused for folders over 500 MB. Servers the agent starts run from the copy.
- Line marks come from checkpoints, so a file over 10 MB or ignored by git has none.
- Rewinding conversation rewinds the whole turn. Rewinding to one tool call inside a turn is not offered yet.

## Related

- [Following the agent's turn](studio-turn-timeline.md)
- [ACP and Studio](acp-and-studio.md)
