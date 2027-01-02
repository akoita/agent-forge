# Configuration

> Complete reference for all configuration options.

## Precedence Order

Configuration is resolved in layers (highest priority first):

1. **CLI flags** — `--max-iterations 10`
2. **Environment variables** — `AGENT_FORGE_AGENT_MAX_ITERATIONS=10`
3. **Project config** — `./agent-forge.toml` in your repo root
4. **User config** — `~/.agent-forge/config.toml`
5. **Built-in defaults** — Pydantic model defaults

## What a project file cannot set

A repository's own `agent-forge.toml` is read from a folder you may have just cloned, so it cannot set keys that reach past the sandbox. Agent Forge drops them and logs a warning that names each one.

| Section | Keys a project file cannot set |
| --- | --- |
| `providers.*`, `model_profiles.*` | `base_url`, `api_key_env`, `api_key_required` (and `http_referer` for providers) |
| `mcp` | the whole section: stdio servers run on your machine |
| `sandbox` | `backend`, `runtime`, `launcher`, `image_registry`, `extra_ro_binds`, `network_enabled`, `network_mode`, `allowed_egress_domains`, `published_ports`, `allow_local_servers`, `remote_*` |
| `agent` | `approval_mode`, `system_prompt_path` |
| `web` | `search_provider`, `search_url`, `search_api_key_env` |
| `logging`, `queue`, `super_agent`, `skills`, `service` | `log_file`; `backend`, `redis_url`, `worktree_root`; `approval_mode`, `ledger_dir`, `worktree_root`; `extra_dirs`; `host`, `root_dir`, `auth_enabled`, `clients_path`, `allow_local_path_sources` |
| `verify` | `allow_check_changes`, `compare_original_tests` |
| `plugins` | the whole section: plugin servers and hooks run on your machine |
| `security` | the whole section |
| `multiplayer` | the whole section: it decides who else reaches your Studio |
| `evidence` | the whole section: it chooses the key that signs your run reports |

A value equal to the one your user config or the defaults already give is dropped without a warning. Hooks keep their own opt-in, `hooks.allow_project`.

To trust a folder you control, list it in your user config or the environment:

```toml
# ~/.agent-forge/config.toml
[security]
trusted_projects = ["~/code/my-service"]
```

```bash
export AGENT_FORGE_SECURITY_TRUSTED_PROJECTS="$HOME/code/my-service"
```

### Protect more paths

Agent Forge asks before it keeps new files in `.vscode`, `.idea` or the Git hooks, because programs on your computer run what these hold. Add the paths your own tools run, relative to a project's top folder:

```toml
# ~/.agent-forge/config.toml
[security]
protected_paths = [".envrc", ".husky"]
```

The list adds to the built-in one and cannot shorten it. Only your user config or the environment can set it; a project's own file is ignored. Patterns, absolute paths and `..` are refused. What happens to such files: [protected paths](configuration-recipes.md#protected-paths).

## Config File Format

Both project and user configs use TOML.

When no layer sets `default_provider` or `default_model`, Agent Forge picks the model from the keys you have: Gemini (`gemini-helium`) when `GEMINI_API_KEY` is set, otherwise `claude-haiku-5-5`, `gpt-6-luna` or OpenRouter's default, in that order, for the first key it finds. A key saved in Studio counts too. Set either field, or pass `--provider` or `--model`, to choose yourself. A provider chosen without a model gets its own: the same economy model, or its `default_model`. `agent-forge doctor` prints the result.

### Agent, sandbox and queue

