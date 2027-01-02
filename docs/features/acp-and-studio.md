# ACP IDE interop and Studio

Standard Agent Client Protocol (`stdio` and authenticated WebSocket) plus the built-in React, Monaco `DiffEditor`, and `xterm.js` Web IDE (`available`).

## What it does

- Speaks newline-delimited JSON-RPC 2.0 ACP (`initialize`, `authenticate`, `session/new`, `session/load`, `session/list`, `session/prompt`, `session/cancel`, `session/request_permission`) over `stdio` or WebSocket.
- Accepts inline `image` prompt blocks (`promptCapabilities.image`) and passes them to vision-capable models.
- Answers the `_agentforge/check_model` extension request (`{sessionId}` returns `{provider, model, status: "ok" | "error", error?}` with error card fields), so a client can report a bad key or model before the first prompt, and runs a keyless scripted dry run when a prompt carries `_meta.agentForge.dryRun: true`.
- Streams `agent_message_chunk`, structured `tool_call` / `tool_call_update` diffs, `plan`, and `subagent.*` updates.
- Streams the short progress notes Claude Sonnet and Opus 5.5 and 5.6, and Fable, write between tool calls as `agent_thought_chunk` updates. These models return the notes as thinking blocks, empty unless asked, so the Anthropic adapter requests `thinking.display: "updates"` (beta `thinking-display-updates-2026-08-18`) on Anthropic's own API. The notes are shown, not added to the reply; a model may write none in a turn.
- Streams a running command's output as `tool_call_update` deltas marked `_meta.agentForge.outputDelta: true`. A client that ignores the flag replaces the content with each chunk, and the completing update carries the full output, exit code and `duration_ms`.
- Snapshots the folder before each turn and after each tool call that changed it, answers `_agentforge/checkpoints/list` and `_agentforge/rewind` to restore code, conversation or both, `_agentforge/checkpoints/diff` with `_agentforge/hunks/accept` and `_agentforge/hunks/reject` for per-hunk review, `_agentforge/staged` for staged mode, and `_agentforge/attribution` for the lines the agent wrote. See [Checkpoints, rewind and change review](studio-rewind.md).
- Renames sessions with `_agentforge/session/rename`, archives, deletes or moves one with `_agentforge/session/archive`, `/delete` and `/move`, forks one from a turn with `_agentforge/session/fork`, starts one on its own git worktree with `session/new` `_meta.agentForge.worktree`, merges it with `_agentforge/session/merge`, returns kept receipts with `_agentforge/session/receipts`, and lists each session's latest outcome in `session/list` `_meta.outcome`. See [Sessions in Studio](studio-sessions.md).
- Offers mode `plan` (read-only; the agent writes a plan), sends the editable plan in the `plan` update's `_meta.agentForge.plan`, and takes edits and step comments with `_agentforge/plan/edit` and `_agentforge/plan/comment`. See [Plans in Studio](studio-plans.md).
- Sends the turn's usage and limits (tokens, cost, elapsed time, context fill) in the `_agentforge/usage` extension notification after each model call. Clients that do not know it ignore it.
- Keeps one live copy of a session for all connections of a bridge: each sees the same numbered events, a late one gets the running turn from its start, and a prompt during a turn is refused as `busy`. See [Sessions in Studio](studio-sessions.md#protocol).
- Lets each `session/prompt` choose who takes the turn with `_meta.agentForge.role`: `agent` or `supervisor` (the [Super-Agent](studio-super-agent.md)). Without it the session's role applies, and any other value is refused. `session/load` replays a prompt with its role when it differs from the session's. See [ADR-058](../adr/058-one-chat-with-a-role-per-turn.md) for the limits of each role.
- Ends each `session/prompt` response of a turn that called a tool with a receipt in `_meta.agentForge.receipt`: files changed with line counts, commands, verification, tokens, cost and duration, all derived from the run journal.
- Describes a run-ending error, or the limit that ended a turn early, in `_meta.agentForge.error` of the `session/prompt` response, or in `data.agentForge.error` of the JSON-RPC error when the request itself fails: `code`, `title`, `cause`, recovery `actions` (`retry`, `switch_model`, `switch_provider`, `new_session`, `add_key`, and `continue` after a step, token, cost or time limit), `detail` without command-line flags, and the `runId` and journal entry (`journal.path`, `journal.seq`). The matching `agent_message_chunk` carries `_meta.agentForge.runError: true` so a client that shows the card can skip the text.
- Names the failure in `code`: `missing_key`, `invalid_key` (HTTP 401), `request_refused` (HTTP 403, which a network policy or key permission can cause; `detail` quotes the provider), `out_of_credit`, `quota_exhausted`, `rate_limited`, `refused`, `budget`, `context_overflow`, `docker_down`, `sandbox_image`, `sandbox_start`, `network` or `unknown`.
- Offers a model picker and **Try again** when the model declines a request (`refused`, Claude's `refusal` stop). With `agent.refusal_fallback` set, the run instead retries once on that model of the same provider, shows the switch as a thought line and notes it on the receipt. Use a model from the current families only. The switch drops the first model's thinking blocks, which another model cannot read. A router, when configured, picks each turn's model itself, so the setting does not apply there.
- Retries an unreachable provider (refused, reset or dropped connection, DNS failure, no connection within 15 s) twice, one and two seconds apart, then ends the turn with `network`. A stream that drops midway is not retried, since part of the answer may already be shown.
- Ends a turn within about a second of `session/cancel`, even while it waits on the model or a command.
- Keeps the finished steps of a turn when the bridge dies mid-turn. `session/load` replays the prompt, the steps and a note that the turn was cut off, and the next prompt continues from them ([ADR-071](../adr/071-a-killed-turn-keeps-its-finished-steps.md)). Steps that never reported back replay as failed, not running.
- Serves **Agent Forge Studio** (`apps/studio/`) with file tree, Monaco editor & diff review, integrated PTY terminal (`WS /ws/terminal`), project notes with the ones agents suggest, and one chat for the Agent and the Super-Agent with its worker threads.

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

### More Studio setup

Choosing the workspace folder, API keys and live file sync are on [Setting up a Studio workspace](studio-setup.md). Markdown preview is in [Studio layout](studio-layout.md#previewing-markdown), and image attachments in [Giving the agent context](studio-context.md#attaching-images-to-a-prompt).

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
| Activity | `GET /activity` | Count the agent turns and threads that run now, over every project. The desktop app asks before it restarts. |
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
- `agent-forge studio` generates a token per start unless `AGENT_FORGE_ACP_TOKEN` is set. It opens the browser on `http://127.0.0.1:8765/#token=...` with a separate launch token that signs in once and expires after five minutes, so the real token never reaches process arguments. A snap, Flatpak or WSL browser opens this link too, which a private file under `/tmp` did not allow. The fragment never reaches server logs, and Studio removes it after connecting. When no browser opens, the terminal says to use the printed connect link. 
### Staying signed in

Sign in once per browser. Studio then remembers that browser, so a restart, an update or a reload reconnects without the link or the token.

| Question | Answer |
| --- | --- |
| How long does it last? | Until you sign out. There is no time limit on your own computer. A browser drops a cookie it has not used for 400 days; then open the link `agent-forge studio` prints. |
| How do I sign out? | **Settings** > **Disconnect** forgets this browser and signs out its other tabs. |
| How do I sign out every browser? | Start Studio with `--no-remember-browser`, or delete `~/.agent-forge/studio-browsers.json`. Changing `AGENT_FORGE_ACP_TOKEN` and restarting also does it. |
| When is a browser not remembered? | With `--no-remember-browser`, or when `--host` is not a loopback address, because Studio speaks plain HTTP. |

If the bridge no longer knows the browser, the tab says so and stops asking. Sign in from any tab, and the others reconnect when you return to them.

`127.0.0.1` and `localhost` are different hosts to a browser, and each port has its own sign-in. How the credentials work and why there is no time limit: [ADR-056](../adr/056-remembered-studio-browsers.md).

### When the bridge restarts

| What happened | What Studio does |
| --- | --- |
| Connection drops (bridge restarted, laptop slept) | Ends the running turn on screen, says it is reconnecting, and retries with backoff. |
| Bridge back, and it remembers this browser | Signs in again and reopens the conversation, with the steps the cut-off turn had finished. No reload needed. |
| Bridge back, and it no longer remembers this browser | Tries the token this page connected with, if any. If that fails, it shows the token bar: open the new link the bridge printed. |

The page keeps the token in memory only, never in browser storage, and forgets it on **Disconnect**.

A sandbox container outlives a bridge that was killed. Each container carries an `agent-forge.owner` label (`<host>:<pid>`); the next sandbox any agent-forge process starts stops the containers whose owner process is gone on this host.
- Saved API keys are protected by file permissions, not encryption. Commands that run on the host in a trusted folder run as your user and could read the key file; sandboxed commands cannot, because `~/.agent-forge` is never mounted. OS keychain storage is not supported yet.
- Token query parameters are rejected; callers must authenticate with `Authorization: Bearer` or `POST /auth/session` cookies + CSRF header.

## Related

- [Working with the agent in Studio](studio-agent-workflow.md): prompt box, servers between turns, app preview
- [ACP IDE interop guide](../acp-ide-interop.md)
- [Studio README](../../apps/studio/README.md)
- [ADR-030: Full ACP Conformance & Remote Transport](../adr/030-full-acp-conformance-and-remote-transport.md)
