# ADR-044: MCP 2026-07-28 Client with Legacy Fallback and Host-Brokered OAuth

- **Status:** Accepted
- **Date:** 2026-12-09
- **Issues:** [#289](https://github.com/akoita/agent-forge/issues/289) · Epic [#275](https://github.com/akoita/agent-forge/issues/275)
- **Deciders:** `@akoita`
- **Builds on:** [ADR-012](012-mcp-client-tool-integration.md), [ADR-032](032-evidence-gated-orchestration-and-core-package-boundary.md)

## Context

The MCP client spoke `2025-03-26`. Revision [`2026-07-28`](https://modelcontextprotocol.io/specification/2026-07-28/changelog) removes the `initialize` handshake and sessions, adds `server/discover`, requires routing headers on Streamable HTTP, and deprecates Roots, Sampling, Logging, HTTP+SSE and Dynamic Client Registration. Many servers will speak older revisions for a year or more. Remote servers increasingly require OAuth.

## Decision

1. **Dual-era client.** Probe with `server/discover` carrying `2026-07-28` `_meta`. A `DiscoverResult` makes the server modern. `UnsupportedProtocolVersionError` is reported, never retried as legacy. Any other error, a stdio timeout, or an HTTP 400/404/405 without a modern error falls back to `initialize` (`2025-11-25` down to `2025-03-26`), as the spec's backward-compatibility sections prescribe.
2. **Modern requests follow the spec literally.** Per-request `_meta` with an empty `clientCapabilities`; `MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name` and `x-mcp-header` parameter headers with the base64 sentinel; invalid annotations exclude the tool.
3. **No server-to-client features.** The client offers no Roots, Sampling or elicitation. An `input_required` result becomes a tool error. HTTP+SSE stays unsupported.
4. **OAuth is brokered on the host.** `agent-forge auth mcp <server>` runs the browser flow: RFC 9728 discovery, RFC 8414/OIDC metadata with issuer equality, PKCE `S256` required, registration by pre-registration, Client ID Metadata Document, then DCR (`application_type: native`), `resource` on every request, and RFC 9207 `iss` validation. Tokens are stored per resource in a `0600` file and attached only by the host MCP client.
5. **The official SDK is the conformance reference.** Tests run the client against the MCP Python SDK (`mcp` >= 2.3) over stdio and Streamable HTTP, and against handshake-only `2025-03-26` servers.

## Consequences

- **Positive:** Agent Forge works with current and older MCP servers without configuration, and OAuth-protected servers no longer need a pasted token.
- **Accepted costs:** A silent legacy stdio server costs up to a 5 s probe at connect. Client ID Metadata Documents need a hosted HTTPS document, so the default falls back to DCR until one is configured.
- **Revisit when:** the deprecated features are removed (no earlier than July 2027), or MCP Tasks or subscriptions are needed.
