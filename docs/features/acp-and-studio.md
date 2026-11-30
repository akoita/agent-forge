# ACP IDE interop and Studio

Standard Agent Client Protocol (`stdio` and authenticated WebSocket) plus the built-in React, Monaco `DiffEditor`, and `xterm.js` Web IDE (`available`).

## What it does

- Speaks newline-delimited JSON-RPC 2.0 ACP (`initialize`, `authenticate`, `session/new`, `session/load`, `session/list`, `session/prompt`, `session/cancel`, `session/request_permission`) over `stdio` or WebSocket.
- Accepts inline `image` prompt blocks (`promptCapabilities.image`) and passes them to vision-capable models.
- Streams `agent_message_chunk`, structured `tool_call` / `tool_call_update` diffs, `plan`, and `subagent.*` updates.
- Serves **Agent Forge Studio** (`apps/studio/`) with file tree, Monaco editor & diff review, integrated PTY terminal (`WS /ws/terminal`), repo memory editor, and Super-Agent Ticket Board.

## Where it runs

Local editors (Zed, JetBrains, Neovim) over `stdio`, or local browser clients over `127.0.0.1` HTTP/WebSocket (`agent-forge[service]`).

## How to use it

```bash
# Start stdio ACP server for editors
agent-forge acp --approval-mode prompt

# Build and launch Agent Forge Studio on loopback
(cd apps/studio && npm install && npm run build)
agent-forge studio                      # pick or create a folder in the browser
agent-forge studio --workspace ~/app    # or open an existing folder directly
```

### Choosing the workspace folder

`--workspace` is optional. Without it, Studio starts with no folder open:

```mermaid
flowchart LR
    A[agent-forge studio] --> B[Browser opens connected]
    B -->|--workspace given| D[Load files, start agent session]
    B -->|no folder open| C[Open a folder picker]
    C -->|Open existing folder| D
    C -->|Create and open new folder| D
    D -->|Open Folder in top bar| C
```

- The picker starts in the directory where you ran `agent-forge studio` and lists its visible subfolders.
- **Open** accepts any absolute path, including `~/...`. **Create and open** makes the folder first.
- Switching folders closes open tabs and the terminal, and starts a new agent session in the new folder.

### Live file sync

Studio follows `/ws/workspace/watch` while a folder is open. When the agent, the terminal or another editor changes a file, the tree, git badges and open tabs update within about a second. A tab with unsaved edits keeps them and shows a conflict bar:

- **Load disk version** replaces your edits with the file on disk.
- **Keep my edits** keeps your text; **Save** then overwrites the disk version.
- `--workspace` must name an existing folder; a missing one exits with an error instead of starting.

### Servers keep running between turns

Each Studio or ACP conversation keeps one sandbox for all its turns. A dev server or test watcher the agent starts with `shell_start` keeps running after the turn ends, so the next turn can test it again.

```mermaid
stateDiagram-v2
    [*] --> Running: first turn starts the sandbox
    Running --> Running: next turn reuses it
    Running --> Stopped: idle for session_idle_timeout_seconds
    Running --> Stopped: folder switch or bridge shutdown
    Running --> Replaced: sandbox settings change or it stops responding
    Replaced --> Running
    Stopped --> [*]
```

- The idle timer starts when a turn ends. The default is 30 minutes; set `sandbox.session_idle_timeout_seconds` (`0` keeps it until shutdown).
- Background sessions in this sandbox are not cut off by `sandbox.timeout_seconds`. They stop with the sandbox.
- Reloading the browser keeps the sandbox: the bridge owns it, not the browser connection. `agent-forge acp` over stdio stops its sandboxes when the editor disconnects.
- With bwrap and the network off, each command runs in its own network namespace, so other commands cannot reach a server the agent started. Use Docker, or turn the network on.

### Opening an app the agent started

When a server in the agent's sandbox listens on a port, a **Ports** chip such as `8000 ↗` appears in the status bar within a few seconds. Click it to open the app in a new tab.

