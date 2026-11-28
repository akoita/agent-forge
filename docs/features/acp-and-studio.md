# ACP IDE interop and Studio

Standard Agent Client Protocol (`stdio` and authenticated WebSocket) plus the built-in React, Monaco `DiffEditor`, and `xterm.js` Web IDE (`available`).

## What it does

- Speaks newline-delimited JSON-RPC 2.0 ACP (`initialize`, `authenticate`, `session/new`, `session/load`, `session/list`, `session/prompt`, `session/cancel`, `session/request_permission`) over `stdio` or WebSocket.
- Streams `agent_message_chunk`, structured `tool_call` / `tool_call_update` diffs, `plan`, and `subagent.*` updates.
- Serves **Agent Forge Studio** (`apps/studio/`) with file tree, Monaco editor & diff review, integrated PTY terminal (`WS /ws/terminal`), repo memory editor, and Super-Agent Ticket Board.

## Where it runs

Local editors (Zed, JetBrains, Neovim) over `stdio`, or local browser clients over `127.0.0.1` HTTP/WebSocket (`agent-forge[service]`).

## How to use it

```bash
# Start stdio ACP server for editors
agent-forge acp --approval-mode prompt

# Build and launch Agent Forge Studio on loopback
export AGENT_FORGE_ACP_TOKEN="local-dev-secret"
(cd apps/studio && npm install && npm run build)
agent-forge studio --workspace .
```

## How to test it

```bash
pytest tests/unit/test_acp_conformance.py tests/unit/test_acp_ws_transport.py tests/unit/test_acp_e2e_interop.py -v
(cd apps/studio && npm run typecheck && npm run test && npm run test:e2e)
```

## Surfaces

| Surface | Entry point | Purpose |
| --- | --- | --- |
| `stdio` ACP server | `agent-forge acp` | Editor integration (Zed, JetBrains, Neovim) |
| Studio Web UI | `agent-forge studio` | Launch companion server and open Studio |
| WebSocket & HTTP bridge | `WS /ws/acp`, `/ws/terminal`, `/ws/workspace/watch`, `/auth/session`, `/workspace/*` | Authenticated browser transport |
| Registry manifest | [`agent.json`](../../agent.json) | ACP Registry metadata |

## Limits

- `agent-forge acp --transport ws` and `agent-forge studio` require `agent-forge[service]` and bind to `127.0.0.1` by default.
- Token query parameters are rejected; callers must authenticate with `Authorization: Bearer` or `POST /auth/session` cookies + CSRF header.

## Related

- [ACP IDE interop guide](../acp-ide-interop.md)
- [Studio README](../../apps/studio/README.md)
- [ADR-030: Full ACP Conformance & Remote Transport](../adr/030-full-acp-conformance-and-remote-transport.md)
