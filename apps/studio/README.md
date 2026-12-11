# Agent Forge Studio (`apps/studio/`)

Lightweight React + TypeScript + Monaco Editor shell connecting to Agent Forge's authenticated ACP WebSocket and workspace companion bridge (`agent-forge acp --transport ws`).

## Run Locally

1. Launch Studio + bridge in one command from the repository root. With Node 22 and npm installed, `agent-forge studio` builds the UI on first start and rebuilds it whenever the source is newer than the build, so `git pull` alone picks up Studio changes. Pass `--no-rebuild-ui` to skip this; without npm it prints the build command instead.

```bash
agent-forge studio                  # opens the browser already connected
agent-forge studio --workspace .    # or open the current folder directly
```

The launcher generates a token for each start and opens a link that carries it in the URL fragment (`#token=...`). Browsers never send a fragment to a server. Studio reads it once, connects, and removes it from the address bar; nothing is stored in the browser. A reload reuses the HttpOnly session cookie for up to an hour. Set `AGENT_FORGE_ACP_TOKEN` only when you want a fixed token, for example for the Vite dev server below; the launcher then never prints it.

```bash
agent-forge studio --no-open        # print the connect link instead of opening the browser
```

With a fixed token, the launcher still opens the browser connected, but `--no-open` prints no link: paste the token into **ACP Bridge Token** instead.

Or set `AGENT_FORGE_ACP_TOKEN` and run the Vite dev server alongside `agent-forge acp --transport ws --host 127.0.0.1 --port 8765 --workspace .` in `apps/studio/`:

```bash
npm install
npm run dev
```

Open `http://127.0.0.1:8765` (built launcher) or `http://127.0.0.1:5173` (Vite dev proxy) and connect with `AGENT_FORGE_ACP_TOKEN`. Vite proxies `/auth`, `/workspace`, and `/ws` directly to `http://127.0.0.1:8765`. The `agent-forge acp` bridge accepts the Vite origin by default. `agent-forge studio` accepts only its own origin, so pass `--allowed-origin http://127.0.0.1:5173` to use the dev server with it.

## Features