```mermaid
sequenceDiagram
    participant B as Browser tab
    participant L as Loopback listener (127.0.0.1:random)
    participant X as Bridge
    participant S as Sandbox (network off)
    B->>X: POST /preview/forward {port: 8000}
    X->>S: is port 8000 listening?
    X-->>B: http://127.0.0.1:41234/
    B->>L: GET /
    L->>S: relay through docker exec
    S-->>B: the app
```

- Works with the network off: Docker relays each connection through `docker exec`. bwrap needs the network on, which shares the host network.
- Each forwarded port gets its own loopback origin, so the app runs at `/` and cannot read Studio's session or call the bridge.
- The bridge forwards only ports a server in a running session sandbox listens on. Other ports return `404`.
- Like `--publish-port`, the listener is reachable by any local process on this machine. It closes when the sandbox stops.
- Using the preview resets the sandbox idle timer.
- Unattended runs (`agent-forge run`, the queue, the hosted service) still start and stop one sandbox per run.

### Attaching images to a prompt

Paste a screenshot into the **Ask Agent Forge...** box, drop an image file on it, or click **Attach image**. Thumbnails appear above the box; click **×** to remove one. Send works with images alone.

```mermaid
flowchart LR
    A[Paste, drop, or Attach image] --> B[Downscale to 1568 px, preview]
    B --> C[session/prompt with image + text blocks]
    C --> D{Model declares vision?}
    D -->|yes| E[Images sent with the user message]
    D -->|no| F[Turn fails with a clear error]
```

- Formats: PNG, JPEG, GIF, and WebP. At most 8 images per message and 5 MB per image.
- Claude 5.5+, GPT 6.x on the OpenAI API, Gemini 4, and OpenRouter models are treated as vision-capable.
- `openai-compatible` endpoints are not, by default. If your local model reads images, add `vision = true` to its `capabilities`; see [Configuration](../configuration.md).
- Images stay in the session history, so follow-up turns still see them. Reloading a session shows its text only.

## How to test it

```bash
pytest tests/unit/test_acp_conformance.py tests/unit/test_acp_ws_transport.py tests/unit/test_acp_e2e_interop.py tests/unit/test_prompt_images.py tests/unit/test_warm_sandbox.py tests/unit/test_preview_ports.py -v
pytest tests/integration/test_warm_sandbox_integration.py -v   # needs Docker or bwrap
(cd apps/studio && npm run typecheck && npm run test && npm run test:e2e)
```

## Surfaces

| Surface | Entry point | Purpose |
| --- | --- | --- |
| `stdio` ACP server | `agent-forge acp` | Editor integration (Zed, JetBrains, Neovim) |
| Studio Web UI | `agent-forge studio` | Launch companion server and open Studio |
| WebSocket & HTTP bridge | `WS /ws/acp`, `/ws/terminal`, `/ws/workspace/watch`, `/auth/session`, `/workspace/*` | Authenticated browser transport |
| App preview | `GET /preview/ports`, `POST /preview/forward` | List servers in session sandboxes; forward one to a loopback URL. |
| Workspace selection | `GET /workspace/current`, `GET /workspace/browse`, `POST /workspace/open` | Show, browse, open or create the Studio folder. Other `/workspace/*` routes return `409` until a folder is open. |
| Registry manifest | [`agent.json`](../../agent.json) | ACP Registry metadata |

## Limits

- `agent-forge acp --transport ws` and `agent-forge studio` require `agent-forge[service]` and bind to `127.0.0.1` by default.
- Anyone holding the bridge token can open any folder the server user can read, the same reach the Studio terminal already has. Keep the bridge on loopback.
- `agent-forge studio` generates a token per start unless `AGENT_FORGE_ACP_TOKEN` is set. It opens a private local page (mode `0600`, deleted on exit) that forwards to `http://127.0.0.1:8765/#token=...`, so the token stays out of process arguments and server logs. Studio removes the fragment after connecting. `POST /auth/session/resume` rotates a valid session cookie so a reload reconnects without the token.
- Token query parameters are rejected; callers must authenticate with `Authorization: Bearer` or `POST /auth/session` cookies + CSRF header.

## Related

- [ACP IDE interop guide](../acp-ide-interop.md)
- [Studio README](../../apps/studio/README.md)
- [ADR-030: Full ACP Conformance & Remote Transport](../adr/030-full-acp-conformance-and-remote-transport.md)
