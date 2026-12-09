# Technical Specification: Reliability, Security, Testing & Deployment

> **Archived (December 2026).** This specification describes the system as first designed and is no longer maintained. For the current system read [Architecture](../../architecture.md), the [feature catalog](../../features/README.md) and [Configuration](../../configuration.md). Run API schemas are served by the hosted service at `/openapi.json`.

> Part of the [Agent Forge Technical Specification](../spec.md).

## 7. Error Handling & Reliability

### 7.1 Error Taxonomy

```python
class AgentForgeError(Exception):
    """Base exception for all Agent Forge errors."""

class LLMError(AgentForgeError):
    """Errors from LLM provider interactions."""

class LLMRateLimitError(LLMError):
    """Rate limit exceeded — should trigger retry with backoff."""

class LLMAuthError(LLMError):
    """Invalid API key or unauthorized — fail immediately."""

class LLMContextOverflowError(LLMError):
    """Prompt exceeds model context window."""

class ToolError(AgentForgeError):
    """Errors from tool execution."""

class ToolNotFoundError(ToolError):
    """LLM requested a tool that doesn't exist."""

class ToolTimeoutError(ToolError):
    """Tool execution exceeded timeout."""

class ToolExecutionError(ToolError):
    """Tool returned non-zero exit code."""

class SandboxError(AgentForgeError):
    """Errors from sandbox operations."""

class SandboxStartupError(SandboxError):
    """Failed to create or start the sandbox container."""

class SandboxTimeoutError(SandboxError):
    """Sandbox container lifetime exceeded."""

class InvalidStateTransitionError(AgentForgeError):
    """Invalid run state transition attempted."""
```

### 7.2 Retry Policies

| Component      | Retry Strategy                                    | Max Retries | Backoff               |
| -------------- | ------------------------------------------------- | ----------- | --------------------- |
| LLM API calls  | Retry on 429, 500, 502, 503 (Anthropic also 529) and timeout, streamed or not. A 429 that reports a spent daily or billing quota fails at once. | 5 | Exponential (2s base, 30s cap, honours `Retry-After`) |
| Tool execution | Retry on sandbox transient failure                | 1           | Fixed 2s              |
| Sandbox start  | Retry if Docker daemon is temporarily unavailable | 2           | Fixed 5s              |

### 7.3 Graceful Degradation

- **LLM tool-call parse failure:** Inject an error message into the conversation and let the LLM self-correct in the next iteration.
- **Unknown tool requested:** Return a friendly error listing available tools so the LLM can pick a valid one.
- **Sandbox dies mid-run:** Attempt to restart the container once with the workspace intact; if that fails, mark the run `FAILED`.

---

## 8. Security Model

### 8.1 Threat Model Summary

See [Threat Model](../../security/threat-model.md) for the full trust-boundary analysis, assets, entry points, and ranked abuse paths.

| Threat                       | Mitigation                                                      |
| ---------------------------- | --------------------------------------------------------------- |
| **Host escape from sandbox** | No `--privileged`, `no-new-privileges`, read-only root FS       |
| **Resource exhaustion**      | CPU/memory/PID limits on containers                             |
| **Malicious LLM output**     | Command blocklist in `run_shell`, path validation in file tools |
| **Data exfiltration**        | `--network none` by default; network only enabled when explicit |
| **API key leakage**          | Keys only in env vars, never logged, never passed to sandbox    |
| **Path traversal**           | All file operations validated to stay within `/workspace`       |
| **Fork bomb**                | `--pids-limit 256`                                              |
| **Disk exhaustion**          | Tmpfs size limits, workspace quota via Docker storage driver    |

### 8.2 API Key Management