```toml
[agent]
max_iterations = 25
max_tokens_per_run = 1000000   # every model call counts, cached input at a tenth; 40,000 per step
max_output_tokens = 32000       # output cap per model call, thinking included; a cut-off reply is redone once at 64,000
resume_cut_off_replies = true   # Claude: continue a cut-off reply where it stopped instead; false redoes it
name_sessions = true            # Studio and chat: name each session with one short request to the provider's cheapest configured model
default_provider = "gemini"
default_model = "gemini-helium"
temperature = 0.0               # not sent to models that reject it: Claude 5+, GPT-5+ and o-series
system_prompt_path = ""
approval_mode = "auto"          # "auto", "prompt", or "deny"
execution_mode = "tool_calling" # "tool_calling" or opt-in "code_mode"
post_edit_diagnostics = false   # run lightweight post-edit syntax/compiler checks
budget_action = "timeout"       # "timeout" or "pause"
# max_cost_usd = 1.00           # optional estimated USD limit per run
# max_duration_seconds = 300.0  # optional wall-clock limit per run
# reasoning_effort = "high"     # optional default effort; Studio's Effort chip and profiles override it
# refusal_fallback = "claude-opus-5-6"  # optional: retry once on this model of the same provider when the model declines a request
# thinking_mode = "disabled"    # Claude sends the off form it accepts: between_tools on Sonnet 5.5, none on Sonnet 5.6, Opus 5.5+ and Fable
context_reset_tokens = 0        # >0: restart from a handoff file past this many context tokens (long runs)
done_condition_file = ""        # repo file fixed before work starts; its "check:" line must pass
judge_enabled = false           # independent read-only judge must accept the work before completion
judge_model = ""                # empty uses the run's model
judge_max_iterations = 8        # judge step cap (1..50)

[sandbox]
backend = "auto"                # native sandbox (bubblewrap), else Docker
image = "agent-forge-sandbox:latest"
runtime = ""                    # "runsc" runs Docker sandboxes under gVisor; see features/gvisor-runtime.md
launcher = "bwrap"              # "forge": start Linux OS sandbox commands with forge-sandbox (experimental); see features/forge-sandbox.md
# backend = "remote"            # microVM from a provider; see features/remote-sandbox.md
remote_provider = ""            # "e2b" with backend = "remote"
remote_template = ""            # provider template; "" uses its default
remote_lifetime_seconds = 3600  # the provider deletes the machine after this long
remote_options = {}             # provider settings, e.g. { domain = "..." } for E2B; never secrets
image_registry = "ghcr.io/akoita"  # Prebuilt bundled images; "" always builds locally
image_signature = "auto"        # "require": use pulled images only when cosign verifies CI's signature; "off" skips
cpu_limit = "auto"              # half of this computer's CPUs, at least one; or a number such as 4
memory_limit = "2g"                # JVM, Gradle and large Node builds need more than 512m
timeout_seconds = 300           # longest one command may run
check_timeout_seconds = 1800    # longest the check of finished work, or one command of a Super-Agent thread, may run
network_enabled = false
network_mode = ""               # "off", "registries", "allowlist" or "open"; see Network Modes
allow_local_servers = false     # macOS: let servers listen on any port; user config only
writable_cache_mounts = true    # package cache of the native Linux sandbox; a Docker sandbox always has one
# allowed_egress_domains = ["docs.python.org"]  # also the only hosts web tools may reach

[web]                           # web_fetch / web_search: profiles with the "web" capability, and Studio's Super-Agent at Full access
search_provider = ""            # "", "brave", "searxng", "duckduckgo" (no key) or "none"; "" = duckduckgo for the Super-Agent, off for allowlisted runs
search_url = ""                 # SearXNG base URL, or a Brave or DuckDuckGo endpoint override
search_api_key_env = "BRAVE_SEARCH_API_KEY"  # variable that holds the search key
max_fetch_bytes = 1000000       # larger responses are cut
timeout_seconds = 20.0

[queue]
backend = "memory"              # "memory" or "redis"
redis_url = "redis://localhost:6379/0"
max_concurrent_runs = 4
worktree_isolation = true       # isolate parallel queued runs in git worktrees
```

### Skills, hooks, plugins and telemetry

