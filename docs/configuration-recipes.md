# Configuration recipes

Copy-paste setups for common providers, editors and sandboxes. Each one adds to your `agent-forge.toml`; see [Configuration](configuration.md) for every setting, the precedence order and environment variables.

## Minimal (Gemini)

```bash
export GEMINI_API_KEY="your-key"
agent-forge run --task "Fix the health endpoint" --repo ./my-app
```

## OpenAI Provider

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

## DeepSeek, Kimi and Mistral

Each vendor has its own provider, so its models keep their reasoning between tool calls. Export the key, then name the provider:

| Provider | Key | Models | Get a key |
| --- | --- | --- | --- |
| `deepseek` | `DEEPSEEK_API_KEY` | `deepseek-flash` (V4.1 Flash, default), `deepseek-v4-pro` | [platform.deepseek.com](https://platform.deepseek.com) |
| `moonshot` | `MOONSHOT_API_KEY` | `kimi-k3.1-pro` | [platform.kimi.ai](https://platform.kimi.ai) |
| `mistral` | `MISTRAL_API_KEY` | `mistral-5-nano` (public preview) | [console.mistral.ai](https://console.mistral.ai) |

```bash
export DEEPSEEK_API_KEY="your-key"
agent-forge run --task "Add input validation" --repo ./my-app --provider deepseek
```

- **Reasoning effort:** these models take `low`, `high` and `max`. Agent Forge sends `medium` as `high`, and leaves the vendor's default when you set none. Kimi's default is `max`, so set `low` to spend less.
- **DeepSeek cost:** shown costs use the peak-hour price. DeepSeek charges half outside peak hours, so your bill can be lower.
- **Images:** all of them read images except `deepseek-v4-pro`.
- **A newer model:** add its id to `models` under the provider, for example `kimi-k3.2-flash` once Moonshot opens it on its API. `models` replaces the built-in list.
- **A key from Moonshot's China platform:** set `base_url = "https://api.moonshot.cn/v1"` under `[providers.moonshot]` in `~/.agent-forge/config.toml`.
- **Through OpenRouter instead:** use `--provider openrouter --model moonshotai/kimi-k3.1-pro` or `mistralai/mistral-5-nano`.

## OpenAI-Compatible Endpoints (Ollama, vLLM, llama.cpp, Gateways)

Use `--provider openai-compatible` with `--base-url` directly from the CLI, or configure a `[model_profiles.<name>]` entry in `~/.agent-forge/config.toml` (a project file cannot set `base_url`; see [what a project file cannot set](configuration.md#what-a-project-file-cannot-set)). Localhost endpoints require no API key unless `api_key_required = true` is set:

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

## Editor Interop (ACP Server)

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

## Qualify a named model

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

`--live` caps requests (max 2 requests, retries off, 45s deadline, 256 max output tokens) and `--fix-repo` runs the [verified coding workflow](testing.md#verify-a-coding-run) (10-iteration cap, 24,000-token threshold, 180s deadline). Pass `--model-profile candidate` to `agent-forge run` to use the alias.

`--fix-repo` uses the configured sandbox backend, `auto` by default, or the one `--sandbox-backend` names. Run `agent-forge doctor` to see which sandbox works on this machine.

For cheap smoke tests, use `gemini-helium`, `openai-gpt6-luna` or `anthropic-haiku55`.

Agent Forge targets each vendor's current model family: Gemini (Helium, 4 Carbon, 4 Neon), GPT 6.x and Claude (Sonnet and Opus 5.6, Haiku 5.5, Fable 5.2). Older models may still run, but the shipped profiles and defaults do not cover them.

### Claude Sonnet 5.6 and Opus 5.6

Pick `claude-sonnet-5-6` or `claude-opus-5-6` in Studio, pass `--model`, or use the `anthropic-sonnet56` and `anthropic-opus56` profiles. They replace Sonnet 5.5 and Opus 5.5 at the same prices, and Sonnet 5.6 is the Anthropic default. What changes:

- **Effort:** both default to `medium`. Sonnet 5.5 defaults to `high`, so set `reasoning_effort = "high"` to keep that level.
- **Thinking stays on:** `thinking_mode = "disabled"` has no effect. Lower the effort instead.
- **Data retention:** Opus 5.6 needs 30-day retention at Anthropic. An organization with zero data retention gets HTTP 400 unless Anthropic approved it. Sonnet 5.6 has no such rule.
- **Compacted history:** these models refuse earlier reasoning once the history before it changes. On Anthropic's own API, Agent Forge asks for that reasoning to be dropped, so the run continues without it. Through a gateway set with `base_url`, the request can fail with "bound to a different conversation": start a new session.

### Claude replies that stop early

When a Claude reply reaches `max_output_tokens`, Agent Forge continues it from where it stopped, even inside a sentence or a tool call. It uses Anthropic's [Resumable Messages](https://platform.claude.com/docs/en/build-with-claude/resumption) (beta), and you see one reply.

- **Cost:** each continuation is a billed request that reads the reply so far as input. Redoing the step, as other providers do, pays for the same output twice.
- **Limits:** a step continues at most three times and stops once its output reaches 64,000 tokens. It never continues once the run is over `max_tokens_per_run`, `max_cost_usd` or `max_duration_seconds`.
- **Where it works:** Claude 5 models on Anthropic's own API. Through a gateway set with `base_url`, or with an output schema, the step is redone once with a higher cap.
- **Turn it off:** set `resume_cut_off_replies = false` under `[agent]`.

The run journal records each continuation as `reply_resumed`.

### Benchmark the profiles

Benchmark configured profiles in Bubblewrap sandboxes:

```sh
agent-forge models benchmark \
  --sandbox-backend bwrap \
  --output-json docs/eval/baseline-v0.8.0.json \
  --output-md docs/eval/baseline-v0.8.0.md
```

See the [latest measured baseline](eval/baseline-v0.8.0.md) for current results.

## JSON output

Direct CLI runs with `--output-format json` write one JSON object to stdout and send human summaries/logs to stderr. Use `--report-file` to persist the JSON object.

## Sandbox Tuning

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

Repositories with `.devcontainer/devcontainer.json` or `.devcontainer.json` resolve automatically when `toolchain = "auto"` and default `image` are set (explicit `--sandbox-dockerfile`, `--sandbox-image`, and `--toolchain` take precedence). Stock upstream images (such as `mcr.microsoft.com/dotnet/sdk:9.0`, `haskell:9.8`, `php:8.4-cli`, `ghcr.io/foundry-rs/foundry`, `gcc:14`, `alpine`) work directly via `--sandbox-image`. With such an image, only one sandbox at a time can run on a folder: see ["Folders not confirmed"](#folders-not-confirmed-on-the-docker-backend).

### A devcontainer's setup steps do not run

On the Docker backend, Agent Forge uses a devcontainer's `image` or `build` and its `containerEnv`. It does not apply `features`, `initializeCommand`, `onCreateCommand`, `updateContentCommand`, `postCreateCommand`, `postStartCommand` or `postAttachCommand`. They are project code that usually needs the network, and system folders are read-only in the sandbox.

You see which ones were skipped:

- the agent is told their names, so it can read the file and set up what the task needs, under the usual approvals;
- Studio's turn receipt shows "devcontainer setup steps not run" next to the sandbox;
- a failed check of a verified run or a Super-Agent thread names them, because a missing tool often explains it.

To have the tools in every sandbox, checks included, install them in the image:

```json
{
  "build": { "dockerfile": "Dockerfile" }
}
```

## Sandbox Images & Toolchains

With `toolchain = "auto"` (the default) and the default `image`, every project folder runs on `agent-forge-sandbox:universal` ([ADR-040](adr/040-universal-image-and-pinned-toolchains.md)). It ships Python 3.13, Node 22 (pnpm, yarn), the latest stable Go, stable Rust (rustfmt, clippy), `build-essential`, `git` and `mise`.

A project that pins tool versions in `mise.toml`, `.tool-versions`, `.nvmrc`, `.node-version`, `.python-version` or `rust-toolchain.toml` gets them installed by `mise` before the session starts. Any tool mise can fetch as a release binary works; plugin and package backends such as `asdf` and `npm:` are refused during setup. The agent's system prompt lists the default runtimes and the pinned versions under `Toolchains`, so it does not probe for them or install others.

The language presets stay available as an explicit opt-in with `toolchain = "<name>"` or `--toolchain <name>`:

- `agent-forge-sandbox:latest` (`python`): Python-focused base image, also used with no project folder
- `agent-forge-sandbox:node`: `node`, `npm`, `pnpm`, `yarn`
- `agent-forge-sandbox:go`: Go 1.23 (`go`, `git`, `ripgrep`)
- `agent-forge-sandbox:rust`: Rust 1.85 (`rustc`, `cargo`, `rustfmt`, `clippy`)
- `agent-forge-sandbox:jvm`: JDK 21 (`java`, `javac`, `maven`, `gradle`)
- `agent-forge-sandbox:full`: Python + Node for mixed-language repos

Build images with `./scripts/build-sandbox.sh <python|node|go|rust|jvm|full|universal>`.

## Sandbox Backends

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
| Filesystem | read-only root, writable workspace and `/tmp`, home not mounted, host toolchains read-only with their sign-in files hidden, protected paths read-only |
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
| Filesystem | reads limited to system paths, toolchain folders without their sign-in files, the project and a per-session temp folder; home not readable; writes only to the project and the temp folder; protected paths read-only, and `.git/hooks` and `.git/config` cannot be created |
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

### "Folders not confirmed" on the Docker backend

Before a Docker sandbox is used, Agent Forge checks that the new container shows exactly the folders it asked for. What happens next depends on where Docker runs and on the image:

| Setup | Result |
| --- | --- |
| Docker on this Linux computer, with an image Agent Forge ships | Every folder is confirmed, or the start fails with the reason. Start again. |
| Docker Desktop, or a Docker daemon on another machine | The sandbox starts and is shown as "folders not confirmed". |
| An image Agent Forge does not ship, a project Dockerfile or a devcontainer | The sandbox starts and is shown as "folders not confirmed". |

A sandbox shown as "folders not confirmed" does not start while another sandbox runs on the same folder, or on a folder around it. The message names that folder. Stop the other sandbox, for example by closing its conversation, then start again. Agents that work in their own worktree are not affected by a sandbox on the main project.

This check has not been tested on Docker Desktop yet. On a disk that ignores upper and lower case, such as a default macOS volume, the Docker sandbox does not start at all: see [troubleshooting](guide/troubleshooting.md#sandbox).

A Docker daemon on another machine that is reached through a forwarded local socket counts as local, and its starts fail. Reach it with `DOCKER_HOST=ssh://...` or `tcp://...` instead.

### User names in a Docker sandbox

A Docker sandbox replaces the image's `/etc/passwd` with a read-only file of its own, so every program finds the same home, whether it reads `$HOME` or the user database. The file holds two users: `root`, and `sandbox`, your user id with the sandbox's `$HOME`. When Agent Forge runs as root, it holds `root` only.

| You see | What to do |
| --- | --- |
| A command cannot find a user of your own image or devcontainer, such as `postgres` | Use the user's number, or run the command as the sandbox user. The sandbox could not switch to that user before either. |
| The log says `sandbox_user_database_not_shown` | Docker does not see this computer's temporary folder, for example because it is on another machine. The sandbox works, with the image's own `/etc/passwd`. To get the shared home, set `TMPDIR` to a folder outside your projects that Docker can read. |
| "The sandbox cannot use ... as HOME" | Set `HOME` to an absolute path without `:` or control characters. |
| "The container image does not let the sandbox replace /etc/passwd" | Use an image in which `/etc/passwd` is a plain file, not a link. |

## Network Modes

`network_mode` (or `--network-mode`) sets what the sandbox can reach. Every mode except `off` is enforced: on Docker the sandbox joins its own `--internal` network with no route to the internet, the LAN or cloud metadata, and its only exit is the host egress proxy.

| Mode | Reaches | Limits |
| --- | --- | --- |
| `off` | nothing (`--network none`) | default |
| `registries` | package registries of the ecosystems found at the workspace root, or all known registries when none are found | ports 80 and 443; plain-HTTP requests `GET`/`HEAD` only |
| `allowlist` | registries plus `allowed_egress_domains` | ports 80 and 443 |
| `open` | any public host by name | any port; IP literals refused |

Registry hosts: Python `pypi.org`, `files.pythonhosted.org`; Node `registry.npmjs.org`, `registry.yarnpkg.com`; Go `proxy.golang.org`, `sum.golang.org`; Rust `index.crates.io`, `static.crates.io`; JVM `repo.maven.apache.org`, `repo1.maven.org`, `plugins.gradle.org`. The list is in `agent_forge/sandbox/network_policy.py`.

Rules that hold in every proxied mode:

- **Private, loopback, link-local and metadata addresses are blocked** after DNS resolution. Any address that is not globally routable is blocked too, such as the shared range `100.64.0.0/10` where some clouds serve metadata.
- **Plain-HTTP requests are framed strictly** ([RFC 9112](https://www.rfc-editor.org/rfc/rfc9112)). The proxy sends the upstream the host it checked, never the client's `Host` header. It refuses duplicate `Host` headers, bare CR or LF, folded headers and bad ports with `400`, and chunked request bodies with `411`.
- **A process cannot opt out.** Tools that ignore `HTTP_PROXY` get "network unreachable". `pip`, `npm`, `cargo`, `go` and `curl` honour it.
- **Docker needs a Linux engine on the same machine,** because the proxy binds the network's gateway. Docker Desktop fails to start with a clear error instead of opening the network.
- **bwrap serves the proxy inside the sandbox's own network namespace,** which has only loopback. The legacy `network_enabled = true` becomes `open` through the proxy; the host network is never shared.
- **No `published_ports` on Docker.** They need the open bridge network. Use the Studio preview tunnel, which works without network. bwrap relays published ports from the host's `127.0.0.1` into its namespace in every mode, and Seatbelt relays them on the Mac's loopback.
- **Setup runs through the proxy too.** Installing pinned toolchains may reach the registries plus the toolchain download hosts. `setup_command` gets the session's mode, or the read-only registries when the network is `off` ([ADR-040](adr/040-universal-image-and-pinned-toolchains.md)).
- **The agent prompt names the mode and the reachable hosts.**
- **The proxy password never reaches a transcript.** Each sandbox's proxy has its own per-run password, in `HTTPS_PROXY` and generated tool settings. Command and tool output masks it as `***REDACTED***` before the model, the saved session or Studio sees it.

HTTPS is tunnelled, so the proxy checks the host and port but cannot see the method. `registry.npmjs.org` also accepts `npm publish`; so a prompt-injected command with a token planted by an attacker could publish data there. Keep Node projects in `off` mode when that matters. Auto never opens `registries` by itself when the folder has an `.npmrc` or `.yarnrc` with an auth token; it asks instead. Cursor's default registry list and Codex's domain rules share this limit.

### Protected paths

Git and editors on your machine run what `.git/hooks`, `.git/config`, `.vscode` and `.idea` hold. The full built-in list is `PROTECTED_WORKSPACE_PATHS` in `agent_forge/sandbox/base.py`; [add your own](configuration.md#protect-more-paths) in your config.

- **What exists is read-only.** Sandboxes mount these paths read-only when they exist. Source files, Git objects and refs stay writable, so the agent can still edit and commit.
- **What is new is held.** Agent Forge compares these paths before and after each command. New files are moved out of the project, and you are asked with their paths and content: keep them, or leave them out.
- **Nobody there means held.** An unanswered question, Stop or an unattended run leaves the files in `~/.agent-forge/held`. The run goes on, and its receipt lists them.
- **Full access does not ask.** The files stay in the project and the receipt lists them. An approval rule that allows the write does the same.
- **Only you decide.** In a shared chat, an invited person is never asked about these paths. While you are away, new files stay held, and direct writes are refused.
- **Direct writes still ask first.** A file tool writing there, or a command naming `.vscode` or `.idea`, needs its own answer at every level below Full access.

```bash
agent-forge held                 # list what is held
agent-forge held show <id>       # read the files
agent-forge held keep <id>       # put them back
agent-forge held remove <id>     # delete them for good
```

`keep` puts back exactly the copy that was shown, and stops when the project now has a different file there.

| Limit | What it means |
| --- | --- |
| The file exists while its command runs | It is moved when the command ends. In a session that is still running, it is looked for after each step |
| Only paths from the project's top folder | A `.vscode` in a subfolder is not looked at. Add it to `protected_paths`, such as `packages/web/.vscode` |
| Your own file that a command moves to a new protected path | It is held as new. Read it before you remove it |
| A protected path that is a link | The link is watched, not what is behind it |
| A file you make between turns | With Docker or on macOS, a command can still be running then. If Agent Forge cannot rule that out, it asks, and says the file may be yours |
| A file that existed and changed | Moved out and the earlier version put back. Without a copy (over 1 MB) it stays and is listed, as is a change in a path the sandbox mounts read-only |
| A folder that was already unreadable when Agent Forge started watching the project, or that has more than 20,000 files | Listed in the receipt, not held |
| A folder closed later, by a command or by you | Agent Forge opens it for the moment it needs to compare and move files, then closes it again with the same rights. If Agent Forge is killed in that moment, you, the owner, keep the added rights; nobody else gains any |
| A file that still cannot be moved out | It stays in the project. The chat says so at once, and Agent Forge tries again after each command and in the next turn |
| Agent Forge itself is killed during a command | The files stay in the project |
| More than 1 GB, or files that cannot be read | They stay in a hidden `.agent-forge-held-…` folder in the project, and the receipt says so |

Studio reads and answers the same list through `_agentforge/held_files`. The turn receipt carries it as `protected`.

**Asking to open the network.** In Studio and `agent-forge chat`, the agent has a `request_sandbox_permission` tool. When a command fails because the network is off, it asks to switch modes, for example to `registries` for `pip install`. Docker sandboxes switch at once without restarting.

- **A person answers unless the access level allows it** (below). The approval mode alone never opens the network. Unattended runs have no approver, so requests are refused.
- **Only `registries` can be allowed for the whole session.** Each `allowlist` or `open` request needs its own answer.
- **Studio shows a dedicated card** ("Allow package downloads?") with the agent's reason, and the JSON under Details. While the network is open, a status line above the composer shows the mode, the hosts, request and block counts, and a **Turn off** button. Clients can only close the network through `_agentforge/network`; opening it always takes an approved request.
- **Packages go to `/cache`,** where files can be run. Every Docker sandbox has it, also with the network off, so installs work after a live switch. The native sandbox has it when `writable_cache_mounts` is on.
- **Temporary files go to `/cache/tmp`** (`TMPDIR`) in a Docker sandbox. Build tools compile there and run the result.
- **A Docker sandbox keeps these folders in memory:** `/cache` and `/cache/tmp` hold 1 GB each, `/tmp` holds 128 MB and its files cannot be run. They start empty, unless a setup step filled `/cache`, and count against `memory_limit`. When a command fails because they are full or the memory limit is reached, its output says so. Raise `memory_limit` for large builds.

**Access levels.** The Access chip in the Studio composer, next to the model, sets what the agent may do without asking. In `agent-forge chat`, [`/access`](features/interactive-chat-and-sessions.md#choose-what-runs-without-asking) picks the same levels. Every level stays inside the sandbox; none runs commands on your machine.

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
- **Only the user sets the level** (ACP config option `access`, or `/access` and `--access` in the terminal). Repository config and the agent cannot raise it. Mode `Ask / Read-Only` keeps denying whatever the level. Older clients' `auto` mode maps to Full access.

Legacy settings still work. Without `network_mode`, `allowed_egress_domains` alone means an enforced allowlist of exactly those hosts, and `network_enabled = true` alone means the unproxied bridge network. In that legacy open setup, `setup_command` also runs with open network.
