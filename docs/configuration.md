# Configuration

> Complete reference for all configuration options.

## Precedence Order

Configuration is resolved in layers (highest priority first):

1. **CLI flags** — `--max-iterations 10`
2. **Environment variables** — `AGENT_FORGE_AGENT_MAX_ITERATIONS=10`
3. **Project config** — `./agent-forge.toml` in your repo root
4. **User config** — `~/.agent-forge/config.toml`
5. **Built-in defaults** — Pydantic model defaults

## Config File Format

Both project and user configs use TOML.

When no layer sets `default_provider` or `default_model`, Agent Forge picks the model from the keys you have: Gemini (`gemini-4-hydrogen`) when `GEMINI_API_KEY` is set, otherwise `claude-haiku-5-5`, `gpt-6-luna` or OpenRouter's default, in that order, for the first key it finds. A key saved in Studio counts too. Set either field, or pass `--provider` or `--model`, to choose yourself. `agent-forge doctor` prints the result.

```toml
[agent]
max_iterations = 25
max_tokens_per_run = 1000000   # every model call counts; 40,000 per step
default_provider = "gemini"
default_model = "gemini-4-hydrogen"
temperature = 0.0
system_prompt_path = ""
approval_mode = "auto"          # "auto", "prompt", or "deny"
execution_mode = "tool_calling" # "tool_calling" or opt-in "code_mode"
post_edit_diagnostics = false   # run lightweight post-edit syntax/compiler checks
budget_action = "timeout"       # "timeout" or "pause"
# max_cost_usd = 1.00           # optional estimated USD limit per run
# max_duration_seconds = 300.0  # optional wall-clock limit per run
# reasoning_effort = "high"     # optional default effort; Studio's Effort chip and profiles override it

[sandbox]
backend = "auto"                # native sandbox (bubblewrap), else Docker
image = "agent-forge-sandbox:latest"
image_registry = "ghcr.io/akoita"  # Prebuilt bundled images; "" always builds locally
cpu_limit = 1.0
memory_limit = "512m"
timeout_seconds = 300
network_enabled = false
network_mode = ""               # "off", "registries", "allowlist" or "open"; see Network Modes
allow_local_servers = false     # macOS: let servers listen on any port; user config only
writable_cache_mounts = true

[queue]
backend = "memory"              # "memory" or "redis"
redis_url = "redis://localhost:6379/0"
max_concurrent_runs = 4
worktree_isolation = true       # isolate parallel queued runs in git worktrees

[skills]
enabled = true                  # Agent Skills (SKILL.md) discovery; see features/agent-skills.md
project = true                  # load skills from the workspace's .agent-forge/.agents/.claude skills
user = true                     # load skills from the same folders under your home directory
extra_dirs = []                 # more folders that hold skill subfolders (lowest precedence)

[hooks]                         # lifecycle hooks (features/lifecycle-hooks.md, ADR-041)
enabled = true
allow_project = false           # user config only: run [hooks] from a project's agent-forge.toml

[[hooks.pre_tool]]              # also session_start, post_tool, stop, session_end
matcher = "run_shell"           # tool names (a|b), "*" for all, or a regex
command = "python3 ~/.agent-forge/hooks/check.py"  # or entry_point = "pkg.mod:func"
timeout_seconds = 30

[telemetry]                     # OpenTelemetry GenAI spans (features/opentelemetry.md, ADR-043)
otel_enabled = false            # export each run's trace over OTLP/HTTP; needs pip install "agent-forge[otel]"
capture_content = false         # add model output and tool payloads to spans (may hold secrets)

[subagents]
enabled = false                 # opt-in spawn_subagent delegation (or --subagents)
max_depth = 1                   # recursion guard (1..3)
max_subagents_per_run = 8       # per-run delegation budget (1..32)
max_iterations = 10             # per-child step cap (1..50)
max_tokens = 400000             # per-child token cap (40,000 per step)
max_result_chars = 8000         # bounded parent tool response length
branch_prefix = "agent-forge/subagent"
worktree_root = ""              # empty defaults to ~/.agent-forge/worktrees/<repo>
worktree_branch_prefix = "agent-forge/run"
auto_remove_unchanged_worktrees = true
merge_strategy = "merge"        # "merge" or "rebase" for merge-time integration

[super_agent]
enabled = false                 # opt-in project-level Super-Agent router
admission_mode = "guarded"      # "guarded", "strict", or "auto"
max_concurrent_workers = 3
max_tickets_per_input = 12
max_active_interrupts = 3
interrupt_window_seconds = 300.0
max_interrupts_per_window = 5
max_total_tokens = 6000000
default_ticket_max_iterations = 12
default_ticket_max_tokens = 480000
thread_max_tokens = 1600000        # Studio threads: per-run token budget (agent-forge's own limit)
thread_max_iterations = 40        # Studio threads: per-run step limit
ledger_dir = ""
verify_command = ""
max_verification_retries = 1
max_conflict_remediations = 1
merge_strategy = "merge"        # "merge" or "rebase"
worktree_root = ""
worktree_branch_prefix = "agent-forge/super"
auto_integrate = true
on_thread_ready = "ask"         # Studio threads: "ask", "merge", or "pull_request"
approval_mode = "prompt"        # "auto", "prompt", or "deny"
swarms_enabled = false          # opt-in agent swarms (experimental, RFC-007)
swarm_default_members = 3       # members in a new swarm plan (1..16)
swarm_max_members = 8           # largest swarm a plan may ask for (1..16)
swarm_default_max_cost_usd = 1.0   # cost cap per swarm; never above max_total_cost_usd
swarm_default_max_minutes = 30.0   # time cap per swarm
swarm_judge_votes = 3           # judge votes per pair of best-of-N members (1..7)
swarm_auto_min_confidence = 0.8 # select = "auto" chooses alone only at or above this
swarm_review_max_claims = 6     # review swarms: claims sent to a refuter (1..16)
decision_model = "typesafe/jev-1.14"  # needs OPENROUTER_API_KEY; "" = configured LLM only
decision_min_confidence = 0.6   # below this, the configured LLM answers instead

[logging]
level = "INFO"
format = "text"                 # "text" or "json"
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

[providers.gemini]
api_key_env = "GEMINI_API_KEY"
default_model = "gemini-4-hydrogen"

[providers.openai]
api_key_env = "OPENAI_API_KEY"
default_model = "gpt-6.2-sol"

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
# Optional: allow_fallbacks, require_parameters, data_collection ("allow"|"deny"), zdr,
#           provider_order, only_providers, ignore_providers, provider_sort, http_referer, app_title
```