```toml
[skills]
enabled = true                  # Agent Skills (SKILL.md) discovery; see features/agent-skills.md
project = true                  # load skills from the workspace's .agent-forge/.agents/.claude skills
user = true                     # load skills from the same folders under your home directory
extra_dirs = []                 # more folders that hold skill subfolders (lowest precedence)

[hooks]                         # lifecycle hooks (features/lifecycle-hooks.md, ADR-041)
enabled = true
allow_project = false           # user config only: run a project's [hooks] and .agent-forge/hooks.json
user_file = true                # read ~/.agent-forge/hooks.json (cross-agent hooks.json format)
files = []                      # more hooks.json files in that format

[connections]                   # services you connected (features/connections.md); user config only
enabled = true

[plugins]                       # plugin packages (features/plugins.md, ADR-051); user config only
enabled = true
user = true                     # load ~/.agent-forge/plugins and ~/.agents/plugins
allow_project = false           # also load .agent-forge/plugins and .agents/plugins in the workspace
paths = []                      # more plugin folders
disabled = []                   # plugin names to leave unloaded

[[hooks.pre_tool]]              # also session_start, post_tool, stop, session_end
matcher = "run_shell"           # tool names (a|b), "*" for all, or a regex
command = "python3 ~/.agent-forge/hooks/check.py"  # or entry_point = "pkg.mod:func"
timeout_seconds = 30

[telemetry]                     # OpenTelemetry GenAI spans (features/opentelemetry.md, ADR-043)
otel_enabled = false            # export each run's trace over OTLP/HTTP; needs pip install "agent-forge[otel]"
capture_content = false         # add model output and tool payloads to spans (may hold secrets)

[evidence]                      # signed run reports (features/signed-evidence.md, ADR-072); user config only
signing = "off"                 # "key" or "keyless"; needs pip install "agent-forge[evidence]"
signing_key = ""                # PEM private key for "key" (agent-forge evidence keygen makes one)
key_password_env = "AGENT_FORGE_EVIDENCE_KEY_PASSWORD"  # variable holding the key's password, if any
keyless_staging = false         # sign against Sigstore's staging instance (tests only)
```

### Subagents and Super-Agent

```toml
[subagents]
enabled = false                 # opt-in, experimental spawn_subagent delegation (or --subagents)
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
planner = "auto"                # "auto" (LLM planner when its provider has a key), "llm", or "heuristic"
planner_provider = ""           # empty uses agent.default_provider
planner_model = ""              # empty uses agent.default_model
max_active_interrupts = 3
interrupt_window_seconds = 300.0
max_interrupts_per_window = 5
max_total_tokens = 6000000
default_ticket_max_iterations = 12
default_ticket_max_tokens = 480000
thread_max_tokens = 1600000        # Studio threads: per-run token budget (agent-forge's own limit)
thread_max_iterations = 40        # Studio threads: per-run step limit
check_remote = true                # ask the branch's remote for newer commits before a thread starts
ledger_dir = ""
verify_command = ""
max_verification_retries = 1
max_conflict_remediations = 1
merge_strategy = "merge"        # "merge" or "rebase"
worktree_root = ""
worktree_branch_prefix = "agent-forge/super"
auto_integrate = true
on_thread_ready = "ask"         # Studio threads: "ask", "merge", or "pull_request"
thread_network = "off"          # Studio threads' sandbox network: "off" or "registries" (package registries only)
approval_mode = "prompt"        # "auto", "prompt", or "deny"
person = ""                      # your login in the per-person queue; empty shows every decision
risk_lanes = false               # route tickets through risk lanes; .agent-forge/lanes.toml or [lanes] in policy.toml turns them on too
intake_label = "agent-forge"    # `agent-forge super intake` reads GitHub issues with this label
incident_label = "incident"     # an intake issue with this label too must bring a test that fails first, and its fix; "" turns it off
github_api_url = "https://api.github.com"  # GitHub REST API root for the issue intake
swarms_enabled = false          # opt-in agent swarms (experimental, RFC-007); Studio's Swarms chip overrides it per folder
swarm_default_members = 3       # members in a new swarm plan (1..16)
swarm_max_members = 8           # largest swarm a plan may ask for (1..16)
swarm_default_max_cost_usd = 1.0   # cost cap per swarm; never above max_total_cost_usd
swarm_default_max_minutes = 30.0   # time cap per swarm
swarm_judge_votes = 3           # judge votes per pair of best-of-N members (1..7)
swarm_auto_min_confidence = 0.8 # select = "auto" chooses alone only at or above this
swarm_review_max_claims = 6     # review swarms: claims sent to a refuter (1..16)
decision_model = "typesafe/jev-1.14"  # needs OPENROUTER_API_KEY; "" = configured LLM only
decision_min_confidence = 0.6   # below this, the configured LLM answers instead
```

