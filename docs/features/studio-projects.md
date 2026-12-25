# Several projects in Studio

Keep several folders open in one Studio and switch between them. The project on screen is the agents' context; agents in the other projects keep working (`available`).

## What it does

- Each open folder is a **project**, shown as a tab in the top bar. Click a tab to make that project the agents' context.
- A project's view stays alive while another one is on screen: its conversations, running turns, approvals, editor tabs and terminal carry on.
- Each tab shows one live signal, so you see where you are needed without opening the project:

| Signal | Meaning |
| --- | --- |
| Amber dot | An agent is waiting for your approval |
| Pulsing blue dot | An agent is working, or a check is running |
| Green check | The open conversation's latest check passed |
| Red alert | The open conversation's latest check failed |
| Nothing | Idle, and no check has run yet |

- The **Projects** button (grid icon) opens the Projects board. It shows each open project's agent state, conversation, latest check and files to review, then your recent folders and **Open another folder…**. The button turns amber with a count when a background project waits for you.
- **Open Folder** adds a project instead of replacing the open one. Opening a folder that is already open switches to it.
- In the command palette, **Switch to project …** moves to another open project.

## Where it runs

Agent Forge Studio (`agent-forge studio`), with a bridge from this release or later. Each project keeps its own sandboxes, sessions, approvals, layout and Super-Agent ledger, as one folder did before.

```mermaid
flowchart LR
    T["Studio tab\none sign-in"] --> A["View: alpha\nagent + editor + terminal"]
    T --> B["View: beta (on screen)"]
    A -->|"X-Agent-Forge-Project: alpha"| R["Bridge: open projects"]
    B -->|"X-Agent-Forge-Project: beta"| R
    R --> PA["alpha: files, sandboxes, sessions"]
    R --> PB["beta: files, sandboxes, sessions"]
```

## How to use it

1. Start Studio as usual: `agent-forge studio --workspace ~/code/api`.
2. Click **Open Folder** and pick a second folder, for example `~/code/web`. It opens in a new tab; `api` stays open.
3. Start a turn in `web`, then click the `api` tab. The `web` tab shows a pulsing dot while its agent works, and a check or alert when its check ends.
4. Click the grid icon to see every project's state, reopen a recent folder, or close a project with its **×**.

## After a reload or a restart

Studio opens the same projects again, with the same one on screen and the same conversation in each. This holds for a page reload, a normal restart and a desktop app update.

- If Studio stopped during a turn, the turn shows the steps it had finished. Send a message to continue from them.
- A folder that no longer exists is skipped.
- A conversation you archived or deleted gives way to the project's newest one.
- With `--workspace`, Studio opens that folder only. The saved projects stay as they were for the next start without it.
- To start with fewer projects, close them with **×** in the Projects board.

## Conversations without a project

Ask a question or try an idea without opening a folder:

1. Start Studio with no folder open: it opens on an empty conversation, so type in the prompt box. The page also offers **Open folder** and your recent projects. With a project open, click **+** in the top bar and choose **Start without a project** at the bottom of **Open a folder**. In the command palette it is **New conversation without a project**.
2. Studio shows it under a **Conversations** tab. Your open projects keep their tabs and their agents.
3. Do it again for another conversation. **Sessions** lists the earlier ones.

Each conversation has a private folder of its own, which only your user can read: `~/.local/share/agent-forge/conversations/<session id>`. The agent runs in the same sandbox, with the same approvals, as in a project. It cannot see your projects or your other conversations.

**Files**, **Memory**, the terminal and Super-Agent threads show the folder of the conversation on screen. When you switch, Studio saves your unsaved edits first and closes the terminal.

To keep, put away or remove one, open **Sessions** and select **More** (`…`) on its row:

| Action | What happens |
| --- | --- |
| **Move to a project** | Pick or create a folder. The files are copied there and the conversation carries on in that project. |
| **Archive** | It leaves the list and stays under **Archived**, where **Restore** brings it back. |
| **Delete** | After you confirm, its messages, files, undo history and run logs are removed for good. |

Studio never deletes a conversation by itself. A move never replaces a file: if the project already has something with the same name, Studio says which and changes nothing. Undo history for earlier turns does not move.

## Bridge contract

| Route | Purpose |
| --- | --- |
| `GET /workspace/projects` | Open projects (`projects`), the default project (`defaultProject`), which a new page shows, and recent folders (`recent`, newest first) |
| `POST /workspace/open` | Open a folder as a project and make it the default. Other projects stay open. At most 12 projects are open at once. |
| `POST /workspace/scratch` | Open the view for conversations without a project. `projects` marks its root with `scratch: true`, and `recent` leaves it out. A request can then name one conversation's folder, `<root>/<session id>`. Needs the CSRF header. |
| `POST /workspace/projects/shown` | The page says which conversation (`sessionId`) the project at `path` shows, and whether it is on screen (`active`). `projects` then gives it back as `session`. Needs the CSRF header. |
| `POST /workspace/projects/close` | Close a project (`{"path": ...}`). Its idle sandboxes stop; a busy one finishes its turn first. Needs the CSRF header. |

Every other `/workspace/*`, `/settings/layout` and WebSocket route works in the project the request names:

- HTTP requests send the `X-Agent-Forge-Project` header with the URL-encoded folder path.
- WebSockets (`/ws/terminal`, `/ws/workspace/watch`) and image URLs use the `project` query parameter.
- A request that names no project uses the project opened or shown last, so single-project clients keep working.
- A request that names a folder that is not open gets `409`. Naming a folder never opens it.

## How to test it

```bash
pytest tests/unit/test_acp_ws_transport.py -k "projects" tests/unit/test_studio_layout.py
pytest tests/unit/test_studio_open_projects.py
(cd apps/studio && npx vitest run src/__tests__/Projects.test.tsx src/__tests__/workspaceClient.test.ts)
```

## Limits

- Open editor tabs and terminals do not come back after a restart.
- Two Studios running at once without `--workspace` share the saved list, and the last change wins.
- A project whose agents are working cannot be closed. Stop the turn first.
- Every open project keeps its editor and connections in memory. Close projects you no longer need.
- One project's file pane and agent show at a time; there is no side-by-side view of two projects.
- The signal follows the conversation on screen in that project. Another conversation there that finishes in the background shows in its Sessions list.

## Related

- [RFC-009](../rfcs/009-multi-project-workspaces.md) and [ADR-038](../adr/038-multi-project-studio.md)
- [ADR-065: Studio opens again what was open](../adr/065-studio-reopens-what-was-open.md)
- [ADR-061: Conversations without a project](../adr/061-conversations-without-a-project.md)
- [Sessions in Studio](studio-sessions.md)
- [ACP IDE interop and Studio](acp-and-studio.md)