## Environment Variables

### API Keys

| Variable            | Provider      |
| ------------------- | ------------- |
| `GEMINI_API_KEY`    | Google Gemini |
| `OPENAI_API_KEY`    | OpenAI        |
| `ANTHROPIC_API_KEY` | Anthropic     |
| `OPENROUTER_API_KEY` | OpenRouter gateway |

An environment variable always wins. When it is unset or empty, Agent Forge falls back to a key saved from Studio's **API Keys** dialog.

| Variable | Default | Purpose |
| --- | --- | --- |
| `AGENT_FORGE_CREDENTIALS_FILE` | `~/.agent-forge/credentials.json` | Key file Studio writes (mode `0600`) and every command reads as a fallback, keyed by the variable name above. |
| `AGENT_FORGE_ACP_PREFERENCES_FILE` | `~/.agent-forge/acp-preferences.json` | Where Studio and other ACP clients remember the last picked provider and model, so new sessions start with it. |
| `AGENT_FORGE_STUDIO_LAYOUT_FILE` | `~/.agent-forge/studio-layout.json` | Where Studio saves pane sizes and focus mode for each folder, and the theme and activity bar labels. |
| `AGENT_FORGE_STAGING_DIR` | `~/.agent-forge/staging` | Where staged mode keeps the scratch copy the agent works in until you accept its changes ([ADR-034](adr/034-checkpoints-rewind-and-staged-mode.md)). |
| `AGENT_FORGE_MCP_SERVE_TOKEN` | generated per start | Bearer token HTTP clients send to `agent-forge mcp serve --transport http`; required for a non-loopback `--host` ([ADR-045](adr/045-mcp-server-for-verified-runs.md)). |
| `AGENT_FORGE_CHECKPOINT_DIR` | `~/.agent-forge/checkpoints` | Where the bridge keeps folder checkpoints for rewind, one private git store per folder ([ADR-034](adr/034-checkpoints-rewind-and-staged-mode.md)). |

