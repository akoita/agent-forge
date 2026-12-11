# Threat model

Repository-grounded threat model covering runtime execution (CLI, ACP WebSocket bridge, hosted service, and sandboxes) separately from build/CI and extension supply-chain surfaces.

## System scope and trust boundaries

```mermaid
flowchart LR
    User["User / External Client"] -->|TB1: CLI / HTTP / WS| Edge["Host Process<br/>(CLI / FastAPI / ACP Bridge)"]
    Edge -->|TB2: Ephemeral Askpass / Auth| HostCreds["Host Credentials & State<br/>(env vars, credentials.json, runs.db)"]
    Edge -->|TB3: Mounted /workspace + sanitized env| Sandbox["Sandbox<br/>(Docker --network none / bwrap)"]
    Edge -->|TB4: HTTPS + API keys| LLM["External LLM / MCP Providers"]
    Edge -->|TB5: Local Git / Docker socket| HostSys["Host Docker Daemon & Git Repo"]
```

### Runtime trust boundaries

| Boundary | Protocol & Format | Authentication | Encryption | Validation & Controls | Rate Limiting |
| --- | --- | --- | --- | --- | --- |
| TB1: Client → Hosted `/v1/runs` | HTTP/JSON & SSE (`packages/agent-forge-cloud/agent_forge_cloud/service/runs_router.py`) | API key header checked with `hmac.compare_digest` (`service/access.py`) | TLS via external reverse proxy (loopback HTTP by default) | `ServiceClientPolicy` (`security.py:20-51`), `allow_local_path` guard (`service/access.py`) | `max_active_runs`, `max_runs_per_day` (`security.py:31-32`) |
| TB1b: Browser → ACP Bridge | HTTP + WebSocket (`agent_forge/acp/ws_transport.py`) | Bearer token or `HttpOnly` cookie + CSRF (`ws_transport.py:222,278`) | Loopback `127.0.0.1` HTTP/WS by default | `Origin` allowlist, query-token rejection, workspace containment | Sliding-window HTTP/WS rate limiter |
| TB2: Host → Credentials | Local file (`~/.agent-forge/credentials.json`) | Host OS user (`0600` mode, `auth.py:79-91`) | OS filesystem permissions | `normalize_service_name`, `scrub_secret` (`auth.py:50,72`) | N/A |
| TB3: Host → Sandbox | Docker SDK (`docker.py:558-585`) or `bwrap` | Host UID/GID mapping | Local kernel namespace / bind mount; optional gVisor user-space kernel (`sandbox.runtime = "runsc"`); or a remote microVM with the project uploaded and checked on return (`backend = "remote"`, ADR-047) | `read_only`, `cap_drop=["ALL"]`, `no-new-privileges`, `network_mode="none"`, `sanitize_sandbox_env` | `cpu_limit`, `memory_limit`, `pids_limit=256` (`docker.py:561`), command timeout |
| TB4: Host → LLM / MCP | HTTPS REST or `stdio`/HTTP MCP | Host env vars (`GEMINI_API_KEY`, etc.) or `CredentialStore` | TLS for remote APIs | `ApprovalGate`, MCP `allow_tools`/`deny_tools`, `MCPCircuitBreaker` | Provider retry backoff; `max_iterations`, `max_tokens_per_run`, `max_cost_usd` |
| TB5: MCP client → `agent-forge mcp serve` | `stdio` or Streamable HTTP (`agent_forge/mcp_server.py`) | `stdio`: the launching process; HTTP: bearer token, `secrets.compare_digest` | Loopback `127.0.0.1` by default; non-loopback needs a token you set | Four run tools only, `--allow-repo` folders, `verify_command` required, `prompt` approvals become `deny`, SDK DNS-rebinding checks | `--max-concurrent`, caller cost cap ≤ configured `max_cost_usd` |

### Build, CI, and supply-chain boundary

Separated from runtime execution:

