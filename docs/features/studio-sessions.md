# Sessions in Studio

Find, rename and fork your agent sessions, run several at once on their own git worktrees, compare their results, and hear when one finishes or needs you (`available`).

## What it does

- **Sessions** in the activity bar (`Ctrl/Cmd+Shift+S`) opens a list of the folder's sessions beside the agent, newest first.
- Opening or reloading Studio reopens the folder's newest session that is not archived. Studio starts a new session only when there is none; **New** starts one any time.
- Each row shows the title, a status, the number of turns and the last activity, such as `Verified · 3 turns · 5 min ago`.
- **Search** filters by title. **Rename** (double-click, `F2` or the pencil) saves the new title on the bridge.
- **Archive** (in **More**, `…`) moves a session under **Archived** at the end of the list; **Restore** brings it back. **Delete** asks first, then removes its messages, undo history and run logs. Your project's files stay.
- **Move to a project** is for [conversations without a project](studio-projects.md#conversations-without-a-project).
- **Fork** on a turn starts a new session that keeps that turn and the ones before it. A forked row shows a fork icon; hover it to see where it came from.
- **Parallel sessions:** switch sessions while a turn runs; it keeps streaming and its row shows **Working**. **New session in its own worktree** (the branch-plus button) gives a session its own branch, so it can edit the repository beside the others. See [Sessions on their own worktree](#sessions-on-their-own-worktree).
- **Compare** (the arrows on a row) puts that session's turn receipts beside the open session's, for the same prompt: check result, files and lines changed, commands, cost, time and tokens.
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

## Session names

A session is named from what you ask, so you can find it later. Rename it any time; Studio never replaces a name you typed.

| When | Name |
| --- | --- |
| You send the first prompt | The prompt's first line |
| A few seconds later | 3 to 6 words on the task, in your language, such as `Fix login redirect loop` |
| The prompt says too little, such as `hi` | The first line stays until the reply or a later prompt says more |

- **What is sent:** the start of the first prompt, of the latest turn and of its reply, to the provider the session already uses.
- **Model and cost:** the provider's cheapest configured model, about 300 input tokens and one short answer. The provider bills it, and the session's cost does not include it.
- **If the request fails:** the session keeps the prompt's first line, and Studio tries again when the turn ends or at the next one.
- **Older sessions:** one still named after its first prompt gets a short name the next time you prompt it.
- **Turn it off:** set `name_sessions = false` under `[agent]`. Sessions then keep the prompt's first line.

`agent-forge chat` names its sessions the same way, with the same code: `agent_forge/agent/session_title.py`. Studio and the terminal only save and show the result. Sessions made with the Python SDK keep the prompt's first line.

Other ACP clients get the name through the standard [`session_info_update`](https://agentclientprotocol.com/rfds/session-info-update) notification.

## Where it runs

Agent Forge Studio, on every execution target. The bridge records each turn's outcome in the session file and lists it in `session/list` under `_meta.outcome`. Rename, fork, archive, delete and move are Agent Forge ACP extensions, so other ACP clients see no extra traffic.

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
3. To fork, hover a prompt in the timeline and select **Fork**:
   - **Fork with files** puts the folder back to the end of that turn, then opens the new session.
   - **Fork conversation only** leaves the folder as it is.
4. The status bar reports the result, for example `Forked turn 2 into “Fork of Add tests”, 3 files put back to that turn`.
5. To turn notifications on, select the bell and allow notifications when the browser asks. The choice is saved with the layout on the bridge host, for every folder.

A fork with files saves the folder first in a rewind checkpoint, as a rewind does; the result's `undoCheckpointId` names it. The original session keeps all its turns. Commit or stash work you want to keep before forking with files.

## Sessions on their own worktree

Use a worktree session to try two approaches at once, or to keep a long task off your folder while you work. It needs a git repository with at least one commit. The design is in [ADR-036](../adr/036-worktree-sessions.md).

1. In **Sessions**, select **New session in its own worktree**. The agent header shows the branch, such as `⎇ sess_ab12…`.
2. Prompt it as usual. Its edits, commands and servers use the worktree at `~/.agent-forge/worktrees/<repo>/`, on branch `agent-forge/session/<id>`. Your folder and editor do not change.
3. Select the branch pill, or **Changes**, to review its hunks. **Reject** undoes a hunk on the branch.
4. Select **Merge into your branch**. Studio commits the session's changes, merges the branch into the branch you have checked out, and removes the worktree. The session then works in your folder.

```mermaid
flowchart LR
    A[Your folder on main] -->|New session in its own worktree| W1[Worktree, branch agent-forge/session/a]
    A --> W2[Worktree, branch agent-forge/session/b]
    W1 -->|Merge into your branch| A
    W2 -->|Merge into your branch| A
```

A merge waits, and changes nothing, when you have staged changes or uncommitted changes to the same files. Commit them, then merge again. A merge that conflicts is undone and reported; the work stays on the branch.

## When it fails

| Message | What to do |
| --- | --- |
| `Turn N has no saved files, so only its conversation can be forked` | The turn ran before checkpoints were on. Fork the conversation only. |
| `This session works in a staged copy…` | Accept or discard the staged changes in **Changes**, or fork the conversation only. |
| `Stop the turn before forking` | Wait for the turn to end, or press `Esc`. |
| `Stop the turn first` | Wait for the turn to end, or press `Esc`, then move or delete. |
| `This session has its own worktree. Merge it before deleting the session.` | Select **Merge into your branch**, then delete. |
| `Super-Agent threads have finished work here. Apply or dismiss it first` | Apply or dismiss those threads, then move the conversation. |
| `Someone else is driving this session. Take over to send a message.` | Select **Take over** at the top of the chat, then send again. |
| `Session already has an active turn` | Another window or person sent a message first. Wait for the turn to end, or stop it. |
| The bell is greyed out | The browser blocks notifications for Studio. Allow them in the site settings. |
| `A session in its own worktree needs a git repository with at least one commit.` | Run `git init` and commit once, or start a normal session. |
| `Your uncommitted changes to app.py overlap this change. Commit them first.` | Commit or undo your edits to those files, then select **Merge** again. |
| `This session works in its own worktree. Fork the conversation only…` | Fork the conversation only, or merge the session first. |

## Protocol

| Method | Params | Result |
| --- | --- | --- |
| `_agentforge/session/rename` | `{sessionId, title}` (1 to 120 characters) | `{sessionId, title}` |
| `_agentforge/session/fork` | `{sessionId, turn, code: true \| false}` | `{sessionId, title, turnsKept, code: "restored" \| "unchanged" \| "kept", restored, deleted, undoCheckpointId}` |
| `_agentforge/session/archive` | `{sessionId, archived: true \| false}` | `{sessionId, archived}` |
| `_agentforge/session/delete` | `{sessionId}` | `{sessionId}` |
| `_agentforge/session/move` | `{sessionId, path}` (an existing folder) | `{sessionId, cwd, files}` |
| `session/new` with `_meta.agentForge.worktree: true` | `{cwd, …}` | `_meta.agentForge.worktree: {branch, path}` |
| `_agentforge/session/merge` | `{sessionId}` | `{status: "merged" \| "no_changes" \| "dirty" \| "conflict" \| "error", branch, targetBranch, detail, files, revision}` |
| `_agentforge/session/receipts` | `{sessionId}` | `{sessionId, turns: [{turn, prompt, receipt}]}` (the newest 30 receipts are kept) |

| `session/load` with `_meta.agentForge.resume: {epoch, afterSeq}` | `{sessionId, …}` | Only the events after `afterSeq`, when the bridge still has them; else the full replay |
| `_agentforge/session/take_over` | `{sessionId}` | `{driver}`: the caller's connection id. A waiting permission request stays with everyone it went to |
| `_agentforge/session/presence` (notification) | `{sessionId, participants: [{id, name, driving}], driver}` | Sent to every connection of the session when someone joins, leaves or takes over |
| `_agentforge/session/turn` (notification) | `{sessionId, state: "started" \| "ended", stopReason, _meta}` | Sent to the session's other connections |

With [invited people](../guide/projects-and-chats.md#invite-someone-to-a-chat), each participant also carries `role` (`owner`, `collaborator` or `viewer`) and the person's name. `initialize` answers an invited person's client with `_meta.agentForge.person: {name, role}`. A method the role does not allow is refused with error `-32003` and `data: {reason: "forbidden", action, role}`; a method missing from the table in `agent_forge/acp/server.py` needs the owner ([ADR-076](../adr/076-invited-people-act-through-roles-decided-in-the-core.md)).

**Approvals in a shared session** ([ADR-077](../adr/077-shared-approvals-go-to-everyone-who-may-answer.md)). `session/request_permission` goes to every connection whose person may answer, with `_meta.agentForge.approval: {digest, needs}`. An answer repeats the digest in `outcome._meta.agentForge.digest`; an invited person's answer without the right one is ignored. When the request is settled, each of those connections gets `_agentforge/session/approval` with `{sessionId, toolCallId, outcome, by}`. The turn's result lists every answer in `_meta.agentForge.approvals`: `{person, name, role, category, digest, decision, ignored, at}`.

A session open on several connections is one live session ([ADR-075](../adr/075-live-sessions-are-shared-through-a-hub.md)). Each `session/update`, `_agentforge/usage` and `_agentforge/session/turn` carries its number in `_meta.agentForge.seq`. `session/new` and `session/load` answer with `_meta.agentForge.stream`: `{epoch, seq, resumed, turnRunning, connectionId}`. A prompt sent while a turn runs is refused with `data.agentForge.error.code: "busy"`, and one from a connection that does not drive with `"not_driver"`. The other connections get that prompt as a `user_message_chunk`.

`session/list` entries carry `_meta.outcome` (`verified`, `failed`, `done`, `stopped` or empty), `_meta.forkedFrom`, `_meta.worktreeBranch` and `_meta.archived`. `session/new` and `session/load` answer with `_meta.cwd`, the folder the session works in.

## Related

- [Checkpoints, rewind and change review](studio-rewind.md)
- [ACP IDE interop and Studio](acp-and-studio.md)
- [Studio layout, themes and activity bar](studio-layout.md)
