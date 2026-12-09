# Technical Specification: Data Models, Schemas & Configuration

> **Archived (December 2026).** This specification describes the system as first designed and is no longer maintained. For the current system read [Architecture](../../architecture.md), the [feature catalog](../../features/README.md) and [Configuration](../../configuration.md). Run API schemas are served by the hosted service at `/openapi.json`.

> Part of the [Agent Forge Technical Specification](../spec.md).

## 5. Data Models & Schemas

### 5.1 Hosted Service Run API

Hosted mode exposes a versioned machine API for external clients:

- `POST /v1/runs` accepts a `RunRequest` document with `client`, `profile`, `source`, optional `target`, and optional artifact delivery preferences.
- `GET /v1/runs/{run_id}` returns a `RunStatus` document with lifecycle state, client/profile echo fields, and stable artifact references.
- `POST /v1/runs/{run_id}/cancel` authenticates the owner client, transitions the run to `cancelled`, stops any active sandbox, and removes materialized source workspaces under `<service.root_dir>/sources/`.
- `GET /v1/runs/{run_id}/events` returns a paginated `StreamEventPage` (`after_seq`, `limit`), or streams Server-Sent Events (`text/event-stream`) when `?follow=true` or `Accept: text/event-stream` is set, resuming from `after_seq` or `Last-Event-ID`.
- All request and response models carry explicit `schema_version` fields.

Supported `source` payload patterns:

- `local_path` for colocated environments (requires server and client policy opt-in)
- `archive_uri` for source bundles (`.zip`, `.tar.gz`, or `gs://` objects)
- `repository_uri` or `git_repository` for externally resolved repository inputs

Lifecycle states: `accepted`, `queued`, `running`, `completed`, `failed`, `cancelled`.

Machine-readable error codes: `invalid_request`, `source_fetch_failed`, `sandbox_start_failed`, `sandbox_execution_failed`, `policy_denied`, `unauthorized`, `quota_exceeded`.

Artifact references in `RunStatus`: `report`, `logs`, `run_metadata`.

Hosted deployments read a dedicated `service` config section (`host`, `port`, `root_dir`, `healthcheck_path`, `auth_enabled`, `api_key_header`, `clients_path`, `allow_local_path_sources`, `max_source_size_bytes`, `lease_ttl_seconds`, `recovery_interval_seconds`).

When `service.auth_enabled` is enabled, the hosted API requires an API key on all `/v1/runs` endpoints and enforces per-client policy (`api_key_env`, `allowed_profiles`, `allowed_report_schemas`, `allowed_source_kinds`, `max_active_runs`, `max_runs_per_day`, `allow_local_path`) loaded from `service.clients_path`.

Hosted mode appends JSONL audit events under `<service.root_dir>/audit/events.jsonl` and persists run ownership, idempotency keys (`Idempotency-Key` / `RunRequest.idempotency_key`), fenced worker leases, and authoritative reports in `<service.root_dir>/runs.db` (SQLite WAL mode).

FastAPI/Uvicorn and Google Cloud Storage dependencies are packaged as optional extras (`agent-forge[service]` and `agent-forge[gcs]`). Both the CLI and hosted service delegate run execution through `agent_forge.agent.runner`, while `HostedServiceClient` (`agent_forge.service.client`) provides the generic async client.

### 5.2 Configuration File Schema

Agent Forge uses a TOML configuration file (`agent-forge.toml`):

