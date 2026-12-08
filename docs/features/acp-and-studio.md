# ACP IDE interop and Studio

Standard Agent Client Protocol (`stdio` and authenticated WebSocket) plus the built-in React, Monaco `DiffEditor`, and `xterm.js` Web IDE (`available`).

## What it does

- Speaks newline-delimited JSON-RPC 2.0 ACP (`initialize`, `authenticate`, `session/new`, `session/load`, `session/list`, `session/prompt`, `session/cancel`, `session/request_permission`) over `stdio` or WebSocket.
- Accepts inline `image` prompt blocks (`promptCapabilities.image`) and passes them to vision-capable models.
- Answers the `_agentforge/check_model` extension request (`{sessionId}` returns `{provider, model, status: "ok" | "error", error?}` with error card fields), so a client can report a bad key or model before the first prompt, and runs a keyless scripted dry run when a prompt carries `_meta.agentForge.dryRun: true`.
- Streams `agent_message_chunk`, structured `tool_call` / `tool_call_update` diffs, `plan`, and `subagent.*` updates.
- Streams a running command's output as `tool_call_update` deltas marked `_meta.agentForge.outputDelta: true`. A client that ignores the flag replaces the content with each chunk, and the completing update carries the full output, exit code and `duration_ms`.
- Snapshots the folder before each turn and after each tool call that changed it, answers `_agentforge/checkpoints/list` and `_agentforge/rewind` to restore code, conversation or both, `_agentforge/checkpoints/diff` with `_agentforge/hunks/accept` and `_agentforge/hunks/reject` for per-hunk review, `_agentforge/staged` for staged mode, and `_agentforge/attribution` for the lines the agent wrote. See [Checkpoints, rewind and change review](studio-rewind.md).
- Renames sessions with `_agentforge/session/rename`, forks one from a turn with `_agentforge/session/fork`, starts one on its own git worktree with `session/new` `_meta.agentForge.worktree`, merges it with `_agentforge/session/merge`, returns kept receipts with `_agentforge/session/receipts`, and lists each session's latest outcome in `session/list` `_meta.outcome`. See [Sessions in Studio](studio-sessions.md).
- Offers mode `plan` (read-only; the agent writes a plan), sends the editable plan in the `plan` update's `_meta.agentForge.plan`, and takes edits and step comments with `_agentforge/plan/edit` and `_agentforge/plan/comment`. See [Plans in Studio](studio-plans.md).
- Sends the turn's usage and limits (tokens, cost, elapsed time, context fill) in the `_agentforge/usage` extension notification after each model call. Clients that do not know it ignore it.
- Ends each `session/prompt` response of a turn that called a tool with a receipt in `_meta.agentForge.receipt`: files changed with line counts, commands, verification, tokens, cost and duration, all derived from the run journal.
- Describes a run-ending error in `_meta.agentForge.error` of the `session/prompt` response, or in `data.agentForge.error` of the JSON-RPC error when the request itself fails: `code`, `title`, `cause`, recovery `actions` (`retry`, `switch_model`, `switch_provider`, `new_session`, `add_key`), `detail` without command-line flags, and the `runId` and journal entry (`journal.path`, `journal.seq`). The matching `agent_message_chunk` carries `_meta.agentForge.runError: true` so a client that shows the card can skip the text.
- Names the failure in `code`: `missing_key`, `invalid_key`, `quota_exhausted`, `rate_limited`, `budget`, `context_overflow`, `docker_down`, `sandbox_image`, `sandbox_start`, `network` or `unknown`.
- Retries an unreachable provider (refused, reset or dropped connection, DNS failure, no connection within 15 s) twice, one and two seconds apart, then ends the turn with `network`. A stream that drops midway is not retried, since part of the answer may already be shown.
- Ends a turn within about a second of `session/cancel`, even while it waits on the model. A running tool command still finishes first.
- Saves each turn's prompt before the run starts (`metadata.pending_turn`). If the bridge dies mid-turn, `session/load` replays that prompt with a note that the turn was cut off. Steps of a stopped or failed turn that never reported back replay as failed, not running.
- Serves **Agent Forge Studio** (`apps/studio/`) with file tree, Monaco editor & diff review, integrated PTY terminal (`WS /ws/terminal`), repo memory editor, and the Super-Agent chat with worker threads.

## Where it runs

Local editors (Zed, JetBrains, Neovim) over `stdio`, or local browser clients over `127.0.0.1` HTTP/WebSocket (`agent-forge[service]`).

## How to use it

