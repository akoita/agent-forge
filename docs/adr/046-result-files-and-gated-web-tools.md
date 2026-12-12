# ADR-046: Result Files and Gated Web Tools

- **Status:** Accepted
- **Date:** 2026-12-09
- **Issues:** [#291](https://github.com/akoita/agent-forge/issues/291) · Epic [#275](https://github.com/akoita/agent-forge/issues/275)
- **Deciders:** `@akoita`
- **Builds on:** [ADR-019](019-declarative-tool-approvals-and-egress-proxy.md) (approvals, egress proxy), [ADR-032](032-evidence-gated-orchestration-and-core-package-boundary.md) decision 6

## Context

Every verified run ended in a Git patch on a base revision. Tasks whose result is data, a document or a report had no way to be verified, and the system prompt spoke only of code. Research tasks also need to read the web, which the sandbox blocks by default. Both must keep the guarantees of a verified run: a check the agent cannot game, and no new path out of the sandbox.

## Decision

1. **Declared outputs.** A run may declare result files (`--output`, SDK `outputs=`): paths or globs relative to the workspace, never absolute, `..` or `.git`. Outputs require a verify command.
2. **Independent check on the outputs only.** The verifier starts from a fresh copy of the original files, copies in only the declared outputs, and runs the verify command there. Edits to inputs or to the check itself are not seen. The workspace does not need to be a Git repository. A missing output fails with `missing_artifacts`; more than 5 MiB fails with `artifacts_too_large`.
3. **A second completion contract.** `artifact-task-v1` requires `artifacts_produced`, checks executed, checks passed and no unacknowledged failures. It is chosen automatically when a run declares outputs; patch runs keep `coding-task-v1`.
4. **Task-neutral prompt.** The system prompt no longer assumes code. The coding guidance moves to a default `task_guidance`, which a profile replaces; the built-in `general` profile does so.
5. **Web tools off by default, gated twice.** `web_fetch` and `web_search` exist only for profiles with the `web` capability, and reach only hosts in `sandbox.allowed_egress_domains`. Each call passes the `ApprovalGate` (category `network`).
6. **Same egress path as the sandbox.** Requests leave through the host-side egress proxy (ADR-019): ports 80 and 443, `GET` only, private, loopback and metadata addresses refused after DNS resolution. Redirects are followed by hand and each hop is checked again, which closes the redirect route to server-side request forgery ([OWASP SSRF Prevention](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html)). Responses are capped by `[web] max_fetch_bytes`.
7. **Fetched content is data.** Results are wrapped in `<untrusted-web-content>` markers, a closing marker inside the content is escaped, and the model is told not to follow instructions in it, as [OWASP LLM01](https://genai.owasp.org/llmrisk/llm01-prompt-injection/) advises for external content.
8. **Search providers.** `brave` (key from `BRAVE_SEARCH_API_KEY`, sent only by the host) or a self-hosted `searxng`. The search host must also be allowlisted.
9. **Studio's Super-Agent at Full access (#635).** The Super-Agent chat gets `web_fetch`, and `web_search` when a provider is set, only while its access level is **Full access**, the level where the user already allows network requests without asking. There the allowlist is replaced by "any public host"; decisions 6 and 7 still hold. Its threads get no web tools.

```mermaid
flowchart LR
    Model --> Gate["ApprovalGate (network)"]
    Gate -->|"profile has web + host allowlisted"| Tool["web_fetch / web_search (host)"]
    Tool --> Proxy["Egress proxy: 80/443, GET, no private IPs"]
    Proxy --> Site["Allowlisted site"]
    Site -->|"wrapped as untrusted data"| Model
```

## Consequences

- **Positive:** Data, document and report tasks are verified as strictly as code changes. Two such tasks join the deterministic corpus (`summarize-sales-csv`, `draft-release-notes`).
- **Accepted costs:** Web tools run on the host, not in the sandbox, so the proxy and allowlist are their only network boundary. A page can still carry prompt injection; the markers reduce the risk but do not remove it, so keep the allowlist narrow and approvals on for untrusted sites. At Full access the Super-Agent can read the folder and any public page in one turn, so an injected page could try to send file content out in a URL; that is the same trade the Full access level makes for a sandbox with open network, and the Super-Agent's file tools still refuse files that usually hold secrets. Outputs are not supported with `--queue`, and web tools are not yet offered in `chat`, Studio's coding agent or the SDK.
- **Revisit when:** a task needs results over 5 MiB, or other interactive sessions need web access.
