# Features

Product capability catalog for users, operators, and coding agents working with Agent Forge.

| Feature | Status | Where it runs | Agent access | What it does |
| --- | --- | --- | --- | --- |
| [Verified coding runs](verified-coding-runs.md) | available | Local CLI, Docker / Bubblewrap sandbox | CLI (`agent-forge run`, `status`, `events`, `resume`, `cancel`, `list`) | Execute autonomous ReAct or Code Mode fixes with clean-checkout verification and durable journals. |
| [Interactive chat and sessions](interactive-chat-and-sessions.md) | available | Local CLI with warm sandbox | CLI (`agent-forge chat`, `session`, `memory`) | Run multi-turn interactive sessions with `/diff`, `/undo`, context compaction, and repo memory. |
| [ACP IDE interop and Studio](acp-and-studio.md) | available | Local `stdio` ACP server & Web IDE (`apps/studio/`) | ACP (`agent-forge acp`, `/ws/acp`), CLI (`agent-forge studio`) | Connect Zed, JetBrains, Neovim, or the React + Monaco + xterm.js Studio UI over JSON-RPC. |
| [Working with the agent in Studio](studio-agent-workflow.md) | available | Studio (`apps/studio/`) with Docker or bwrap sandbox | Studio UI, HTTP (`/preview/ports`, `/preview/forward`, `/preview/processes`, `/preview/stop-port`) | Ergonomic prompt box, servers that survive between turns, a preview pane for apps the agent starts, and a tray to read and stop what it left running. |
| [Studio command palette and shortcuts](studio-command-palette.md) | available | Studio (`apps/studio/`) | Studio UI | Runs any Studio action by name with Ctrl+Shift+P, searches past prompts, commands, touched files and conversations, and lists every shortcut from one action registry. |
| [Studio layout, themes and activity bar](studio-layout.md) | available | Studio (`apps/studio/`) | Studio UI | Activity bar of views, resizable files and editor panes, an editor focus mode, light, dark and high-contrast themes, and a layout saved on the bridge host. |
| [Following the agent's turn](studio-turn-timeline.md) | available | Studio (`apps/studio/`) with Docker or bwrap sandbox | Studio UI, ACP (`tool_call_update` with `_meta.agentForge.outputDelta`) | Folds tool steps into one line per run, shows each step by what it did, streams command output live, asks for approvals inline with the policy rule and keyboard answers, meters the turn against its token, cost and time limits, ends it with a receipt you can copy into a PR, and opens a failed check to read, rerun or hand back to the agent. |
| [Hosted execution service](hosted-service.md) | available | Single-tenant FastAPI server + Docker sandbox | HTTP/SSE (`POST /v1/runs`, `GET /v1/runs/{id}/events`), CLI (`agent-forge serve`) | Accept authenticated job submissions with SQLite leases, policy quotas, and SSE streaming. |
| [Extensions, MCP, and model qualification](extensions-and-mcp.md) | available | Core CLI & runtime plugin loader | CLI (`agent-forge extensions`, `init-extension`, `mcp`, `models`, `worktrees`, `auth`) | Load domain plugins, external MCP tools, Git worktrees, host credentials, and model probes. |
| [Super-Agent orchestration and declarative systems](super-agent-and-systems.md) | partial | Local CLI & Studio Ticket Board (cloud control plane planned) | CLI (`agent-forge super`, `agent-forge system`), HTTP (`/workspace/super/*`) | Route inputs into parallel worktree tickets and validate declarative `system.yaml` topologies. |

Status values are `available`, `partial`, `planned`, or `retired`. Update this table and the linked feature page in the same PR as any feature change.