```bash
# Start stdio ACP server for editors
agent-forge acp --approval-mode prompt

# Launch Agent Forge Studio on loopback (builds apps/studio/dist with npm when needed)
agent-forge studio                      # pick or create a folder in the browser
agent-forge studio --workspace ~/app    # or open an existing folder directly
```

`agent-forge studio` serves the build in `apps/studio/dist/`. When that build is missing or older than the source, for example after a `git pull`, it rebuilds it with npm before starting (about 15 seconds; `npm ci` runs first only when `package-lock.json` changed). Without npm, or if the build fails, it prints the command to run and serves the previous build. `--no-rebuild-ui` turns this off.

### Layout

The agent conversation is Studio's main surface. It fills the space right of the file explorer, with messages and the prompt box in one centered reading column.

- The file pane opens beside the conversation when you open a file, review a diff, open a preview or show the terminal. It hides again when nothing is open in it.
- Drag the divider to resize the file pane (20% to 70% of the row). With the divider focused, the arrow keys move it and **Home** or a double-click restores 40%.
- **Hide Agent** in the top bar gives the whole row to the files.
- Agent messages render GitHub Flavored Markdown: tables, nested lists, task lists and code with a **Copy** button. Raw HTML is dropped and images are not fetched.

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
- Opening another folder adds it as a project tab and keeps the first one open, with its agents running. See [Several projects in Studio](studio-projects.md).

### Setting API keys

Click **API Keys** in the top bar to add, test, replace or remove a key for Anthropic, OpenAI, Gemini or OpenRouter. When the provider of the open conversation has no key, the prompt box shows **Add key**, which opens the same dialog on that provider.

```mermaid
flowchart LR
    A[Paste key in API Keys] --> B[Bridge tests it: one read-only model-list call]
    B -->|rejected| C[Not saved, error shown]
    B -->|accepted or unreachable| D[Saved to ~/.agent-forge/credentials.json, mode 0600]
    D --> E[Next prompt uses it]
```

- **Precedence:** an environment variable such as `ANTHROPIC_API_KEY` always wins. A saved key applies only when the variable is unset or empty. The dialog says which one is in use.
- **What Studio shows:** whether a key is set, where it comes from, and its last four characters. The bridge never sends a key back, and the browser never stores one.
- **Where it lives:** the key file sits on the computer that runs `agent-forge studio`, readable only by your user. Set `AGENT_FORGE_CREDENTIALS_FILE` to use another path. `agent-forge run` and `chat` read the same file.
- **Test** sends one request that lists models, so it costs no tokens. Save tests first and refuses a key the provider rejects.
- Removing a saved key does not unset an environment variable; restart Studio without it to stop using it.

### Live file sync

Studio follows `/ws/workspace/watch` while a folder is open. When the agent, the terminal or another editor changes a file, the tree, git badges and open tabs update within about a second. A tab with unsaved edits keeps them and shows a conflict bar:

- **Load disk version** replaces your edits with the file on disk.
- **Keep my edits** keeps your text; **Save** then overwrites the disk version.
- `--workspace` must name an existing folder; a missing one exits with an error instead of starting.

### Previewing Markdown

A `.md` tab opens rendered. Switch views with the **Edit**, **Split** and **Preview** buttons beside **Save**, or press `Ctrl+Shift+V` (`Cmd+Shift+V` on macOS) to flip between source and preview. The view applies to every Markdown tab.

- **Split** shows the source beside a live preview that follows your typing and the editor's scroll position.
- The preview renders GitHub Flavored Markdown: tables, fenced code with a **Copy** button, task lists, strikethrough, footnotes and autolinks.
- A relative link opens that workspace file in a tab. A `#heading` link scrolls the preview. `http(s)` and `mailto` links open in a new browser tab.
- Relative images load through `GET /workspace/image` (PNG, JPEG, GIF, WebP, AVIF, BMP, ICO and SVG, up to 10 MB).

Safety rules:

- Raw HTML in the file is dropped, never injected, and `javascript:` or other unknown link schemes render as plain text.
- Remote images are not fetched, so a README cannot track who opens it and Studio's CSP stays strict. They show as an **[image: alt]** link instead.
- Paths that leave the workspace are not resolved. The image route serves files with a sandboxing CSP and `nosniff`, so an SVG opened directly cannot run script.

### Attaching images to a prompt