```toml
[agent]
max_iterations = 25
max_tokens_per_run = 1_000_000
default_provider = "gemini"
default_model = "gemini-4-hydrogen"
temperature = 0.0
system_prompt_path = ""

[context]
enabled = true
discover_instructions = true
max_instruction_tokens = 4000
repo_map_enabled = true
max_repo_map_tokens = 1500
max_repo_files = 500
max_working_set_files = 12
context_window_tokens = 100000
compaction_trigger_ratio = 0.75
compaction_target_ratio = 0.45
keep_recent_turns = 4
stale_tool_result_max_chars = 600
memory_enabled = true
memory_path = ".agent-forge/memory.md"
max_memory_tokens = 800

[routing]
enabled = false
strategy = "balanced"            # "cost_first", "balanced", or "capability_first"
candidates = []                  # Ordered model profile names (empty = all profiles)
downgrade_budget_fraction = 0.75
escalate_on_failures = 2

[sandbox]
backend = "auto"                 # auto | native | bwrap | docker (ADR-039)
image = "agent-forge-sandbox:latest"
image_registry = "ghcr.io/akoita"  # Prebuilt bundled images; "" always builds locally
cpu_limit = 1.0
memory_limit = "512m"
timeout_seconds = 300
network_enabled = false
network_mode = ""  # off | registries | allowlist | open (RFC-008); "" derives from legacy fields
allow_local_servers = false      # macOS: let servers listen on any port; user config only (#500)

[queue]
backend = "memory"               # "memory" or "redis"
redis_url = "redis://localhost:6379/0"
max_concurrent_runs = 4
worktree_isolation = true
worktree_root = ""
worktree_branch_prefix = "agent-forge/run"
auto_remove_unchanged_worktrees = true
merge_strategy = "merge"

[super_agent]
enabled = false
swarms_enabled = false           # agent swarms (RFC-007); needs enabled = true
on_thread_ready = "ask"          # Studio threads when done: "ask", "merge", "pull_request"
thread_max_tokens = 1600000      # Studio threads: tokens one run may use
thread_max_iterations = 40       # Studio threads: steps one run may take
swarm_default_members = 3
swarm_max_members = 8
swarm_default_max_cost_usd = 1.0
swarm_default_max_minutes = 30.0
swarm_judge_votes = 3            # judge votes per pair of best-of-N members
swarm_auto_min_confidence = 0.8  # least judge confidence for select = "auto"
swarm_review_max_claims = 6      # review claims checked by a refuter
decision_model = "typesafe/jev-1.14"  # RFC-006 decision model via openrouter; "" = LLM only
decision_min_confidence = 0.6    # below this, the configured LLM answers instead

[logging]
level = "INFO"                   # DEBUG, INFO, WARNING, ERROR
format = "text"                  # "text" or "json"
log_file = ""

[service]
host = "127.0.0.1"
port = 8000
root_dir = "~/.agent-forge/service"
healthcheck_path = "/healthz"
auth_enabled = false
api_key_header = "X-Agent-Forge-API-Key"
clients_path = "~/.agent-forge/service/clients.toml"
allow_local_path_sources = false
max_source_size_bytes = 50_000_000
lease_ttl_seconds = 300.0
recovery_interval_seconds = 5.0

[providers.gemini]
api_key_env = "GEMINI_API_KEY"
default_model = "gemini-4-hydrogen"

[providers.openai]
api_key_env = "OPENAI_API_KEY"
default_model = "gpt-6.2-sol"
api_mode = "auto"

[providers.anthropic]
api_key_env = "ANTHROPIC_API_KEY"
default_model = "claude-sonnet-5-5"
# Models offered in pickers such as Studio's. Empty uses the built-in list:
# gemini-4-{hydrogen,carbon,neon}, gpt-6.2-sol, gpt-6.2-astra, gpt-6-luna,
# claude-{sonnet,haiku,opus}-5-5, claude-fable-5-2.
models = []

[providers.openai-compatible]
base_url = ""
api_key_env = ""
default_model = ""
api_mode = "chat_completions"
api_key_required = false

[providers.openrouter]
base_url = "https://openrouter.ai/api/v1"
api_key_env = "OPENROUTER_API_KEY"
default_model = "anthropic/claude-sonnet-5-5"
api_mode = "chat_completions"
fallback_models = []

[mcp]
enabled = true
oauth_client_metadata_url = ""     # HTTPS Client ID Metadata Document (OAuth client id)

[mcp.servers.filesystem]
transport = "stdio"                # "stdio" or "http"
command = "npx"
args = ["-y", "@modelcontextprotocol/server-filesystem", "."]
approval_mode = "inherit"
allow_read_only_without_approval = false
timeout_seconds = 30.0
startup_timeout_seconds = 15.0
failure_threshold = 3
recovery_timeout_seconds = 30.0
max_output_chars = 32768
# HTTP servers only: OAuth 2.1 via `agent-forge auth mcp <name>` (#289)
oauth = false
oauth_client_id = ""
oauth_client_secret_env = ""
oauth_issuer = ""
oauth_scopes = []
oauth_redirect_port = 0
```

### 5.3 Run Persistence

Agent runs are persisted under `~/.agent-forge/runs/<run_id>/`:

```
~/.agent-forge/runs/<run_id>/
├── run.json           # AgentRun metadata (state, config, timestamps)
├── messages.jsonl     # Full conversation history (line-delimited JSON)
├── events.jsonl       # Tool invocations persisted with the run snapshot
├── stream.jsonl       # Append-only typed run-event journal (run-event-v1)
├── journal.jsonl      # Append-only fsynced step journal (run-journal-v1)
├── checkpoint.json    # Latest step checkpoint manifest and idempotency keys
├── checkpoint.patch   # Captured workspace diff at the latest checkpoint
└── summary.json       # Final cost/token summary
```