### Verified runs

```toml
[verify]                        # see features/check-integrity.md
protected_paths = []            # e.g. ["tests", "conftest.py"]: a run that changes one is not verified
allow_check_changes = false     # let runs change them; user config only
compare_original_tests = false  # recheck with the original versions of edited tests; user config only
test_paths = []                 # what else counts as a test, besides usual names such as tests/ and *_test.*
```

Lists from your user config, the project file, the environment and `--protect-path` are added together.

### Sharing Studio with other people

Off by default. Set it in your user config; a project file cannot. Restart Studio after a change. See [Invite someone to a chat](guide/projects-and-chats.md#invite-someone-to-a-chat).

```toml
# ~/.agent-forge/config.toml
[multiplayer]
enabled = true            # let invited people sign in
viewer_can_stop = true    # a viewer may stop a running turn
behind_tls_proxy = false  # true when an HTTPS proxy or tunnel sits in front of Studio
two_person = []           # approval kinds that need two different people, such as ["git_push"]
```

An approval's kind is the `category` shown under **Rule** on its card and in the turn receipt.

### Logging and hosted service

```toml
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
```

`agent-forge submit` reads the server's address from `AGENT_FORGE_SERVER` (default `http://127.0.0.1:8000`) and your client key from `AGENT_FORGE_LOCAL_CLIENT_KEY`.

`docker-compose.yml` takes these from `.env`, which [`scripts/self-host.sh`](self-hosting.md) writes:

| Variable | Meaning |
| --- | --- |
| `AGENT_FORGE_UID`, `AGENT_FORGE_GID` | The user the service runs as |
| `AGENT_FORGE_DOCKER_GID` | The group that owns the Docker socket |
| `AGENT_FORGE_DATA_DIR` | The data folder, a full path. Default `~/.agent-forge/self-host` |
| `AGENT_FORGE_PORT` | The port on `127.0.0.1`. Default `8000` |

### Providers

```toml
[providers.gemini]
api_key_env = "GEMINI_API_KEY"
default_model = "gemini-helium"

[providers.openai]
api_key_env = "OPENAI_API_KEY"
default_model = "gpt-6.2-sol"

[providers.anthropic]
api_key_env = "ANTHROPIC_API_KEY"
default_model = "claude-sonnet-5-6"
# Models offered in pickers such as Studio's. Empty uses the built-in list:
# gemini-helium, gemini-4-{carbon,neon}, gpt-6.2-sol, gpt-6.2-astra, gpt-6-luna,
# claude-{sonnet,opus}-5-6, claude-haiku-5-5, claude-fable-5-2, deepseek-flash,
# deepseek-v4-pro, kimi-k3.1-pro, mistral-5-nano.
models = []

[providers.deepseek]
api_key_env = "DEEPSEEK_API_KEY"
default_model = "deepseek-flash"

[providers.mistral]
api_key_env = "MISTRAL_API_KEY"
default_model = "mistral-5-nano"

[providers.moonshot]               # Kimi
api_key_env = "MOONSHOT_API_KEY"
default_model = "kimi-k3.1-pro"

[providers.openai-compatible]
base_url = ""
api_key_env = ""
default_model = ""
api_mode = "chat_completions"
api_key_required = false

[providers.openrouter]
base_url = "https://openrouter.ai/api/v1"
api_key_env = "OPENROUTER_API_KEY"
default_model = "anthropic/claude-sonnet-5.6"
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
| `DEEPSEEK_API_KEY` | DeepSeek |
| `MISTRAL_API_KEY` | Mistral AI |
| `MOONSHOT_API_KEY` | Moonshot AI (Kimi) |
| `OPENROUTER_API_KEY` | OpenRouter gateway |
| `BRAVE_SEARCH_API_KEY` | Brave Search for `web_search` (name set by `[web] search_api_key_env`) |
| `E2B_API_KEY` | E2B, for `sandbox.backend = "remote"` with `remote_provider = "e2b"`; stays on the host ([remote sandbox](features/remote-sandbox.md)) |

An environment variable always wins. When it is unset or empty, Agent Forge falls back to a key saved from Studio's **API Keys** dialog.

| Variable | Default | Purpose |
| --- | --- | --- |
| `AGENT_FORGE_CREDENTIALS_FILE` | `~/.agent-forge/credentials.json` | Key file Studio writes (mode `0600`) and every command reads as a fallback, keyed by the variable name above. |
| `AGENT_FORGE_CONNECTIONS_FILE` | `~/.agent-forge/connections.json` | The services you connected, without their tokens ([connections](features/connections.md)). |
| `AGENT_FORGE_ACP_PREFERENCES_FILE` | `~/.agent-forge/acp-preferences.json` | Where Studio, editors and terminal chat remember the last picked provider and model, so new conversations start with it in all of them. |
| `AGENT_FORGE_STUDIO_LAYOUT_FILE` | `~/.agent-forge/studio-layout.json` | Where Studio saves pane sizes and focus mode for each folder, and the theme and the state of the activity bar. `studio-open-projects.json`, the projects Studio opens again after a restart, sits in the same folder. |
| `AGENT_FORGE_STUDIO_CONVERSATIONS_DIR` | `~/.local/share/agent-forge/conversations` | Holds one private folder for each of the [conversations without a project](features/studio-projects.md#conversations-without-a-project). The default follows `XDG_DATA_HOME`. |
| `AGENT_FORGE_PEOPLE_FILE` | `~/.agent-forge/people.json` | Where Agent Forge keeps the people you invited to Studio and the invites nobody used yet, as hashes ([Invite someone to a chat](guide/projects-and-chats.md#invite-someone-to-a-chat)). |
| `AGENT_FORGE_STUDIO_BROWSERS_FILE` | `~/.agent-forge/studio-browsers.json` | Where Studio remembers signed-in browsers, as hashes ([Staying signed in](features/acp-and-studio.md#staying-signed-in)). |
| `AGENT_FORGE_STAGING_DIR` | `~/.agent-forge/staging` | Where staged mode keeps the scratch copy the agent works in until you accept its changes ([ADR-034](adr/034-checkpoints-rewind-and-staged-mode.md)). |
| `AGENT_FORGE_MCP_SERVE_TOKEN` | generated per start | Bearer token HTTP clients send to `agent-forge mcp serve --transport http`; required for a non-loopback `--host` ([ADR-045](adr/045-mcp-server-for-verified-runs.md)). |
| `AGENT_FORGE_ACP_TOKEN` | none | Default bearer token for `agent-forge acp --transport ws` and Studio. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | none | OTLP/HTTP collector for exported spans; other standard `OTEL_EXPORTER_OTLP_*` variables apply too ([OpenTelemetry traces](features/opentelemetry.md)). |
| `TRACEPARENT` | none | W3C parent span for a run started by an outside caller. |
| `AGENT_FORGE_CHECKPOINT_DIR` | `~/.agent-forge/checkpoints` | Where Studio and terminal chat keep folder checkpoints for undo and rewind, one private git store per folder ([ADR-034](adr/034-checkpoints-rewind-and-staged-mode.md)). |

### Config Overrides

Override any setting with `AGENT_FORGE_{SECTION}_{KEY}`. Provider settings use `AGENT_FORGE_PROVIDERS_{NAME}_{KEY}`, for example `AGENT_FORGE_PROVIDERS_OPENROUTER_FALLBACK_MODELS`. Lists are comma-separated.

```bash
export AGENT_FORGE_AGENT_MAX_ITERATIONS=10
export AGENT_FORGE_AGENT_APPROVAL_MODE=prompt
export AGENT_FORGE_SANDBOX_MEMORY_LIMIT=1g
export AGENT_FORGE_SANDBOX_BACKEND=auto
export AGENT_FORGE_SANDBOX_IMAGE=agent-forge-sandbox:full
export AGENT_FORGE_SANDBOX_RUNTIME=runsc   # gVisor; also applies to sandboxes built without the config
export AGENT_FORGE_LOGGING_LEVEL=DEBUG
export AGENT_FORGE_SERVICE_AUTH_ENABLED=true
export AGENT_FORGE_SERVICE_PORT=8000
```

### Experimental: the Rust sandbox launcher

Set `launcher = "forge"` under `[sandbox]`, or `AGENT_FORGE_SANDBOX_LAUNCHER=forge`, and `forge-sandbox` starts each command of the Linux OS sandbox ([feature page](features/forge-sandbox.md)). Bubblewrap is the default, and the fallback when the binary is missing or cannot run. `AGENT_FORGE_FORGE_SANDBOX` is the full path of the binary; without it, Agent Forge uses the copy in the installed Linux wheel, and never searches `PATH`. A binary inside a project is not used. The sandbox evals use the same lookup: `--backend forge` in the containment eval and `--right forge` in the differential eval.

### Log output

CLI commands write runtime logs to stderr. Interactive commands such as `run`, `chat` and `status` show only warnings and errors, so results stay readable. `agent-forge serve` uses `logging.level`.

- Pass `-v` for INFO logs or `-vv` for DEBUG: `agent-forge -v run ...`.
- Set `AGENT_FORGE_LOGGING_LEVEL` to apply `logging.level` to every command.
- At INFO or lower, `run` also prints the detailed token, cost and tool summary box.
- Python apps that use the SDK show warnings and errors only, under the `agent_forge` logger. They keep the app's own logging setup. `AGENT_FORGE_LOGGING_LEVEL`, or a `config` passed to `Agent` with `logging.level` set, raises the level.

For hosted-mode client policy and deployment settings, see the [Hosted Service Guide](hosted-service.md) and the [Managed Multi-Agent Control Plane Guide](control-plane.md). Hosted client registry entries must include `allowed_report_schemas` alongside `api_key_env`, `allowed_profiles`, and quota/source/RBAC policy fields. Remote CLI deploys also read `AGENT_FORGE_CONTROL_PLANE_URL` (default `http://127.0.0.1:8000`) and `AGENT_FORGE_API_KEY`.

## CLI Flags

```bash
agent-forge run \
  --task "Fix the bug in auth.py" \
  --repo ./my-project \
  --provider gemini \
  --model gemini-helium \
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
  --output out/summary.json \
  --queue memory \
  --redis-url redis://localhost:6379/0 \
  --max-concurrent-runs 4

agent-forge status <run-id> --output-format json
agent-forge status <run-id> --receipt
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

`--protect-path tests` with `--verify-command` fails a run that changes the tests; `--allow-check-changes` permits it. See [Protect the check](features/check-integrity.md).

`--spec FILE` judges the run by an approved change spec, and `--spec-digest SHA256` refuses any other version of it. See [Run against an approved spec](features/change-specs.md).

Machine-readable `--output-format json` and the live `stream-json` lines are available in direct mode; queue-backed runs emit human-oriented status. See [Headless automation](features/headless-automation.md).

## Common Setups

Step-by-step setups for providers, local endpoints, ACP editors, model qualification and sandbox tuning are in [Configuration recipes](configuration-recipes.md).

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

How you signed in to GitHub decides whether an agent's `git_push` and `create_pr` ask:

| Sign-in | An agent's push or pull request |
| --- | --- |
| Connect GitHub, or **Open PR** | Asks every time, at every access level. Refused when nobody can answer |
| `GITHUB_TOKEN`, `GH_TOKEN`, `agent-forge auth login github` or `auth import-gh` | Follows the approval mode, so `auto` runs it without asking |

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

Inside `agent-forge chat`, use `/diff [--stat]`, `/undo [--force]`, `/rewind [<turn>]`, `/plan [<request>]`, `/access [<level>]`, `/super <request>`, `/threads [<id> <action>]`, `/subagents`, `/apply <branch> [--strategy merge|rebase]`, `/sessions [--all] [N]`, `/resume <id|latest>`, `/compact [keep_recent]`, `/context`, `/model [spec]`, `/skills`, `/skill <name> [request]`, `/clear [--sandbox]`, `/help`, or `/exit`. Enter multiline prompts via trailing `\` or `"""..."""` blocks.
