# Agent Forge Studio (`apps/studio/`)

Lightweight React + TypeScript + Monaco Editor shell connecting to Agent Forge's authenticated ACP WebSocket and workspace companion bridge (`agent-forge acp --transport ws`).

## Run Locally

1. Build once (`npm run build`) and launch Studio + bridge in one command from the repository root:

```bash
export AGENT_FORGE_ACP_TOKEN="dev-token"
agent-forge studio                  # pick or create a folder after connecting
agent-forge studio --workspace .    # or open the current folder directly
```

Or run the Vite dev server alongside `agent-forge acp --transport ws --host 127.0.0.1 --port 8765 --workspace .` in `apps/studio/`:

```bash
npm install
npm run dev
```

Open `http://127.0.0.1:8765` (built launcher) or `http://127.0.0.1:5173` (Vite dev proxy) and connect with `AGENT_FORGE_ACP_TOKEN`. Vite proxies `/auth`, `/workspace`, and `/ws` directly to `http://127.0.0.1:8765`.

## Features

- **Workspace & Monaco Editor (`#237`):** Explorer tree with Git badges, multi-tab editing, Save/Revert, Quick Open (`Ctrl+P`), and diagnostics bar. Open tabs without unsaved edits reload after each agent turn, so the editor shows the agent's changes; only unsaved edits override what the agent reads from disk.
- **ACP Streaming Agent & Approvals (`#238`):** Typed WebSocket ACP client (`/ws/acp`), `session/list` + `session/load` replay, runtime config selectors (`Mode`, `Model`, `Provider`, `Approvals`, `Execution`), pure-JSX streaming markdown, collapsible `Code Mode` / `Subagent` tool cards with clickable workspace locations, slash-command autocomplete (`available_commands_update`), and interactive `Allow once` / `Always allow category` / `Reject` permission dialogs.
- **Image prompts:** Paste, drop, or attach PNG, JPEG, GIF, or WebP images in the agent composer. Studio previews and downscales them, then sends them as ACP `image` blocks. See [Attaching images](../../docs/features/acp-and-studio.md#attaching-images-to-a-prompt).
- **Diff Review, Terminal, Memory & Launcher (`#239`):** Side-by-side Monaco `DiffEditor` review with Apply/Undo, integrated `@xterm/xterm` PTY terminal (`/ws/terminal`), verification status indicator, `.agent-forge/memory.md` Memory panel, and `agent-forge studio` local launcher.

## Checks

```bash
npm audit --audit-level=high
npm run typecheck
npm run test
npm run build
npx playwright install chromium && npm run test:e2e
```