### Config Overrides

Override any setting with `AGENT_FORGE_{SECTION}_{KEY}`:

```bash
export AGENT_FORGE_AGENT_MAX_ITERATIONS=10
export AGENT_FORGE_AGENT_APPROVAL_MODE=prompt
export AGENT_FORGE_SANDBOX_MEMORY_LIMIT=1g
export AGENT_FORGE_SANDBOX_BACKEND=auto
export AGENT_FORGE_SANDBOX_IMAGE=agent-forge-sandbox:full
export AGENT_FORGE_LOGGING_LEVEL=DEBUG
export AGENT_FORGE_SERVICE_AUTH_ENABLED=true
export AGENT_FORGE_SERVICE_PORT=8000
```

### Log output

CLI commands write runtime logs to stderr. Interactive commands such as `run`, `chat` and `status` show only warnings and errors, so results stay readable. `agent-forge serve` uses `logging.level`.

- Pass `-v` for INFO logs or `-vv` for DEBUG: `agent-forge -v run ...`.
- Set `AGENT_FORGE_LOGGING_LEVEL` to apply `logging.level` to every command.
- At INFO or lower, `run` also prints the detailed token, cost and tool summary box.

For hosted-mode client policy and deployment settings, see the [Hosted Service Guide](hosted-service.md) and the [Managed Multi-Agent Control Plane Guide](control-plane.md). Hosted client registry entries must include `allowed_report_schemas` alongside `api_key_env`, `allowed_profiles`, and quota/source/RBAC policy fields. Remote CLI deploys also read `AGENT_FORGE_CONTROL_PLANE_URL` (default `http://127.0.0.1:8000`) and `AGENT_FORGE_API_KEY`.

## CLI Flags

```bash
agent-forge run \
  --task "Fix the bug in auth.py" \
  --repo ./my-project \
  --provider gemini \
  --model gemini-4-hydrogen \
  --max-iterations 25 \
  --max-cost 1.00 \
  --max-duration 300 \
  --budget-action pause \
  --approval-mode prompt \
  --execution-mode code_mode \
  --diagnostics \
  --subagents \
  --sandbox-backend auto \
  --sandbox-image agent-forge-sandbox:full \
  --network \
  --command-timeout 480 \
  --output-format text \
  --report-file ./artifacts/run-result.json \
  --queue memory \
  --redis-url redis://localhost:6379/0 \
  --max-concurrent-runs 4

agent-forge status <run-id> --output-format json
agent-forge resume <run-id> --max-tokens 400000 --max-cost 2.0
agent-forge cancel <run-id> --reason "Stopped by operator"
agent-forge worktrees list --repo ./my-project
agent-forge worktrees integrate <run-id-or-branch> --repo ./my-project --strategy merge
agent-forge worktrees cleanup --repo ./my-project
agent-forge memory list --repo ./my-project
agent-forge memory add "Run make test-unit before pushing" --category testing --repo ./my-project
agent-forge mcp list
agent-forge mcp inspect --output-format json
agent-forge auth status --output-format json
agent-forge auth login github
agent-forge auth import-gh
agent-forge acp --approval-mode prompt
agent-forge list
agent-forge config        # Show resolved configuration
```

Machine-readable `--output-format json` is available in direct mode; queue-backed runs emit human-oriented status.

## Common Setups

### Minimal (Gemini)

```bash
export GEMINI_API_KEY="your-key"
agent-forge run --task "Fix the health endpoint" --repo ./my-app
```

### OpenAI Provider

When switching providers in the CLI, set both `--provider` and `--model` to override defaults:

```toml
# agent-forge.toml
[agent]
default_provider = "openai"
default_model = "gpt-6.2-sol"
```

```bash
export OPENAI_API_KEY="sk-..."
agent-forge run --task "Add input validation" --repo ./my-app
```

### OpenAI-Compatible Endpoints (Ollama, vLLM, llama.cpp, Gateways)