- API keys and service tokens are **never** passed into the sandbox container.
- LLM keys are read from environment variables on the host (`GEMINI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `OPENROUTER_API_KEY`).
- Service tokens (GitHub, HTTP MCP auth) resolve from host environment variables first and fall back to the host-only `CredentialStore` (`~/.agent-forge/credentials.json`, mode `0600`), managed via `agent-forge auth`.
- Host-brokered `git_push` passes git credentials only via an ephemeral `0700` `GIT_ASKPASS` helper script deleted immediately after push completion, and scrubs secret values from tool outputs.
- Structured logs redact strings matching API key patterns before writing, and `.env` is gitignored.

---

## 9. Testing Strategy

### 9.1 Test Layers

| Layer           | Framework | Target                          | Coverage Goal |
| --------------- | --------- | ------------------------------- | ------------- |
| **Unit tests**  | `pytest`  | Individual modules in isolation | 80%+          |
| **Integration** | `pytest`  | Module interactions, Docker     | Key flows     |
| **End-to-end**  | `pytest`  | Full agent run on sample repo   | 3+ scenarios  |

See [Testing Guide](../../testing.md) for all runners (`make test-unit`, `make test-integration`, `make eval`, `make test-e2e`, and Studio Vitest/Playwright suites).

---

## 10. Project Structure

```
agent-forge/
├── pyproject.toml                   # Project metadata, dependencies
├── agent-forge.toml                 # Default configuration
├── Dockerfile.service               # Hosted service image
├── Dockerfile.extension             # Hosted image with extension packages
├── docker-compose.yml               # Hosted stack (service + Redis)
├── docker-compose.extensions.yml    # Multi-instance hosted override with extensions
├── Makefile                         # Common commands & quality gate (`make check`)
├── agent_forge/
│   ├── acp/                         # ACP server (stdio + WebSocket/Workspace/PTY bridge)
│   ├── agent/                       # ReAct & Code Mode loop, subagents, DevSession, verification
│   ├── auth.py                      # Host-side credential store
│   ├── cli/                         # Click CLI, one module per command group
│   ├── config.py                    # Layered configuration models
│   ├── eval/                        # 12-task deterministic benchmark corpus
│   ├── extensions/                  # Extension SDK & entry-point discovery
│   ├── llm/                         # LLM provider adapters & router
│   ├── observability/               # Structured logging, tracing, cost tracking
│   ├── orchestration/               # Task queues, worktrees, EventBus, RunEventStream, workers
│   ├── profiles/                    # Built-in agent profiles
│   ├── sandbox/                     # Docker & Bubblewrap backends + polyglot Dockerfiles
│   ├── service/                     # Hosted FastAPI service (/v1/runs)
│   ├── systems/                     # Declarative multi-agent system.yaml & topology validator
│   └── tools/                       # Built-in tools, Code Mode & MCP client
├── apps/studio/                     # React + Monaco + xterm.js Web IDE
├── docs/                            # Documentation map, features, spec, ADRs, engineering guides
├── plugins/                         # Domain extensions (cloud_deploy, evm_foundry, proof_of_audit)
├── scripts/                         # Boundary, release, docs, and git cleanup checks
└── tests/                           # Unit, integration, eval, and e2e suites
```

---

## 11. Deployment & Infrastructure

### 11.1 Hosted Images And Compose

- `Dockerfile.service` builds the base hosted runtime for `agent-forge serve`.
- `Dockerfile.extension` installs extension distributions via `--build-arg EXTENSIONS="pkg-one pkg-two"` and verifies discovery with `agent-forge extensions list`.
- `docker-compose.yml` defines the single-tenant local/dev stack (service + Redis), while `docker-compose.extensions.yml` layers multi-instance persona bindings on top.

### 11.2 GitHub Actions Dev Deployment

`.github/workflows/deploy-dev.yml` deploys the hosted environment on pushes to `main` and manual `workflow_dispatch` runs using GitHub OIDC + Google Cloud Workload Identity Federation and `gcloud compute ssh --tunnel-through-iap`:

- **Environment secrets (`dev`):** `GCP_WORKLOAD_IDENTITY_PROVIDER`, `GCP_SERVICE_ACCOUNT`
- **Environment variables (`dev`):** `DEV_GCP_PROJECT`, `DEV_GCP_ZONE`, `DEV_GCP_VM_NAME`, `DEV_DEPLOY_SCRIPT_PATH`, `DEV_DEPLOY_HEALTHCHECK_URL`

See [Hosted Service Guide](../../hosted-service.md) for deployment prerequisites and verification steps.