Paste a screenshot into the prompt box, drop an image file on it, or click the paperclip (**Attach image**). Thumbnails appear above the box; click **×** to remove one. Send works with images alone.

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
pytest tests/unit/test_acp_conformance.py tests/unit/test_acp_ws_transport.py tests/unit/test_provider_keys.py tests/unit/test_acp_e2e_interop.py tests/unit/test_prompt_images.py tests/unit/test_model_check_and_dry_run.py -v
(cd apps/studio && npm run typecheck && npm run test && npm run test:e2e)
```

## Surfaces

| Surface | Entry point | Purpose |
| --- | --- | --- |
| `stdio` ACP server | `agent-forge acp` | Editor integration (Zed, JetBrains, Neovim) |
| Studio Web UI | `agent-forge studio` | Launch companion server and open Studio |
| WebSocket & HTTP bridge | `WS /ws/acp`, `/ws/terminal`, `/ws/workspace/watch`, `/auth/session`, `/workspace/*` | Authenticated browser transport |
| App preview | `GET /preview/ports`, `POST /preview/forward` | List servers in session sandboxes; forward one to a loopback URL. |
| Processes | `GET /preview/processes/{session}/{process}/log`, `POST /preview/processes/{session}/{process}/stop`, `POST /preview/stop-port` | Read a background command's log tail; stop a command or whatever listens on a port. `GET /preview/ports` also lists the commands. |
| Verification rerun | `POST /preview/rerun` `{sessionId, command}` | Run a command again in the session's sandbox for the verification panel. Returns exit code, output (last 200,000 characters) and duration. `409` when the sandbox stopped. |
| Workspace images | `GET /workspace/image?path=` | Serve a workspace image to the Markdown preview. `400` for non-images or paths outside the workspace. |
| API keys | `GET /settings/provider-keys`, `POST /settings/provider-keys/save`, `/test`, `/remove` | Show masked key status per provider; save, test or delete a key in the local key file. Writes need the CSRF header. |
| Studio layout | `GET /settings/layout`, `POST /settings/layout` | Read or save pane sizes, focus mode and theme for the open folder. Out-of-range values return `422`. Writes need the CSRF header. |
| Workspace selection | `GET /workspace/current`, `GET /workspace/browse`, `POST /workspace/open` | Show, browse, open or create a Studio folder. Other `/workspace/*` routes return `409` until a folder is open. |
| Projects | `GET /workspace/projects`, `POST /workspace/projects/close`, header `X-Agent-Forge-Project` | List, close and address the open projects. See [Several projects in Studio](studio-projects.md). |
| Registry manifest | [`agent.json`](../../agent.json) | ACP Registry metadata |

## Limits

- `agent-forge acp --transport ws` and `agent-forge studio` require `agent-forge[service]` and bind to `127.0.0.1` by default.
- Anyone holding the bridge token can open any folder the server user can read, the same reach the Studio terminal already has. Keep the bridge on loopback.
- `agent-forge studio` generates a token per start unless `AGENT_FORGE_ACP_TOKEN` is set. It opens a private local page (mode `0600`, deleted on exit) that forwards to `http://127.0.0.1:8765/#token=...`, so the token stays out of process arguments and server logs. Studio removes the fragment after connecting. `POST /auth/session/resume` rotates a valid session cookie so a reload reconnects without the token.

### When the bridge restarts

| What happened | What Studio does |
| --- | --- |
| Connection drops (bridge restarted, laptop slept) | Ends the running turn on screen, says it is reconnecting, and retries with backoff. |
| Bridge back with the same token (`AGENT_FORGE_ACP_TOKEN` set) | Signs in again with the token it connected with, then reopens the conversation. No reload needed. |
| Bridge back with a new token (no `AGENT_FORGE_ACP_TOKEN`) | Stops retrying and shows the token bar: open the new link the bridge printed. |

Studio keeps the token in page memory only, never in browser storage, and forgets it on **Disconnect**.

A sandbox container outlives a bridge that was killed. Each container carries an `agent-forge.owner` label (`<host>:<pid>`); the next sandbox any agent-forge process starts stops the containers whose owner process is gone on this host.
- Saved API keys are protected by file permissions, not encryption. Commands that run on the host in a trusted folder run as your user and could read the key file; sandboxed commands cannot, because `~/.agent-forge` is never mounted. OS keychain storage is not supported yet.
- Token query parameters are rejected; callers must authenticate with `Authorization: Bearer` or `POST /auth/session` cookies + CSRF header.

## Related

- [Working with the agent in Studio](studio-agent-workflow.md): prompt box, servers between turns, app preview
- [ACP IDE interop guide](../acp-ide-interop.md)
- [Studio README](../../apps/studio/README.md)
- [ADR-030: Full ACP Conformance & Remote Transport](../adr/030-full-acp-conformance-and-remote-transport.md)