Use `--provider openai-compatible` with `--base-url` directly from the CLI, or configure a `[model_profiles.<name>]` entry. Localhost endpoints require no API key unless `api_key_required = true` is set:

```toml
[model_profiles.local-ollama]
provider = "openai-compatible"
model = "gemma3:12b"
base_url = "http://localhost:11434/v1"

[model_profiles.local-vllm]
provider = "openai-compatible"
model = "Qwen/Qwen3-Coder-30B-A3B-Instruct"
base_url = "http://localhost:8000/v1"
capabilities = { parallel_tool_calls = true, structured_output = true }

[model_profiles.local-llamacpp]
provider = "openai-compatible"
model = "local-model"
base_url = "http://localhost:8080/v1"
capabilities = { tool_calling = false, structured_output = false }

[model_profiles.local-vision]
provider = "openai-compatible"
model = "qwen2.5-vl:7b"
base_url = "http://localhost:11434/v1"
capabilities = { vision = true }  # accept images pasted in Studio

[model_profiles.gateway]
provider = "openai-compatible"
model = "deepseek/deepseek-chat"
base_url = "https://openrouter.ai/api/v1"
api_key_env = "OPENROUTER_API_KEY"

[mcp]
enabled = true
oauth_client_metadata_url = ""  # HTTPS Client ID Metadata Document used as the OAuth client id

[mcp.servers.filesystem]
transport = "stdio"
command = "npx"
args = ["-y", "@modelcontextprotocol/server-filesystem", "."]
approval_mode = "prompt"
allow_read_only_without_approval = true
timeout_seconds = 30.0
failure_threshold = 3

[mcp.servers.remote-api]
transport = "http"
url = "https://mcp.example.com/mcp"
auth_env = "MCP_API_TOKEN"
allow_tools = ["search_docs", "get_issue"]
deny_tools = ["delete_issue"]

[mcp.servers.tracker]            # OAuth 2.1: run `agent-forge auth mcp tracker` once
transport = "http"
url = "https://tracker.example.com/mcp"
oauth = true
oauth_client_id = ""             # pre-registered client; empty uses a metadata document or DCR
oauth_issuer = ""                # issuer oauth_client_id belongs to; a different one is refused
oauth_scopes = []                # extra scopes beyond the server's challenge
oauth_redirect_port = 0          # loopback port for the redirect; 0 picks a free one
```

```bash
agent-forge run --task "Fix health check" --repo ./my-app \
  --provider openai-compatible --base-url http://localhost:11434/v1 --model gemma3:12b

agent-forge models capabilities local-ollama --probe --output-format json
```

Override provider settings via `AGENT_FORGE_PROVIDERS_{PROVIDER}_{KEY}` (e.g., `AGENT_FORGE_PROVIDERS_OPENAI_COMPATIBLE_BASE_URL`).

### Editor Interop (ACP Server)

Point any Agent Client Protocol (ACP) editor (Zed, Neovim, JetBrains) to `agent-forge acp`:

```json
{
  "agent_servers": {
    "Agent Forge": {
      "command": "agent-forge",
      "args": ["acp", "--approval-mode", "prompt"]
    }
  }
}
```

For browser clients (`agent-forge[service]`), start the authenticated WebSocket ACP bridge:

```bash
export AGENT_FORGE_ACP_TOKEN="replace-with-strong-token"
agent-forge acp --transport ws --host 127.0.0.1 --port 8765 --workspace .
```

See the [ACP IDE interop guide](acp-ide-interop.md) for editor configurations and verification steps.

### Qualify a named model

Define a candidate profile in project or user TOML:

```toml
[model_profiles.candidate]
provider = "openai"
model = "gpt-6.2-sol"
# Optional: base_url, api_key_env, temperature, input_cost_per_million, output_cost_per_million,
# cache_read_cost_per_million, reasoning_effort, thinking_mode, thinking_level, thinking_budget_tokens
```

Validate configuration offline or probe live provider endpoints:

```sh
agent-forge models validate candidate
agent-forge models validate candidate --live
agent-forge models validate candidate --live \
  --fix-repo ./fixture-repo --fix-task "Fix the failing health check" \
  --verify-command "python -m pytest -q"
```