`RunJournal` writes immutable `run-journal-v1` records before each action (`action_requested`), immediately after each tool result (`action_result` with a SHA-256 `idempotency_key`), and on every state transition and checkpoint. `agent-forge resume <run_id>` reconciles completed actions from `journal.jsonl`, and `agent-forge replay <run_id|path>` validates state transitions.

---

## 6. Configuration

### 6.1 Configuration Precedence

Configuration is resolved in order (highest priority first):

1. **CLI flags** — e.g., `--model gemini-4-hydrogen --max-iterations 10`
2. **Environment variables** — e.g., `AGENT_FORGE_AGENT_MAX_ITERATIONS=10`
3. **Project config** — `./agent-forge.toml` in the current directory
4. **User config** — `~/.agent-forge/config.toml`
5. **Built-in defaults** — Pydantic defaults in `agent_forge/config.py`

### 6.2 Environment Variable Mapping

Format: `AGENT_FORGE_{SECTION}_{KEY}` (uppercase, underscored). See [Configuration](../../configuration.md) for full details.

| Env Var                            | Config Path            |
| ---------------------------------- | ---------------------- |
| `AGENT_FORGE_AGENT_EXECUTION_MODE` | `agent.execution_mode` |
| `AGENT_FORGE_AGENT_MAX_ITERATIONS` | `agent.max_iterations` |
| `AGENT_FORGE_AGENT_POST_EDIT_DIAGNOSTICS` | `agent.post_edit_diagnostics` |
| `AGENT_FORGE_CONTEXT_ENABLED` | `context.enabled` |
| `AGENT_FORGE_CONTEXT_MAX_INSTRUCTION_TOKENS` | `context.max_instruction_tokens` |
| `AGENT_FORGE_CONTEXT_MAX_REPO_MAP_TOKENS` | `context.max_repo_map_tokens` |
| `AGENT_FORGE_CONTEXT_CONTEXT_WINDOW_TOKENS` | `context.context_window_tokens` |
| `AGENT_FORGE_CONTEXT_COMPACTION_TRIGGER_RATIO` | `context.compaction_trigger_ratio` |
| `AGENT_FORGE_CONTEXT_KEEP_RECENT_TURNS` | `context.keep_recent_turns` |
| `AGENT_FORGE_ROUTING_ENABLED` | `routing.enabled` |
| `AGENT_FORGE_ROUTING_STRATEGY` | `routing.strategy` |
| `AGENT_FORGE_ROUTING_CANDIDATES` | `routing.candidates` (comma-separated) |
| `AGENT_FORGE_ROUTING_DOWNGRADE_BUDGET_FRACTION` | `routing.downgrade_budget_fraction` |
| `AGENT_FORGE_ROUTING_ESCALATE_ON_FAILURES` | `routing.escalate_on_failures` |
| `AGENT_FORGE_PROVIDERS_OPENAI_COMPATIBLE_BASE_URL` | `providers["openai-compatible"].base_url` |
| `AGENT_FORGE_PROVIDERS_OPENAI_COMPATIBLE_DEFAULT_MODEL` | `providers["openai-compatible"].default_model` |
| `AGENT_FORGE_PROVIDERS_OPENAI_COMPATIBLE_API_KEY_REQUIRED` | `providers["openai-compatible"].api_key_required` |
| `AGENT_FORGE_PROVIDERS_ANTHROPIC_MODELS` | `providers["anthropic"].models` (comma-separated; same for `GEMINI_`, `OPENAI_`, `OPENROUTER_`) |
| `AGENT_FORGE_PROVIDERS_OPENROUTER_DEFAULT_MODEL` | `providers["openrouter"].default_model` |
| `AGENT_FORGE_PROVIDERS_OPENROUTER_FALLBACK_MODELS` | `providers["openrouter"].fallback_models` (comma-separated) |
| `AGENT_FORGE_PROVIDERS_OPENROUTER_ZDR` | `providers["openrouter"].zdr` |
| `AGENT_FORGE_PROVIDERS_OPENROUTER_DATA_COLLECTION` | `providers["openrouter"].data_collection` |
| `AGENT_FORGE_SANDBOX_MEMORY_LIMIT` | `sandbox.memory_limit` |
| `AGENT_FORGE_SANDBOX_ALLOW_LOCAL_SERVERS` | `sandbox.allow_local_servers` (macOS sandbox; ignored in a project's `agent-forge.toml`) |
| `AGENT_FORGE_QUEUE_BACKEND`        | `queue.backend`        |
| `AGENT_FORGE_QUEUE_WORKTREE_ISOLATION` | `queue.worktree_isolation` |
| `AGENT_FORGE_QUEUE_WORKTREE_ROOT`  | `queue.worktree_root`  |
| `AGENT_FORGE_HOOKS_ENABLED` | `hooks.enabled` |
| `AGENT_FORGE_HOOKS_ALLOW_PROJECT` | `hooks.allow_project` |
| `AGENT_FORGE_SKILLS_ENABLED` | `skills.enabled` |
| `AGENT_FORGE_SKILLS_PROJECT` | `skills.project` |
| `AGENT_FORGE_SKILLS_USER` | `skills.user` |
| `AGENT_FORGE_TELEMETRY_OTEL_ENABLED` | `telemetry.otel_enabled` |
| `AGENT_FORGE_TELEMETRY_CAPTURE_CONTENT` | `telemetry.capture_content` |
| `OTEL_EXPORTER_OTLP_ENDPOINT` (and other `OTEL_EXPORTER_OTLP_*`) | OTLP/HTTP collector for exported spans (OpenTelemetry standard) |
| `TRACEPARENT` | W3C parent span for a run started by an outside caller |
| `AGENT_FORGE_SUBAGENTS_ENABLED` | `subagents.enabled` |
| `AGENT_FORGE_SUBAGENTS_MAX_DEPTH` | `subagents.max_depth` |
| `AGENT_FORGE_SUBAGENTS_MAX_SUBAGENTS_PER_RUN` | `subagents.max_subagents_per_run` |
| `AGENT_FORGE_SUBAGENTS_MAX_ITERATIONS` | `subagents.max_iterations` |
| `AGENT_FORGE_SUBAGENTS_MAX_TOKENS` | `subagents.max_tokens` |
| `AGENT_FORGE_SUBAGENTS_MAX_RESULT_CHARS` | `subagents.max_result_chars` |
| `AGENT_FORGE_SUBAGENTS_BRANCH_PREFIX` | `subagents.branch_prefix` |
| `AGENT_FORGE_QUEUE_WORKTREE_BRANCH_PREFIX` | `queue.worktree_branch_prefix` |
| `AGENT_FORGE_QUEUE_AUTO_REMOVE_UNCHANGED_WORKTREES` | `queue.auto_remove_unchanged_worktrees` |
| `AGENT_FORGE_QUEUE_MERGE_STRATEGY` | `queue.merge_strategy` |
| `AGENT_FORGE_MCP_ENABLED`          | `mcp.enabled`          |
| `AGENT_FORGE_SERVICE_AUTH_ENABLED` | `service.auth_enabled` |
| `AGENT_FORGE_SERVICE_PORT`         | `service.port`         |
| `AGENT_FORGE_ACP_TOKEN`            | Default bearer token env for `agent-forge acp --transport ws` |
| `AGENT_FORGE_MCP_SERVE_TOKEN`      | Bearer token HTTP clients send to `agent-forge mcp serve --transport http` (`--token-env` names another variable) |
| `AGENT_FORGE_CONTROL_PLANE_URL`    | Default control-plane URL for `agent-forge deploy` (`http://127.0.0.1:8000`) |
| `AGENT_FORGE_API_KEY`              | API key env for remote `agent-forge deploy` and hosted requests |
| `GEMINI_API_KEY`                   | (direct, not prefixed) |
| `OPENAI_API_KEY`                   | (direct, not prefixed) |
| `OPENROUTER_API_KEY`               | (direct, not prefixed) |
| `ANTHROPIC_API_KEY`                | (direct, not prefixed) |
| `AGENT_FORGE_CREDENTIALS_FILE`     | Key file for provider keys saved from Studio (default `~/.agent-forge/credentials.json`); used only when the provider's variable is unset |
| `AGENT_FORGE_ACP_PREFERENCES_FILE` | Last provider and model picked in an ACP session, used for new sessions (default `~/.agent-forge/acp-preferences.json`) |
| `AGENT_FORGE_STUDIO_LAYOUT_FILE`   | Pane sizes and focus mode Studio saves per folder, and the theme and activity bar labels (default `~/.agent-forge/studio-layout.json`) |
| `AGENT_FORGE_STAGING_DIR`          | Root of the scratch copies used by staged review (default `~/.agent-forge/staging`) |
| `AGENT_FORGE_CHECKPOINT_DIR`       | Root of the per-folder checkpoint stores used by rewind (default `~/.agent-forge/checkpoints`) |