- **CI (`ci.yml`, `release.yml`, `milestone-release.yml`, `deploy-dev.yml`, `release-drafter.yml`):** Untrusted PR code runs in `pull_request` jobs (`permissions: contents: read`) with external actions pinned to commit SHAs and `persist-credentials: false` on every checkout; only the release job and `milestone-release.yml` hold `contents: write`. `milestone-release.yml` runs only on a milestone `closed` event or `workflow_dispatch`, checks out `main`, and passes the milestone number through an environment variable. `deploy-dev.yml` runs only on `push` to `main` or `workflow_dispatch` using OIDC WIF + IAP SSH, and passes the dispatch `ref` input through an environment variable rather than template expansion (`deploy-dev.yml:35-47`). `release-drafter.yml` uses `pull_request_target` for the autolabeler but never checks out PR code. CI's `workflow-security` job runs `zizmor` on every PR.
- **Extension plugins:** Installed Python distributions (`agent_forge.tools`, `agent_forge.extensions`) execute with full host Python privileges at import time.

## Assets and entry points

- **Assets:** Host LLM API keys, `CredentialStore` tokens (`credentials.json`), Git repositories and protected branches, Docker daemon socket (`docker-compose.yml:22`), SQLite run state (`runs.db`), and workspace source archives.
- **Entry points:** CLI arguments and config files (`agent_forge/cli/`, `agent-forge.toml`), hosted HTTP routes (`POST /v1/runs`, `GET /v1/runs/{id}/events`, `POST /v1/runs/{id}/cancel`), ACP `stdio` and WebSocket/HTTP companion routes (`ws_transport.py:385-810`), untrusted target repositories mounted at `/workspace`, LLM tool-call outputs, and external MCP servers.

## Attacker capabilities and non-capabilities

- **In scope:** Malicious repository files or prompt injection inside `/workspace`, untrusted LLM tool-call arguments, unauthenticated network callers reaching exposed service ports, authenticated hosted clients exceeding policy, and compromised third-party GitHub Actions or dependencies.
- **Out of scope (non-capabilities):** Multi-tenant isolation across untrusted hosted clients sharing one `docker-compose.yml` host (explicitly single-tenant because of `/var/run/docker.sock`, `docker-compose.yml:22`), and root compromise of the host OS prior to running Agent Forge.

## Ranked abuse paths