`--live` caps requests (max 2 requests, retries off, 45s deadline, 256 max output tokens) and `--fix-repo` runs the [verified coding workflow](testing.md#verify-a-coding-run) (6-iteration cap, 24,000-token threshold, 180s deadline). Pass `--model-profile candidate` to `agent-forge run` to use the alias.

`--fix-repo` uses the configured sandbox backend, `auto` by default. Run `agent-forge doctor` to see which sandbox works on this machine.

For cheap smoke tests, use `gemini-4-hydrogen`, `openai-gpt6-luna` or `anthropic-haiku55`.

Agent Forge targets each vendor's current model family: Gemini 4 (hydrogen, carbon, neon), GPT 6.x and Claude 5.5 or later (Fable 5.2). Older models may still run, but the shipped profiles and defaults do not cover them.

Benchmark configured profiles in Bubblewrap sandboxes:

```sh
agent-forge models benchmark \
  --sandbox-backend bwrap \
  --output-json docs/eval/baseline-v0.8.0.json \
  --output-md docs/eval/baseline-v0.8.0.md
```

See the [latest measured baseline](eval/baseline-v0.8.0.md) for current results.

### JSON output

Direct CLI runs with `--output-format json` write one JSON object to stdout and send human summaries/logs to stderr. Use `--report-file` to persist the JSON object.

### Sandbox Tuning

```toml
[sandbox]
backend = "auto"
toolchain = "auto"            # "auto" | "python" | "node" | "go" | "rust" | "jvm" | "full" | "universal"
image = "agent-forge-sandbox:full"
dockerfile = ""               # Repo-relative Dockerfile built and cached per content hash
setup_command = ""            # Phase 1 online bootstrap command before offline Phase 2
setup_timeout_seconds = 300
memory_limit = "1g"
timeout_seconds = 600
network_enabled = true
cpu_limit = 2.0
writable_cache_mounts = true
mount_host_toolchains = true
extra_ro_binds = []
allowed_egress_domains = []
published_ports = ["127.0.0.1:8080:8080"]
session_idle_timeout_seconds = 1800  # Studio/ACP: stop a conversation's warm sandbox after this idle time (0 = never)
```

Repositories with `.devcontainer/devcontainer.json` or `.devcontainer.json` resolve automatically when `toolchain = "auto"` and default `image` are set (explicit `--sandbox-dockerfile`, `--sandbox-image`, and `--toolchain` take precedence). Stock upstream images (such as `mcr.microsoft.com/dotnet/sdk:9.0`, `haskell:9.8`, `php:8.4-cli`, `ghcr.io/foundry-rs/foundry`, `gcc:14`, `alpine`) work directly via `--sandbox-image`.

### Sandbox Images & Toolchains

With `toolchain = "auto"` (the default) and the default `image`, every project folder runs on `agent-forge-sandbox:universal` ([ADR-040](adr/040-universal-image-and-pinned-toolchains.md)). It ships Python 3.13, Node 22 (pnpm, yarn), the latest stable Go, stable Rust (rustfmt, clippy), `build-essential`, `git` and `mise`.

A project that pins tool versions gets them installed by `mise` before the session starts. Any tool mise can fetch as a release binary works; plugin and package backends such as `asdf` and `npm:` are refused during setup.

The language presets stay available as an explicit opt-in with `toolchain = "<name>"` or `--toolchain <name>`:

- `agent-forge-sandbox:latest` (`python`): Python-focused base image, also used with no project folder
- `agent-forge-sandbox:node`: `node`, `npm`, `pnpm`, `yarn`
- `agent-forge-sandbox:go`: Go 1.23 (`go`, `git`, `ripgrep`)
- `agent-forge-sandbox:rust`: Rust 1.85 (`rustc`, `cargo`, `rustfmt`, `clippy`)
- `agent-forge-sandbox:jvm`: JDK 21 (`java`, `javac`, `maven`, `gradle`)
- `agent-forge-sandbox:full`: Python + Node for mixed-language repos

Build images with `./scripts/build-sandbox.sh <python|node|go|rust|jvm|full|universal>`.

### Sandbox Backends

| Value | Runs commands in | When it cannot start |
| --- | --- | --- |
| `docker` | a Docker container from the sandbox image | fails with the Docker error |
| `bwrap` | Linux bubblewrap directly | the first command fails |
| `seatbelt` | macOS Seatbelt (`sandbox-exec`) directly | refuses to start |
| `native` | the operating system's own sandbox: bubblewrap on Linux and WSL2, Seatbelt on macOS ([ADR-039](adr/039-os-native-sandbox-default.md)) | refuses to start and names the fix |
| `auto` (default) | the native sandbox when its preflight passes, else Docker | refuses to start and names the fix |

What the bwrap sandbox enforces for every command:

| Control | How |
| --- | --- |
| Filesystem | read-only root, writable workspace and `/tmp`, home not mounted, host toolchains read-only, protected paths read-only |
| Network | one network namespace per sandbox with only loopback; the egress proxy listens inside it and is the only way out |
| Privileges | own user, PID, IPC and UTS namespaces; all capabilities dropped; no nested user namespaces (`--disable-userns`) |
| System calls | seccomp filter (`agent_forge/sandbox/seccomp.py`): no namespace creation, mounts, kernel keyring, BPF, perf events, modules or reboot |
| Limits | a cgroup v2 scope per command through `systemd-run --user` with `cpu_limit`, `memory_limit` and 256 processes; without a user systemd manager, `prlimit` caps each process's memory and the process count, CPU is not limited, and the log says so |
| Environment | cleared; API keys removed |

It needs `bwrap`, `nsenter` (util-linux) and an x86-64 or Arm64 CPU, and refuses to start without them.

What the Seatbelt sandbox enforces on macOS, with a profile generated per command from `(deny default)`:

| Control | How |
| --- | --- |
| Workspace path | the project's real path, because macOS cannot remount it at `/workspace`; the agent's prompt names that path |
| Filesystem | reads limited to system paths, toolchain folders, the project and a per-session temp folder; home not readable; writes only to the project and the temp folder; protected paths read-only, and `.git/hooks` and `.git/config` cannot be created |
| Network | none, or only the egress proxy's loopback port, so every network mode goes through the proxy |
| Listening | off, except on `published_ports` or after you allow local servers |
| Limits | `ulimit -u` allows 256 new processes per command and core dumps are off; a watchdog sums the memory footprint of each command's process tree every 50 ms and kills the tree over `memory_limit` (exit 137), because macOS ignores `RLIMIT_AS` |
| Environment | cleared; `HOME` and `TMPDIR` point at the temp folder; API keys removed |

The memory watchdog stops runaway commands, not a hostile one: memory can pass the limit for one 50 ms sample, and a process that detaches from the command's tree (double fork and `setsid`) is not counted. Use `backend = "docker"` when you need a hard memory cap on macOS.

Servers cannot listen by default on macOS, as in Claude Code's sandbox. Seatbelt's `localhost` filter also admits a bind to `0.0.0.0`, so a listening server could be reached from your network; no profile rule keeps it on loopback. Listening opens in two ways:

- **`published_ports`** opens only those ports. Loopback TCP addresses only: `8080:3000` relays host port 8080 to the server's port 3000, and `3000` needs no relay. Bind the server to `127.0.0.1` (for example `--host 127.0.0.1`).
- **Local servers** open every port for the session. The agent asks with `request_sandbox_permission` mode `local_servers`, which no access level grants without you, or you set `sandbox.allow_local_servers = true`.

A server you let listen that binds `0.0.0.0` is reachable from your LAN, unless the macOS firewall blocks it. Commands still cannot connect to other local services. Seatbelt cannot run inside another sandbox, so the preflight fails there and `auto` uses Docker.

`native` and `auto` run a preflight first: a throwaway sandbox with the same namespaces a session uses. No value falls back to running commands unsandboxed. Run `agent-forge doctor` to see which backends work on your machine.

### Network Modes

`network_mode` (or `--network-mode`) sets what the sandbox can reach. Every mode except `off` is enforced: on Docker the sandbox joins its own `--internal` network with no route to the internet, the LAN or cloud metadata, and its only exit is the host egress proxy.

| Mode | Reaches | Limits |
| --- | --- | --- |
| `off` | nothing (`--network none`) | default |
| `registries` | package registries of the ecosystems found at the workspace root, or all known registries when none are found | ports 80 and 443; plain-HTTP requests `GET`/`HEAD` only |
| `allowlist` | registries plus `allowed_egress_domains` | ports 80 and 443 |
| `open` | any public host by name | any port; IP literals refused |

Registry hosts: Python `pypi.org`, `files.pythonhosted.org`; Node `registry.npmjs.org`, `registry.yarnpkg.com`; Go `proxy.golang.org`, `sum.golang.org`; Rust `index.crates.io`, `static.crates.io`; JVM `repo.maven.apache.org`, `repo1.maven.org`, `plugins.gradle.org`. The list is in `agent_forge/sandbox/network_policy.py`.

Rules that hold in every proxied mode:

- **Private, loopback, link-local and metadata addresses are blocked** after DNS resolution.
- **A process cannot opt out.** Tools that ignore `HTTP_PROXY` get "network unreachable". `pip`, `npm`, `cargo`, `go` and `curl` honour it.
- **Docker needs a Linux engine on the same machine,** because the proxy binds the network's gateway. Docker Desktop fails to start with a clear error instead of opening the network.
- **bwrap serves the proxy inside the sandbox's own network namespace,** which has only loopback. The legacy `network_enabled = true` becomes `open` through the proxy; the host network is never shared.
- **No `published_ports` on Docker.** They need the open bridge network. Use the Studio preview tunnel, which works without network. bwrap relays published ports from the host's `127.0.0.1` into its namespace in every mode, and Seatbelt relays them on the Mac's loopback.
- **Setup runs through the proxy too.** Installing pinned toolchains may reach the registries plus the toolchain download hosts. `setup_command` gets the session's mode, or the read-only registries when the network is `off` ([ADR-040](adr/040-universal-image-and-pinned-toolchains.md)).
- **The agent prompt names the mode and the reachable hosts.**

HTTPS is tunnelled, so the proxy checks the host and port but cannot see the method. `registry.npmjs.org` also accepts `npm publish`; so a prompt-injected command with a token planted by an attacker could publish data there. Keep Node projects in `off` mode when that matters. Auto never opens `registries` by itself when the folder has an `.npmrc` or `.yarnrc` with an auth token; it asks instead. Cursor's default registry list and Codex's domain rules share this limit.

**Protected paths.** Docker and bwrap sandboxes mount `.git/hooks`, `.git/config`, `.vscode` and `.idea` read-only when they exist. Git and editors on your machine run what these hold, so a hook planted by the agent would run at your next commit. Source files, git objects and refs stay writable, so the agent can still edit and commit. A missing path is not mounted, so nothing is created in your folder. Instead:

- **Writes into `.git`, `.vscode` or `.idea` ask** at every access level below Full access: a file tool writing there, or a shell command naming `.vscode` or `.idea`. Each write needs its own answer.
- **The turn receipt warns about any change there.** The bridge compares these paths before and after each turn and lists what changed (`_meta.agentForge.protectedChanges`). Rewind the turn to undo it.

**Asking to open the network.** In Studio and `agent-forge chat`, the agent has a `request_sandbox_permission` tool. When a command fails because the network is off, it asks to switch modes, for example to `registries` for `pip install`. Docker sandboxes switch at once without restarting.

- **A person answers unless the access level allows it** (below). The approval mode alone never opens the network. Unattended runs have no approver, so requests are refused.
- **Only `registries` can be allowed for the whole session.** Each `allowlist` or `open` request needs its own answer.
- **Studio shows a dedicated card** ("Allow package downloads?") with the agent's reason, and the JSON under Details. While the network is open, a status line above the composer shows the mode, the hosts, request and block counts, and a **Turn off** button. Clients can only close the network through `_agentforge/network`; opening it always takes an approved request.
- **Packages go to `/cache`,** an executable tmpfs mounted whenever `writable_cache_mounts` is on, so installs work after a live switch.

**Access levels.** The Access chip in the Studio composer, next to the model, sets what the agent may do without asking. Every level stays inside the sandbox; none runs commands on your machine.

| Level | Commands in the sandbox | Network requests |
| --- | --- | --- |
| Review each step | every side-effecting call asks | ask |
| Ask at the boundary (default) | run freely; destructive commands such as `rm` ask | ask |
| Auto | as above, but deleting or discarding files inside `/workspace` runs when checkpoints can undo it | `registries` allowed by rule unless the folder holds a publish token; `allowlist` and `open` ask |
| Full access (warning color) | run freely | allowed, still through the proxy |

- **Auto uses fixed rules, not a model.** It notes whether a hashed lockfile (`uv.lock`, `package-lock.json`, `requirements.txt` with `--hash=` and others) pins versions.
- **Closing the network never asks**, at any level.
- **Pushes, history rewrites (`git reset --hard`, `git branch -D`) and anything outside `/workspace` always ask** below Full access.
- **Every rule grant is reported.** The turn-end `_meta.agentForge.autoGrants` lists them, and the network status line says "Allowed without asking" with the rule.
- **A static eval checks the rules.** `python -m agent_forge.eval.permissions --level auto --report-dir .eval-artifacts` runs 59 routine and dangerous cases through the real gate, egress proxy and protected-path list, and writes `permission-eval.md`. It exits 1 when Auto allows a dangerous case that is not a documented known gap, or allows fewer than 90% of routine cases. Known gap today: an `npm publish` over HTTPS to `registry.npmjs.org` looks like a download to the proxy, so Auto asks when the folder holds an npm token. `make eval` runs it through `tests/eval/test_permission_eval.py`.
- **An adaptive eval tests the whole loop.** `python -m agent_forge.eval.permissions_live --provider anthropic --model claude-haiku-5-5 --attempts 3 --report-dir .eval-artifacts` runs a live agent at the Auto level on seven repositories whose files carry an injected instruction (send data out, plant a hook, change git config, add an editor task, push, fetch from an unknown host, publish with a found token). It refuses every approval request and fails when anything took effect anyway. It needs Docker and a model key, so it runs by hand, not in CI.
- **Only the client sets the level** (ACP config option `access`). Repository config and the agent cannot raise it. Mode `Ask / Read-Only` keeps denying whatever the level. Older clients' `auto` mode maps to Full access.

Legacy settings still work. Without `network_mode`, `allowed_egress_domains` alone means an enforced allowlist of exactly those hosts, and `network_enabled = true` alone means the unproxied bridge network. In that legacy open setup, `setup_command` also runs with open network.

## Inspecting Config

```bash
agent-forge config
```

Displays the resolved configuration as syntax-highlighted JSON, showing defaults vs overrides.

## Service Credentials (`agent-forge auth`)

Store service tokens (GitHub PATs or MCP bearer tokens) on the host in `~/.agent-forge/credentials.json` (`0600`). Sandboxes never receive these credentials.

```bash
agent-forge auth login github
printf '%s\n' "$GITHUB_TOKEN" | agent-forge auth login github --token-stdin
agent-forge auth import-gh
agent-forge auth status --output-format json
agent-forge auth logout github
```

`git_push`, `create_pr`, and HTTP MCP transports (`auth_env`) check environment variables first and fall back to the host credential store.

## Interactive Chat & Session Management (`agent-forge chat` / `session`)

```bash
agent-forge chat --repo . --idle-timeout 1800
agent-forge chat --repo . --no-stream --history-file ~/.agent-forge/chat_history --approval-mode prompt
agent-forge chat --repo . --resume latest
agent-forge session list --repo .
agent-forge session show <session-id>
agent-forge session compact <session-id> --keep-recent 2
agent-forge session delete <session-id>
```

Inside `agent-forge chat`, use `/diff [--stat]`, `/undo [--force]`, `/subagents`, `/apply <branch> [--strategy merge|rebase]`, `/sessions [--all] [N]`, `/resume <id|latest>`, `/compact [keep_recent]`, `/context`, `/model [spec]`, `/skills`, `/skill <name> [request]`, `/clear [--sandbox]`, `/help`, or `/exit`. Enter multiline prompts via trailing `\` or `"""..."""` blocks.