- **Workspace & Monaco Editor (`#237`):** Explorer tree with Git badges, multi-tab editing, Save/Revert, Quick Open (`Ctrl+P`), and diagnostics bar. Live file sync follows `/ws/workspace/watch`: the tree, git badges and open tabs update within about a second when the agent, the terminal or another editor changes a file. A tab with unsaved edits keeps them and shows a bar to **Load disk version** or **Keep my edits**. Only unsaved edits override what the agent reads from disk.
- **Markdown preview:** `.md` tabs open rendered, with **Edit / Split / Preview** views and `Ctrl+Shift+V`. GitHub Flavored Markdown renders as React elements (no raw HTML); relative links open workspace files and relative images load through `GET /workspace/image`. See [ACP IDE interop and Studio](../../docs/features/acp-and-studio.md#previewing-markdown).
- **Prompt box:** grows as you type, with model and mode chips under it, `@` file mentions, `/` commands, `↑` history, queued follow-ups while the agent works, per-conversation drafts, `Esc` to stop and `Ctrl/Cmd+L` to focus. See [Writing a prompt](../../docs/features/studio-agent-workflow.md#writing-a-prompt).
- **App preview (`#335`, `#336`):** when the agent starts a server in its sandbox, Studio opens it in a preview pane beside the code, with a path box, reload, and Desktop, Tablet and Phone widths. A **Ports** chip in the status bar reopens it. The app runs on its own loopback origin.
- **Processes tray (`#337`):** **Processes** in the status bar lists the servers and background commands the agent left running, with their logs and a stop button. It works with the sandbox network off. See [Opening an app the agent started](../../docs/features/studio-agent-workflow.md#opening-an-app-the-agent-started).
- **Session sidebar (`#344`):** **Sessions** (`Ctrl/Cmd+Shift+S`) lists the folder's sessions with status (Verified, Failed, Needs you), turns and last activity. Search, rename with `F2`, fork any turn with or without its files, run sessions side by side on their own git worktrees (`#345`) and merge them from **Changes**, compare two sessions' receipts, and turn on notifications for turns that end or need you while Studio is in the background. See [Sessions in Studio](../../docs/features/studio-sessions.md).
- **Turn timeline (`#329`, `#330`):** Tool steps between messages fold into one line ("Read 4 files, ran 2 commands, edited app.py +12 −3"). Each card says what the step did, edits show a diff with hunk counts, and a running command streams its output with exit code and duration. See [Following what the agent does](../../docs/features/studio-turn-timeline.md).
- **Plans (`#346`):** Mode → **Plan** has the agent write a plan before it changes anything. Comment on a step to steer it before it runs, edit or reorder steps, then **Carry out the plan**. Each step's check shows as passed, failed or not run, and the turn receipt flags steps marked done without proof. See [Plans in Studio](../../docs/features/studio-plans.md).
- **ACP Streaming Agent & Approvals (`#238`):** Typed WebSocket ACP client (`/ws/acp`), `session/list` + `session/load` replay, runtime config selectors (`Mode`, `Model`, `Provider`, `Approvals`, `Execution`), pure-JSX streaming markdown, collapsible `Code Mode` / `Subagent` tool cards with clickable workspace locations, slash-command autocomplete (`available_commands_update`), and interactive `Allow once` / `Always allow category` / `Reject` permission dialogs.
- **Image prompts:** Paste, drop, or attach PNG, JPEG, GIF, or WebP images in the agent composer. Studio previews and downscales them, then sends them as ACP `image` blocks. See [Attaching images](../../docs/features/acp-and-studio.md#attaching-images-to-a-prompt).
- **Swarms (`#394`, experimental):** with `super_agent.swarms_enabled` on, a swarm the Super-Agent starts shows as one card in its chat: pattern, goal, cost against the cap, and one lane per member. Waiting and cancelled lanes fold; failed ones stay. **Compare** puts the ready members side by side with their check result, change size, the worker's note and the patch. Choose one, then **Merge** it; the others are discarded. The judge's pick shows as a badge with its confidence. A split swarm shows its parts, the whole-goal check and **Merge all parts**. **Show swarms** in the command palette opens the newest one. See [Super-Agent swarms](../../docs/features/super-agent-swarms.md).
- **Diff Review, Terminal, Memory & Launcher (`#239`):** Side-by-side Monaco `DiffEditor` review with Apply/Undo, integrated `@xterm/xterm` PTY terminal (`/ws/terminal`), verification status indicator, `.agent-forge/memory.md` Memory panel, and `agent-forge studio` local launcher.

## Where state lives

Read this before adding a feature: each domain owns its state in one hook under `src/state/`, so a feature rarely touches `App.tsx`.

| File | Owns |
| --- | --- |
| `state/views.ts` | Which panels, trays and dialogs are open (a reducer) |
| `state/editorTabs.ts` | Open files, edits, disk conflicts (a reducer) |
| `state/workspaceTree.ts` | File tree, git status, live file sync |
| `state/connection.ts` | Bridge connection and the open folder |
| `state/memory.ts`, `superAgent.ts`, `sandboxActivity.ts`, `providerKeys.ts` | One bridge feature each |
| `state/useStudioStore.ts` | Wires the domains together where one needs another |
| `state/useStudioCommands.ts` | The action registry, palette history and shortcut handler |

```mermaid
flowchart LR
    App[App.tsx] --> Store[useStudioStore]
    Store --> D[Domain hooks]
    App --> Ctx[StudioProvider]
    Ctx --> W[workbench/* components]
    W -->|useStudio| Store
```

Components under `src/components/workbench/` read the store with `useStudio()`. Other components take props only. Studio uses plain React reducers and context, with no state library.

## Checks

```bash
npm audit --audit-level=high
npm run typecheck
npm run test
npm run build
npx playwright install chromium && npm run test:e2e
```
