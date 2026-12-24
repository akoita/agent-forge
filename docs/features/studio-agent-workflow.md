# Working with the agent in Studio

How Studio gets a new user to a first turn, how the agent panel takes prompts, keeps the agent's servers alive, and opens the apps they serve (`available`).

## What it does

- A welcome screen, a model check before the first prompt, and a dry run that needs no API key.
- A prompt box built for keyboard use: `@` mentions that attach files, symbols and live context, `/` commands, history, queued follow-ups and per-conversation drafts.
- A turn timeline that shows each step by what it did, with live command output. See [Following the agent's turn](studio-turn-timeline.md).
- One warm sandbox per conversation, so servers the agent starts keep running between turns.
- A preview pane that shows an app running in the sandbox beside the code, even with the sandbox network off.
- A **Processes** tray that lists what the agent left running, with logs and a stop button.

## Where it runs

Agent Forge Studio (`agent-forge studio`) on `127.0.0.1`, with the Docker or bwrap sandbox backend.

## How to use it

### Getting started

With no folder open, Studio starts on a prompt box for a [conversation without a project](studio-projects.md#conversations-without-a-project). In a project, the editor area shows a welcome screen with the next step until a file is open.

```mermaid
flowchart LR
    A[Session starts] --> B{Key set?}
    B -->|no| E[Error card: add a key, switch provider, check again or dry run]
    B -->|yes| C[One request, 16 output tokens at most]
    C -->|answers| D[Model chip dot turns green]
    C -->|fails| E
```

- **Model check.** When a conversation starts, and whenever the model or provider changes, Studio asks the agent whether the model answers. A missing key is reported without a request. Otherwise one minimal completion proves the key, the model id and the quota. A model that answered is not called again for 30 minutes.
- **Before the first prompt.** A dot on the model chip is amber while checking, green when ready and red when not. A failed check shows the error card in the empty conversation, with **Add an API key**, **Choose another provider** or **model**, and **Check again**. Saving a key in **API Keys** checks again.
- **Dry run.** **Try a dry run** runs one turn on a scripted model: it lists the folder, reads a README or another text file, and runs `ls -la /workspace`. No model is called, no key is needed, and no file changes. It still needs the sandbox.

### Writing a prompt

The prompt box sits at the bottom of the agent panel. The model, access and effort pickers sit as chips right under it; **N more** shows the other session settings, and hovering a chip shows its full value. A chip whose value needs context shows the setting's name too, such as **Effort Default**. Studio leaves out the Provider and Execution settings: the model chip names and switches the provider, and Mode offers Code Mode. Picking a model also switches to its provider, and new sessions start with the model you picked last, also after a restart. The list holds every supported model of each provider; set `models` under `[providers.<name>]` in `agent-forge.toml` to change it.

The model chip opens the models grouped by the company that made them, cheapest first, with input and output prices per million tokens. Type to filter by model, company or provider; **↑**, **↓** and **Enter** pick without the mouse. A model served through a gateway stays with its company and names the route, such as `claude-sonnet-5.6 via OpenRouter`. Models whose provider has no API key are dimmed, and companies with no usable model come last. Picking one shows **Add key** above the prompt box.

The **Effort** chip sets how much the model reasons before it acts: **Default**, **Low**, **Medium** or **High**. Raise it for hard tasks instead of asking for care in the prompt. **Default** uses `reasoning_effort` from `agent-forge.toml`, or the model's own default. The choice is saved with the conversation.

| Key or action | What it does |
| --- | --- |
| `Enter` / `Shift+Enter` | Send / new line. The box grows with the text. |
| `@` | Attach context: a file, folder, symbol, the editor selection, terminal output, problems, unreviewed changes or a turn receipt. See [Giving the agent context](studio-context.md). |
| `/` | Pick a command the agent advertises. |
| `↑` / `↓` | Walk back and forward through earlier prompts in this conversation. |
| `Enter` while the agent works | Queue the message. It sends when the turn ends; **Edit** or **Remove** it before then. |
| `Esc` while the agent works | Stop the turn, and the command it is running. |
| `Ctrl+L` / `Cmd+L` | Jump to the prompt box from anywhere. |
| Starter card | In an empty conversation, fills the box with a ready prompt. |

- Each conversation keeps its own unsent draft when you switch conversations or hide the panel. Drafts are not kept across a page reload, because Studio stores nothing in browser storage.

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
- All commands of a sandbox share one network namespace, on Docker and bwrap alike, so a later command can reach a server an earlier one started.

### Opening an app the agent started

When the agent starts a server in its sandbox, Studio opens it in a **preview pane** in place of the editor within a few seconds. A **Ports** chip such as `8000` also appears in the status bar; click it to reopen the preview.

| Control | What it does |
| --- | --- |
| Path box | Type a path such as `/api/pets` and press Enter. Esc restores the current path. |
| ↻ | Reload the page. |
| Fit, Desktop, Tablet, Phone | Fill the pane, or emulate 1280, 768 or 390 pixels wide. |
| ↗ | Open the same page in a browser tab. |
| Server list | Switch between servers when the sandbox runs more than one. |
| × | Close the preview. Opening a file also brings the editor back. |

- Servers already running when Studio connects get a chip but do not take over the editor.
- When the server stops, the preview closes and the status bar says so.
- The agent is told that the user sees its servers in this pane, so it reports the port instead of asking the user to run the server.

```mermaid
sequenceDiagram
    participant B as Preview pane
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

- Works with the network off: Docker relays each connection through `docker exec`; bwrap connects inside the sandbox's own network namespace.
- Each forwarded port gets its own loopback origin, so the app runs at `/` and cannot read Studio's session or call the bridge. The pane frames it in a sandboxed `iframe`; Studio's CSP allows frames only from `http://127.0.0.1:*`.
- The bridge forwards only ports a server in a running session sandbox listens on. Other ports return `404`.
- Like `--publish-port`, the listener is reachable by any local process on this machine. It closes when the sandbox stops.
- Using the preview resets the sandbox idle timer.
- Unattended runs (`agent-forge run`, the queue, the hosted service) still start and stop one sandbox per run.

### Seeing and stopping what the agent left running

Click **Processes** in the status bar (it shows how many commands run). The tray lists:

| Section | Shows | Actions |
| --- | --- | --- |
| Servers | Every port a sandbox server listens on | **Preview**, **Stop** |
| Background commands | Commands the agent started with `shell_start`, running first, with run time or exit code | **Logs** (last 32 KB, follows while running), **Stop** |

- **Stop** on a command ends its whole process group. **Stop** on a server ends whatever listens on that port, even a server started with `nohup ... &`.
- Reading logs never changes what the agent reads with `shell_poll`.
- The agent is told to start servers with `shell_start`, so they show up here with their logs.
- Esc closes the tray.

## How to test it

```bash
pytest tests/unit/test_warm_sandbox.py tests/unit/test_preview_ports.py tests/unit/test_model_check_and_dry_run.py -v
pytest tests/integration/test_warm_sandbox_integration.py -v   # needs Docker or bwrap; covers stop freeing the port
(cd apps/studio && npx vitest run src/__tests__/Welcome.test.tsx src/__tests__/PromptComposer.test.tsx src/__tests__/PreviewPane.test.tsx src/__tests__/ProcessesTray.test.tsx)
```

## Limits

- Drafts and queued follow-ups live in the page, so a reload drops them. The conversation stays, with the receipts and error cards of its newest 30 turns.
- bwrap can stop a server only when a `shell_start` command owns it.
- The tray does not yet say which turn started a command.
- A forwarded port is reachable by any local process, like `--publish-port`.
- The path box shows the path you asked for. Links clicked inside the page are cross-origin, so Studio cannot read where they lead.
- The preview URL is a `127.0.0.1` address, so it works only when the browser runs on the same machine as the bridge.

## Related

- [Giving the agent context](studio-context.md)
- [Following the agent's turn](studio-turn-timeline.md)
- [ACP IDE interop and Studio](acp-and-studio.md)
- [ADR-033: Execution targets for interactive sessions](../adr/033-execution-targets-for-interactive-sessions.md)
