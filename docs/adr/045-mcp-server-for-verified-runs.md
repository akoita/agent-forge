# ADR-045: MCP Server for Verified Runs

- **Status:** Accepted
- **Date:** 2026-12-09
- **Issues:** [#290](https://github.com/akoita/agent-forge/issues/290) · Epic [#275](https://github.com/akoita/agent-forge/issues/275)
- **Deciders:** `@akoita`
- **Builds on:** [ADR-012](012-mcp-client-tool-integration.md) (deferred server exposure), [ADR-042](042-public-python-api.md), [ADR-044](044-mcp-2026-07-28-client-and-host-oauth.md)

## Context

Other harnesses and IDEs speak MCP. ADR-012 added the client and deferred a server. Agent Forge's distinct value is a run that ends in a patch checked by a command, so that is what a server should expose. Runs take minutes, longer than many clients wait for one tool call.

## Decision

1. **Four tools, nothing else.** `start_verified_run(repo, task, verify_command, revision?, max_cost_usd?)`, `get_run_status(run_id)`, `get_run_result(run_id)` and `cancel_run(run_id)`. No raw shell, file or tool passthrough. `verify_command` is required, so every run is a verified run.
2. **Handle and poll.** `start_verified_run` returns a `run_id` at once and the run continues in the background. MCP Tasks were not used: the official SDK does not offer them for `2026-07-28` servers yet, and polling works with every client.
3. **Same runner contract.** Each run goes through the public `agent_forge.Agent` (ADR-042): same sandbox, budgets, hooks and journal as `agent-forge run`. The agent works on a copy at `revision`, so the caller's repository is not modified.
4. **No one answers approvals.** `approval_mode = "prompt"` becomes `deny`. Other modes stay as configured.
5. **The server bounds the caller.** Repositories must sit under an `--allow-repo` folder (default: the current folder). A caller's `max_cost_usd` can lower the configured cap, never raise it. `--max-concurrent` (default 2) queues extra runs.
6. **Transports.** `stdio` inherits the trust of the process that launched it. Streamable HTTP binds `127.0.0.1` by default and always requires `Authorization: Bearer <token>`, compared in constant time. Without `AGENT_FORGE_MCP_SERVE_TOKEN`, a loopback server generates a token and prints it to stderr. A non-loopback bind refuses to start without a token you set. The SDK's DNS-rebinding protection (Host and Origin checks) stays on for loopback binds.
7. **Official SDK.** The protocol side is the MCP Python SDK (`mcp` extra, `mcp>=2.3`), which serves `2026-07-28` and answers legacy `initialize`.

## Trust boundary

```mermaid
flowchart LR
    Caller["MCP client (IDE, other agent)"] -->|"stdio, or HTTP + bearer token on loopback"| Server["agent-forge mcp serve"]
    Server -->|"repo under --allow-repo, cost cap, prompt→deny"| Runner["Agent runner"]
    Runner --> Sandbox["Sandbox (no network, no keys)"]
    Runner -->|"API keys stay on the host"| LLM["LLM provider"]
```

The caller is trusted to spend the server's model budget within its cap and to read repositories under the allowed folders. It is not trusted with host commands: its `task` and `verify_command` run only inside the sandbox, like any model-written command.

## Consequences

- **Positive:** Any MCP client can delegate a task and get back a patch with its verification report.
- **Accepted costs:** Run state lives in memory and ends with the server process. OAuth for the server is not offered; HTTP uses a static bearer token, so keep it on loopback or behind your own authenticating proxy.
- **Revisit when:** clients widely support MCP Tasks, or the hosted service needs remote MCP access with per-user authorization.