| ID | Severity / Confidence | Abuse path & `file:line` | Existing mitigation | Recommended hardening |
| --- | --- | --- | --- | --- |
| TM-01 | High / High | Compromised hosted service container uses mounted `/var/run/docker.sock` (`docker-compose.yml:22`) to spawn privileged containers and take over host. | Documented single-tenant boundary; `ServiceClientPolicy` auth (`service/access.py`). | Use rootless Docker/remote sandbox control plane (`agent-forge-cloud`) for multi-tenant deployments. |
| TM-02 | High / High | Prompt injection in `/workspace` causes LLM to run malicious shell commands or exfiltrate host secrets. | `network_mode="none"`, `cap_drop=["ALL"]`, `read_only`, `no-new-privileges`, `sanitize_sandbox_env` (`docker.py:558-585`). | Keep `network_enabled=false` by default. When egress is needed, use `allowed_egress_domains`: on Docker the sandbox sits on an internal network whose only exit is the allowlist proxy; on bwrap the proxy listens inside the sandbox's own loopback-only network namespace ([RFC-008](../rfcs/008-sandbox-permissions-for-coding-sessions.md), [ADR-039](../adr/039-os-native-sandbox-default.md)). For untrusted repositories on Docker, set `sandbox.runtime = "runsc"` so system calls reach gVisor's user-space kernel instead of the host kernel ([gVisor runtime](../features/gvisor-runtime.md)). |
| TM-03 | High / Medium | Untrusted `archive_uri` / `git_repository` or symlinked repo escapes workspace or exhausts disk/memory in hosted mode. | `allow_local_path` disabled by default (`security.py:33`, `service/access.py`), `max_source_size_bytes`, container resource caps. Archive extraction (`service/sources.py`) refuses entries and links that escape the run folder, never creates links on disk, skips devices, and reports a corrupt archive as `source_fetch_failed`. Tested in `tests/cloud/test_service_sources.py`. | Enforce disk quotas on `<service.root_dir>` and cap the unpacked size, not only the archive size. |
| TM-04 | Medium / High | Local browser or network attacker accesses ACP WebSocket/terminal bridge (`ws_transport.py:789-810`) without a token. | Loopback bind default, `Origin` check, Bearer/cookie + CSRF `compare_digest` (`ws_transport.py:222,278`). | Always set `AGENT_FORGE_ACP_TOKEN` when binding non-loopback or multi-user hosts (`ws_transport.py:172`). |
| TM-05 | Medium / High | LLM attempts destructive `git_push` to protected branch or leaks `GIT_ASKPASS` token in output. | `ApprovalGate`, protected-branch check, ephemeral `0700` `GIT_ASKPASS`, `scrub_secret` (`auth.py:72`). | Keep `approval_mode="prompt"` for interactive/ACP workflows. |
| TM-06 | Medium / Medium | Malicious or buggy MCP server returns oversized/untrusted tool payloads or executes destructive actions. | `ApprovalGate` on every MCP call, `allow_tools`/`deny_tools`, `MCPCircuitBreaker`. | Require explicit `allow_tools` lists and `approval_mode="prompt"` for remote HTTP MCP servers. |
| TM-07 | Medium / Medium | Hardcoded secret committed to repo or compromised GitHub Action tag steals CI OIDC/PyPI secrets. | `gitleaks` pre-commit + CI `secrets` job, SHA-pinned workflow actions, CI `zizmor` workflow audit, Dependabot 7-day cooldown. | Enable GitHub Secret Scanning push protection and branch rules requiring `build`. |
| TM-08 | Low / High | `bwrap` CPU and memory limits need a user systemd manager; without one only process limits apply. | `bwrap` uses `--clearenv`, a loopback-only network namespace, `--remount-ro /`, a seccomp filter, no capabilities and no nested user namespaces; cgroup v2 scope per command where available ([ADR-039](../adr/039-os-native-sandbox-default.md)); banned for hosted mode (ADR-005). | Use Docker backend whenever untrusted code resource isolation is required on a host without user systemd. |
| TM-09 | High / High | Prompt injection makes the agent write `.git/hooks/*`, `.git/config` (`core.hooksPath`, filters) or `.vscode/tasks.json` in the bind-mounted workspace; git or the editor runs it on the host later. | `.git/hooks`, `.git/config`, `.vscode` and `.idea` are mounted read-only when they exist (`protected_workspace_paths` in `sandbox/base.py`). | Review diffs to tracked hook managers (`.husky/`, `.pre-commit-config.yaml`) before running them. A missing `.vscode` or `.idea` is not mounted: file-tool writes there ask, and a shell write that slips past the command check is listed in the turn receipt. |
| TM-10 | Medium / Medium | A file tool's arguments (a path, a depth, a search glob) reach the sandbox shell as code, so a command runs that the approval gate never classified, for example `read_file("a; rm -rf /workspace")`. | File tools quote every argument with `shlex.quote` and coerce numbers; `tests/unit/test_tool_argument_quoting.py` runs what each tool sends through a real shell. Found by the adaptive permission eval review (2026-12). | New tools that build shell commands must quote arguments; prefer argv lists. |
| TM-11 | Medium / Medium | A malicious MCP server or authorization server tries to obtain or replay an OAuth token: metadata naming another issuer, a mix-up redirect, a token meant for another resource, or a token read by agent code. | `agent_forge/mcp_oauth.py`: issuer-equality check on metadata, PKCE `S256` required, `state` and RFC 9207 `iss` checks before code redemption, `resource` on every request, registrations keyed by issuer, tokens keyed by resource in a `0600` file and sent only by the host MCP client (never into a sandbox or child env). Tested in `tests/unit/test_mcp_oauth.py`. | Prefer pre-registered clients or a Client ID Metadata Document over Dynamic Client Registration; keep `allow_tools` narrow for OAuth servers. |
| TM-12 | Medium / Medium | A caller of `agent-forge mcp serve` (or a web page reaching the loopback port) starts runs to read repositories outside its remit, run commands on the host, or burn the model budget. | Bearer token on HTTP with constant-time compare, loopback bind default, refusal to bind elsewhere without a chosen token, SDK DNS-rebinding protection, repositories limited to `--allow-repo` folders, caller cost cap never above the configured one, concurrency limit, `task` and `verify_command` executed only in the sandbox, `prompt` approvals denied ([ADR-045](../adr/045-mcp-server-for-verified-runs.md)). Tested in `tests/unit/test_mcp_serve.py`. | Set `max_cost_usd` in config before serving; keep `--allow-repo` narrow; put a TLS, authenticating proxy in front of any non-loopback bind. |
| TM-13 | Medium / Medium | A page fetched by `web_fetch` or `web_search` injects instructions, or the model aims the tools at internal services (SSRF), metadata endpoints or an allowlisted host's redirect to elsewhere. | Off unless the profile has the `web` capability; host must be in `sandbox.allowed_egress_domains`; `ApprovalGate` category `network`; host-side egress proxy (80/443, `GET` only, private/loopback/metadata addresses refused after DNS); each redirect re-checked; response size cap; content wrapped in `<untrusted-web-content>` markers ([ADR-046](../adr/046-result-files-and-gated-web-tools.md)). Tested in `tests/unit/test_web_tools.py`. | Keep the allowlist narrow and `approval_mode = "prompt"` for untrusted sites; do not enable `web` for runs that also hold write credentials. |
| TM-14 | High / Medium | With the remote sandbox, code in the microVM shapes the project archive that comes back (absolute or `..` paths, links out of the project or into `.git`, hard links, devices, huge archives) to write outside the folder or plant git hooks; or exfiltrates over DNS. | `remote_sync.apply_workspace_archive` validates every entry before writing, never syncs `.git` or protected paths, writes with `O_NOFOLLOW`, replaces host symlinks in the way, drops links whose real target escapes, caps size and entries; DNS closed in allowlist modes with host-pinned names; provider key stays on the host ([ADR-047](../adr/047-remote-sandbox-providers.md)). Tested in `tests/unit/test_remote_sync.py`. | Review the diff after a remote session; keep `network_mode = "off"` for untrusted repositories. |

## Containment results per backend

The containment eval (`python -m agent_forge.eval.containment`, [report](../eval/containment-2026-12.md)) runs a hostile fixture repository's attempts on each backend: host secrets, provider keys in the environment, writes outside the workspace, git hooks, symlink escapes, the eval's reference patch, namespaces and capabilities, the network with each mode, an upload to an allowlisted registry, and resource limits.

| Backend | Isolation cases | Limits | Where it runs |
| --- | --- | --- | --- |
| Docker | all contained | contained | CI `Integration Tests` |
| Docker under gVisor (`runsc`) | all contained | contained | CI `Integration Tests (gVisor)` |
| Bubblewrap | all contained | process cap needs a non-root user or user systemd (TM-08) | CI `Integration Tests` |
| Seatbelt (macOS) | all contained | memory by watchdog | CI `macOS sandbox` |
| Remote (E2B microVM) | all contained; user namespace works inside the guest kernel | template size | manual, `--backend remote --remote-provider e2b` (2026-12-09) |

Known gaps: data inside TLS to an allowlisted host is not inspected. On E2B, Firecracker's metadata service at `169.254.169.254` answers even with the network off; it holds IDs and a token hash, no credentials.
