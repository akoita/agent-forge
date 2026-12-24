# Extensions, MCP, and model qualification

Runtime extension discovery, external MCP tool integration, isolated Git worktree helpers, host credential storage, and live model qualification (`available`).

## What it does

- **Extensions SDK (`agent_forge.extensions`):** Discovers Python entry points (`agent_forge.extensions`, `profiles`, `tools`, `prompts`, `workflows`) and scaffolds new extension packages via `init-extension`.
- **MCP client (`agent_forge.tools.mcp`):** Connects to `stdio` and Streamable `http` MCP servers, registers `mcp__<server>__<tool>` definitions, and guards calls with `ApprovalGate` and circuit breakers. It speaks MCP `2026-07-28` and falls back to `2025-11-25`, `2025-06-18` or `2025-03-26` for older servers (see [MCP protocol versions](#mcp-protocol-versions)).
- **MCP server (`agent_forge.mcp_server`):** `agent-forge mcp serve` exposes verified runs as four MCP tools over stdio or Streamable HTTP (see [Serving verified runs over MCP](#serving-verified-runs-over-mcp)).
- **MCP OAuth (`agent_forge.mcp_oauth`):** `agent-forge auth mcp <server>` authorizes an HTTP MCP server with OAuth 2.1 in your browser. The token stays on the host (see [Authorizing an HTTP MCP server](#authorizing-an-http-mcp-server)).
- **Model qualification (`agent_forge.llm`):** Probes capabilities, validates live API connectivity and coding fixes, and benchmarks profiles in sandboxes.
- **Worktrees & Host Auth:** Manages run branches (`agent-forge worktrees`) and stores host-only service tokens (`~/.agent-forge/credentials.json`, mode `0600`) for host-brokered `git_push` and MCP auth.

## Where it runs

Local CLI and hosted service runtime; extension packages live outside `agent_forge/*` (for example `plugins/cloud_deploy/`, `plugins/evm_foundry/`, `plugins/proof_of_audit/`). The [Harbor adapter](../../plugins/harbor_adapter/README.md) (`plugins/harbor_adapter/`) runs Agent Forge as a Harbor agent so public benchmarks such as Terminal-Bench can drive the runner contract.

## How to use it

```bash
agent-forge extensions list
agent-forge init-extension my-extension
agent-forge mcp list
agent-forge models list
agent-forge models validate gemini-helium --live
agent-forge models capabilities --probe
agent-forge worktrees list --repo .
agent-forge auth status
```

For a service your agents post to, prefer a [connection](connections.md): it signs in for you, limits each call to the project and asks before every change.

## MCP protocol versions

The client prefers the stateless `2026-07-28` revision and detects older servers itself:

```mermaid
flowchart TD
    Start["Connect"] --> Probe["server/discover with 2026-07-28 _meta"]
    Probe -->|DiscoverResult| Modern["Modern: every request carries _meta;<br/>HTTP adds MCP-Protocol-Version, Mcp-Method, Mcp-Name"]
    Probe -->|"-32022 Unsupported version"| Fail["Error naming the server's versions"]
    Probe -->|"other error, timeout (stdio),<br/>HTTP 400/404/405 without a modern error"| Legacy["Legacy: initialize handshake<br/>(2025-11-25 down to 2025-03-26)"]
```

- **Modern servers** get per-request `_meta` (version, `clientInfo`, empty `clientCapabilities`), no session, and the `Mcp-Param-*` headers a tool's `x-mcp-header` annotations ask for. A tool with an invalid annotation is left out with a warning.
- **Legacy servers** get the `initialize` handshake and, on HTTP, the `Mcp-Session-Id` they mint.
- **Not supported:** Roots, Sampling, Logging and the HTTP+SSE transport, all deprecated in `2026-07-28`. A server that asks for client input (`resultType: "input_required"`) gets a tool error.
- `agent-forge mcp inspect` shows the version agreed with each server.

## Authorizing an HTTP MCP server

1. Mark the server as OAuth-protected in `~/.agent-forge/config.toml`. A project's own `agent-forge.toml` can declare MCP servers only when you trust the folder ([configuration](../configuration.md#what-a-project-file-cannot-set)):

   ```toml
   [mcp.servers.tracker]
   transport = "http"
   url = "https://mcp.example.com/mcp"
   oauth = true
   ```

2. Authorize it once:

   ```bash
   agent-forge auth mcp tracker              # opens your browser
   agent-forge auth mcp tracker --no-browser # prints the URL instead
   ```

**Expected result:** `Authorized tracker at https://auth.example.com (scopes: ...)`. Runs then use the token, refreshing it when it expires.

What the client does, per the [MCP authorization spec](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization):

- Finds the authorization server from the server's protected resource metadata (RFC 9728) and rejects metadata whose `issuer` differs from the one it asked (RFC 8414).
- Refuses an authorization server without PKCE `S256`.
- Registers as a pre-registered client (`oauth_client_id`), else with a Client ID Metadata Document (`[mcp] oauth_client_metadata_url`), else with Dynamic Client Registration as a native app. Registrations are kept per issuer.
- Requests the scopes from the server's challenge, else its `scopes_supported`, and sends `resource` (RFC 8707) on every authorization and token request.
- Checks `state` and the `iss` of the redirect (RFC 9207) before redeeming the code.

**Where the token lives:** `~/.agent-forge/mcp-oauth.json`, mode `0600`. Only the host's MCP client sends it, and only to the server it was issued for. It is never put in a sandbox, a child process environment or a tool result.

**If it fails:** `needs authorization` means no token is stored; run `agent-forge auth mcp <server>`. An HTTP 403 means a missing scope; add it with `--scope`. `agent-forge auth mcp <server> --logout` forgets the token.

## Serving verified runs over MCP

`agent-forge mcp serve` lets another agent or IDE delegate a coding task and get back a verified patch ([ADR-045](../adr/045-mcp-server-for-verified-runs.md)). Install the extra first: `pip install 'agent-forge[mcp]'`.

| Tool | What it does |
| --- | --- |
| `start_verified_run` | Starts `task` on a Git repository at `revision` (default `HEAD`) and returns a `run_id`. `verify_command` is required. `protected_paths` names files the agent [may not change](check-integrity.md). |
| `get_run_status` | State, elapsed time and token use; `done` is true once the run ended. |
| `get_run_result` | Verified patch, verification report and final message. |
| `cancel_run` | Stops a running run. |

```bash
# stdio: add this command to your client's MCP config
agent-forge mcp serve --allow-repo ~/code

# Streamable HTTP on loopback, with a token you choose
AGENT_FORGE_MCP_SERVE_TOKEN=$(openssl rand -hex 32) \
  agent-forge mcp serve --transport http --port 8765 --allow-repo ~/code
```

Clients connect to `http://127.0.0.1:8765/mcp` with `Authorization: Bearer <token>`. Without the env var, a loopback server prints a fresh token to stderr. A non-loopback `--host` refuses to start without one.

- **Runs** use your config's model, sandbox, hooks and budgets, like `agent-forge run`. The agent works on a copy, so your repository is not modified.
- **Limits:** only repositories under `--allow-repo` (default: the current folder); a caller's `max_cost_usd` can lower your configured cap, never raise it; `--max-concurrent` (default 2) queues the rest.
- **Approvals:** no one is there to answer, so `approval_mode = "prompt"` becomes `deny`.
- **Lifetime:** run state lives in memory and ends with the server.

## How to test it

```bash
pytest tests/unit/test_extension_discovery.py tests/unit/test_mcp_client.py tests/unit/test_mcp_conformance.py tests/unit/test_mcp_oauth.py tests/unit/test_model_qualification.py tests/unit/test_auth_and_git_push.py -v
python3 scripts/check_boundaries.py
```

## Surfaces

| Surface | Entry point | Purpose |
| --- | --- | --- |
| Extensions | `agent-forge extensions list`, `agent-forge init-extension` | Discover and scaffold extensions |
| MCP | `agent-forge mcp list`, `agent-forge mcp inspect` | Inspect configured MCP servers |
| Models | `agent-forge models list \| validate \| benchmark \| capabilities` | List, qualify and benchmark profiles |
| Worktrees & Auth | `agent-forge worktrees list \| cleanup \| integrate`, `agent-forge auth status \| login \| logout \| import-gh \| mcp` | Manage worktrees, host tokens and MCP OAuth |

## Limits

- Core `agent_forge/*` packages must stay domain-agnostic (`scripts/check_boundaries.py` fails on domain vocabulary leakage).
- External MCP tools never receive blanket trust; each invocation routes through `ApprovalGate`.

## Related

- [Extending Agent Forge](../extending.md)
- [Engineering guide: Add an extension or profile](../engineering/add-extension-or-profile.md)
- [Configuration](../configuration.md)
