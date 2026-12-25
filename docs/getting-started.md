# Getting started

This guide is for a developer setting up Agent Forge from source. To use the Studio app or the terminal without a checkout, start with the [user guide](guide/README.md). Install once, export one model key, then follow the use case you need. Each use case is self-contained.

| I want to… | Command | Key needed | Guide |
| --- | --- | --- | --- |
| See it work without any key | `python -m agent_forge.eval --suite smoke` | None | [1](#1-see-it-work-without-a-key) |
| Check that my machine is ready | `agent-forge doctor` | None | [Check your setup](#check-your-setup) |
| Fix a bug from the terminal | `agent-forge run` | Any model key | [2](#2-fix-a-bug-from-the-terminal) |
| Chat with the agent about my repo | `agent-forge chat` | Any model key | [3](#3-work-interactively-in-a-terminal-chat) |
| Use a web editor (browser UI) | `agent-forge studio` | Any model key | [4](#4-use-the-web-editor-studio) |
| Use it inside Zed, JetBrains or Neovim | `agent-forge acp` | Any model key | [5](#5-use-it-inside-your-editor) |
| Serve it as an HTTP API | `agent-forge serve` | Any model key | [6](#6-deploy-it-as-an-http-service) |
| Split a larger job across parallel agents | `agent-forge super run` | Any model key | [7](#7-split-a-job-across-parallel-agents-super-agent) |
| Gate a change in CI or a script | `agent-forge run --output-format json` | Any model key | [8](#8-automate-it-in-ci-or-scripts) |
| Add my own tools or domain features | `agent-forge init-extension`, MCP | Depends on the tool | [9](#9-add-tools-mcp-servers-and-plugins) |
| Check whether a model is good enough | `agent-forge models validate` | That model's key | [10](#10-check-a-model-before-you-rely-on-it) |
| Design a multi-agent system | `agent-forge system` | None (dry run) | [11](#11-design-a-multi-agent-system-experimental) |

## Install once

**You need** Linux or macOS. On Windows, use [WSL 2](https://learn.microsoft.com/windows/wsl/install) and run every command inside it:

- Clone inside WSL's own disk, such as `~/agent-forge`. A clone under `/mnt/c` or `/mnt/f` is slow, and one made with Windows Git may have Windows line endings.
- Install Python, Git and Node.js inside WSL. A Windows Node.js that WSL finds under `/mnt/c` cannot build Studio, and `agent-forge doctor` says so.
- Open Studio in your Windows browser: WSL forwards `localhost`, so the connect link works there.

| Requirement | Needed for | How to get it |
| --- | --- | --- |
| Python 3.11 or newer, with `venv` | Everything | Debian and Ubuntu: `sudo apt install python3 python3-venv`. macOS: `brew install python`. Check with `python3 --version`. |
| Git | Everything | Debian and Ubuntu: `sudo apt install git`. macOS: `xcode-select --install` or `brew install git`. |
| A sandbox: Docker, or Bubblewrap on Linux | Real runs, not the keyless demo | [Set up a sandbox](#set-up-a-sandbox) |
| One model key | Real runs | [Choose a model and key](#choose-a-model-and-key) |
| Node.js 22 or newer, with npm | Studio only | [nodejs.org](https://nodejs.org) or your version manager. Check with `node --version`. |

Ubuntu 22.04 and Debian 11 ship Python 3.10, which is too old. Install a newer Python, such as `python3.11` and `python3.11-venv`, and use `python3.11` in place of `python3` in the next step.

```bash
git clone https://github.com/akoita/agent-forge.git
cd agent-forge
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[service]"        # [service] adds the web editor and HTTP API
```

Run `source .venv/bin/activate` again in each new terminal. If `python3 -m venv` says `ensurepip is not available`, install `python3-venv` as shown above, delete `.venv`, and run the line again. The virtual environment is also why you never need `pip install --break-system-packages`.

### Install a release instead of a checkout

From the release after 0.20.0, the wheel includes the built Studio, so you need neither Git nor Node.js. Pick a version on the [releases page](https://github.com/akoita/agent-forge/releases), then:

```bash
python3 -m venv .venv && source .venv/bin/activate
VERSION=<X.Y.Z>
pip install "agent-forge[service] @ https://github.com/akoita/agent-forge/releases/download/v$VERSION/agent_forge-$VERSION-py3-none-any.whl"
agent-forge studio
```

Expected: your browser opens Studio. `This Agent Forge install has no Studio UI` means the wheel is 0.20.0 or older, or you installed from the Git URL: pick a newer wheel or use the checkout above. For `agent-forge system`, `serve` and `deploy`, install the `agent_forge_cloud` wheel of the same version too.

### Set up a sandbox

The agent runs its commands in a sandbox. By default Agent Forge uses your operating system's own sandbox and falls back to Docker ([ADR-039](adr/039-os-native-sandbox-default.md)):

| Your machine | Do this once | Pass on each command |
| --- | --- | --- |
| Linux or WSL2 | `sudo apt install bubblewrap` (or your distro's package) | Nothing: the OS sandbox is the default |
| macOS | Nothing: Seatbelt ships with macOS | Nothing: the OS sandbox is the default |
| Windows | Use WSL 2 and follow the Linux row. Agent Forge does not run on Windows outside WSL | Nothing: the OS sandbox is the default |

Run `agent-forge doctor` to see which sandbox works on your machine. To force one, set `AGENT_FORGE_SANDBOX_BACKEND` to `native` or `docker`. If neither works, a run refuses to start and names the fix. It never runs commands unsandboxed.

The OS sandbox uses your machine's own toolchains, read-only, so the project's own versions apply and no image is needed. On macOS the agent works on the project's real path instead of `/workspace`, because macOS cannot remount folders.

With Docker, every project runs on one universal image (`agent-forge-sandbox:universal`), like the cloud environments of Codex and Claude Code ([ADR-040](adr/040-universal-image-and-pinned-toolchains.md)):

- **Default runtimes:** Python 3.13, Node 22 with pnpm and yarn, the latest stable Go, and stable Rust, plus `git`, a C toolchain and `mise`.
- **Pinned versions:** when the project pins a version in `mise.toml`, `.tool-versions`, `.nvmrc`, `.node-version`, `.python-version` or `rust-toolchain.toml`, Agent Forge installs it before the session starts. The oldest version a manifest supports, such as the `go` line of `go.mod`, is not a pin. Any tool mise can fetch as a release binary works, from Java and Ruby to Terraform and Zig.
- **Anything else:** add a `.devcontainer/devcontainer.json` or a `setup_command`, as in [configuration](configuration.md). A devcontainer's [setup steps do not run](configuration-recipes.md#a-devcontainers-setup-steps-do-not-run): put the tools in its image.

You don't need to build it ahead of time. When a project needs an image Docker does not have, or one built from an older Dockerfile, Studio's error card offers **Build the sandbox image**. Studio first downloads the prebuilt image from `ghcr.io/akoita` that matches this version's Dockerfile, and builds it locally only when none is published. Each published image is signed by agent-forge's CI. If `cosign` is installed, Studio verifies that signature and builds locally instead when it does not match; set `sandbox.image_signature = "require"` to also refuse images it cannot verify. Once the image is ready, the card shrinks to a one-line note and the turn runs again. The CLI names the `make` target to run.

The OS sandbox runs the agent's commands with your machine's own tools, so the project's runtime, such as `python3` or `node`, must be installed on the host. A Docker sandbox brings its own.

#### Bubblewrap fails on Ubuntu

On Ubuntu 23.10 and later, AppArmor blocks the user namespaces that Bubblewrap needs, and runs fail with `setting up uid map: Permission denied`. `agent-forge doctor` detects this. Either use Docker, or let only `bwrap` create user namespaces with an AppArmor profile, as [Ubuntu recommends](https://ubuntu.com/blog/ubuntu-23-10-restricted-unprivileged-user-namespaces):

```bash
sudo tee /etc/apparmor.d/bwrap > /dev/null <<'PROFILE'
abi <abi/4.0>,
include <tunables/global>
profile bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,
  include if exists <local/bwrap>
}
PROFILE
sudo systemctl reload apparmor
```

Do not turn the restriction off for the whole system with `sysctl`.

### Check your setup

After you set up a sandbox and export a [model key](#choose-a-model-and-key), run:

```bash
agent-forge doctor
```

It checks Python, Git, the sandbox, the model key and, for Studio, Node.js. Each `✗` line says how to fix it, and the command exits with an error until every required check passes. It changes nothing on your machine.

## Choose a model and key

Set the variable for the provider you want. Agent Forge reads keys from the environment only. They never enter the sandbox.

| Provider | Environment variable | Example flags | Notes |
| --- | --- | --- | --- |
| Google Gemini | `GEMINI_API_KEY` | none, it is the default (`gemini-helium`) | A **free-tier** key from [Google AI Studio](https://aistudio.google.com/apikey) is enough to try these examples on `gemini-helium`, within its daily quota. `gemini-4-carbon` and `gemini-4-neon` need a paid tier. |
| Anthropic Claude | `ANTHROPIC_API_KEY` | `--provider anthropic --model claude-haiku-5-5` | Haiku 5.5 is the cheapest. Sonnet 5.6, Opus 5.6 and Fable 5.2 also work. |
| OpenAI | `OPENAI_API_KEY` | `--provider openai --model gpt-6-luna` | GPT-6 Luna is the cheapest. GPT-6.2 Sol and Astra also work. |
| Mistral AI | `MISTRAL_API_KEY` | `--provider mistral --model mistral-5-nano` | Mistral 5 Nano, in public preview. One of the cheapest models here. |
| DeepSeek | `DEEPSEEK_API_KEY` | `--provider deepseek --model deepseek-flash` | DeepSeek V4.1 Flash. `deepseek-v4-pro` also works. |
| Moonshot AI (Kimi) | `MOONSHOT_API_KEY` | `--provider moonshot --model kimi-k3.1-pro` | Kimi K3.1 Pro. |
| OpenRouter | `OPENROUTER_API_KEY` | `--provider openrouter --model anthropic/claude-sonnet-5.6` | One key for many vendors. |
| Local model (Ollama, vLLM, llama.cpp) | none | `--provider openai-compatible --base-url http://localhost:11434/v1 --model <name>` | No key and no cloud. Quality depends on the model. |

```bash
export GEMINI_API_KEY="your-key"   # or another variable from the table
```

Your first runs need no model flags. When no model is configured, Agent Forge uses Gemini if `GEMINI_API_KEY` is set. Otherwise it uses the cheapest model of the first provider with a key: `claude-haiku-5-5` for Anthropic, `gpt-6-luna` for OpenAI, `mistral-5-nano` for Mistral, `deepseek-flash` for DeepSeek, `kimi-k3.1-pro` for Moonshot, or OpenRouter's default. `agent-forge doctor` shows the one it picked.

To change the default model for good, set `default_provider` and `default_model` in `agent-forge.toml`. The [configuration guide](configuration.md) lists every setting and named profiles such as `--model-profile anthropic-haiku55`.

## Use cases

Run every command from the root of your clone, with the virtual environment active and a [model key](#choose-a-model-and-key) exported.

Most examples work on a small app with one failing test, [`examples/buggy-app`](../examples/buggy-app). Each one starts with `bash examples/new-buggy-app.sh`, which copies it to `/tmp/buggy-app` as a Git repository of its own, or resets that copy if an earlier example changed it. Pass another directory as its argument to put the copy elsewhere.

### 1. See it work without a key

Replay scripted fixes through the full loop and verifier. No model is called and no sandbox is needed.

```bash
python -m agent_forge.eval --suite smoke
```

The `deterministic-oracle` rows report `verified`. The `noop` and `incomplete` rows report `failed`, which shows that the verifier rejects bad patches.

### 2. Fix a bug from the terminal

Give the agent a task and the command that proves it is done.

```bash
bash examples/new-buggy-app.sh                     # fresh demo repo in /tmp/buggy-app
agent-forge run \
  --task "Make the health check return 200 with status ok" \
  --repo /tmp/buggy-app \
  --verify-command "python3 -m unittest"
```

The run ends with `Verification: verified` or `failed`, its cost, and a patch file. Your repository stays unchanged. Apply the patch with the `git apply` command the run prints.

Useful flags: `--max-cost 0.50` and `--max-duration 300` cap spend and time, and `--approval-mode prompt` asks before risky actions. Follow or resume a run with `agent-forge events <run-id> --follow` and `agent-forge resume <run-id>`. More in [verified coding runs](features/verified-coding-runs.md).

### 3. Work interactively in a terminal chat

Open a multi-turn session on your repository. The agent edits your files in place, so start from a clean Git tree.

```bash
bash examples/new-buggy-app.sh                     # fresh demo repo in /tmp/buggy-app
agent-forge chat --repo /tmp/buggy-app
```

Type a request, such as `fix the failing test`. Then use `/diff` to see the changes, `/undo` to revert the last turn, `/help` for every command, and `/exit` to leave. `/diff` needs a Git repository. Resume later with `agent-forge chat --repo /tmp/buggy-app --resume latest`. More in [chat and sessions](features/interactive-chat-and-sessions.md).

### 4. Use the web editor (Studio)

Agent Forge Studio is a browser editor with a file tree, Monaco editor, terminal and agent panel. It runs locally on your machine. To skip the setup below, install the [desktop app](features/studio-desktop.md#install-it).

**You also need:** Node.js 22 or newer, and the `[service]` extra from the install step.

```bash
bash examples/new-buggy-app.sh                     # fresh demo repo in /tmp/buggy-app
agent-forge studio --workspace /tmp/buggy-app
```

The first start builds the Studio UI with npm, which takes about a minute, and later starts rebuild it only after a `git pull` changes it. If the build fails, Studio prints the error and the command to run by hand: `cd apps/studio && npm ci && npm run build`.

Your browser opens Studio and connects on its own, so there is no token to type. No provider key exported? Click **Add key** above the prompt box, or **API Keys** in the top bar; the key is saved on your machine, never in the browser. Ask the agent for a change. Studio asks before risky actions. A page reload within an hour reconnects too. If the browser does not open, use the connect link printed in the terminal.

Ask the agent to start your app's dev server. A **Ports** chip such as `8000 ↗` appears in the status bar; click it to open the app in a new tab. The server keeps running between turns.

To start without a folder, run plain `agent-forge studio`. After you connect, Studio asks for one: browse to a project and press **Open**, or type a name and press **Create and open**. The picker starts in the directory where you ran the command. Use **Open Folder** in the top bar to switch folders later. More in [ACP and Studio](features/acp-and-studio.md).

### 5. Use it inside your editor

Agent Forge speaks the [Agent Client Protocol](https://agentclientprotocol.com/get-started/introduction), so ACP editors can use it as their agent. For Zed, add this to `~/.config/zed/settings.json`:

```json
{
  "agent_servers": {
    "Agent Forge": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/akoita/agent-forge", "agent-forge", "acp"],
      "env": { "GEMINI_API_KEY": "your-key" }
    }
  }
}
```

If you installed from the clone, set `"command"` to the full path of `.venv/bin/agent-forge` and `"args"` to `["acp"]` instead. JetBrains and Neovim setup is in the [ACP and IDE guide](acp-ide-interop.md).

### 6. Deploy it as an HTTP service

`agent-forge serve` runs a single-tenant API. Clients submit a task with `POST /v1/runs`, then poll it or stream its events, and fetch the verified patch.

The server lives in the optional `agent-forge-cloud` package. Install it first: `pip install -e packages/agent-forge-cloud`.

**1. Register a client.** This writes `~/.agent-forge/service/clients.toml`:

```bash
mkdir -p ~/.agent-forge/service
cat > ~/.agent-forge/service/clients.toml <<'EOF'
[clients.local-dev]
api_key_env = "AGENT_FORGE_LOCAL_CLIENT_KEY"
allowed_profiles = ["thorough"]
allowed_report_schemas = []
allowed_source_kinds = ["local_path"]
allow_local_path = true
max_active_runs = 1
max_runs_per_day = 25
EOF
```

**2. Start the server.** Keep your model key exported in this shell.

```bash
export AGENT_FORGE_LOCAL_CLIENT_KEY="pick-a-client-secret"
export AGENT_FORGE_SERVICE_AUTH_ENABLED=true
export AGENT_FORGE_SERVICE_ALLOW_LOCAL_PATH_SOURCES=true
agent-forge serve --port 8000
```

**3. Submit a task** from a second shell, at the root of your clone:

```bash
bash examples/new-buggy-app.sh                     # fresh demo repo in /tmp/buggy-app
export AGENT_FORGE_LOCAL_CLIENT_KEY="pick-a-client-secret"   # same value as the server shell
curl -s -X POST http://127.0.0.1:8000/v1/runs \
  -H "Content-Type: application/json" \
  -H "X-Agent-Forge-API-Key: $AGENT_FORGE_LOCAL_CLIENT_KEY" \
  -d '{
    "schema_version": "agent-forge-run-request-v1",
    "client": {"name": "local-dev", "request_id": "demo-1"},
    "profile": {"id": "thorough"},
    "task": {
      "instruction": "Make the health check return 200 with status ok",
      "verify_command": "python3 -m unittest"
    },
    "source": {"kind": "local_path", "uri": "/tmp/buggy-app"}
  }'
```

The response holds a `run_id`. Poll `GET /v1/runs/<run_id>` until `status` is `completed`, then read the patch from `GET /v1/runs/<run_id>/report`. Send the same `X-Agent-Forge-API-Key` header on each call.

To run it in containers, use `docker compose up agent-forge-service`. The [hosted service guide](hosted-service.md) covers Git and archive sources, event streams, the Python client, and the trust model. The compose setup mounts the Docker socket, so keep it single-tenant.

### 7. Split a job across parallel agents (Super-Agent)

> [!NOTE]
> Experimental and opt-in. Each ticket runs as a full agent, so a run costs a few times more than one `agent-forge run`.

The Super-Agent turns a multi-part request into tickets, runs each in its own Git worktree, verifies it, and merges the verified ones into your branch. It needs a Git repository with at least one commit, and it **commits to that repository**.

```bash
bash examples/new-buggy-app.sh                     # fresh demo repo in /tmp/buggy-app
agent-forge super run --repo /tmp/buggy-app --verify-command "python3 -m unittest" \
  "Improve the app:
- make health() return 200 with status ok
- add a docstring to tests/test_app.py"
```

Write one task per bullet line, and start the prompt with words, not a dash. The table at the end shows each ticket's state. `agent-forge super status --repo /tmp/buggy-app` shows it again later, and `agent-forge super inbox` lists items that wait for your approval. More in [Super-Agent and systems](features/super-agent-and-systems.md).

### 8. Automate it in CI or scripts

`agent-forge run` exits non-zero when verification fails, so a script or CI job can gate on it. Run this in your own repository, with your own task and check command, to get a machine-readable report:

```bash
agent-forge run --task "Fix the flaky date parser test" --repo . \
  --verify-command "python -m pytest -q" \
  --max-cost 0.50 --output-format json --report-file run-result.json
```

`run-result.json` holds the run state, the verification result, token use, and the patch path. Store the model key as a CI secret and pass it as an environment variable. To pipe the task in or follow the run as live JSON lines, see [Headless automation](features/headless-automation.md).

### 9. Add tools, MCP servers and plugins

- **GitHub and other services:** `agent-forge connections add github`, or any MCP server ([connections](features/connections.md)). Every change asks you first.
- **MCP tools in config:** declare external MCP servers under `[mcp.servers]` in `agent-forge.toml`, then check them with `agent-forge mcp list`.
- **Your own extension:** `agent-forge init-extension my-extension` scaffolds a package that adds tools and profiles. `agent-forge extensions list` shows what is loaded.
- **Domain plugins** in [`plugins/`](../plugins): [cloud deployment](../plugins/cloud_deploy/README.md) with plan-before-apply, [EVM and Foundry](../plugins/evm_foundry/README.md), [Proof of Audit](../plugins/proof_of_audit/README.md) reports, and a [Harbor benchmark adapter](../plugins/harbor_adapter/README.md).

Read [extensions and MCP](features/extensions-and-mcp.md) and the [extending guide](extending.md).

### 10. Check a model before you rely on it

Run a short, budgeted probe of tool calling, then a graded coding fix, on a named profile from `agent-forge.toml`:

```bash
bash examples/new-buggy-app.sh                     # fresh demo repo in /tmp/buggy-app
agent-forge models list
agent-forge models validate anthropic-haiku55 --live \
  --fix-repo /tmp/buggy-app \
  --fix-task "Make the health check return 200 with status ok" \
  --verify-command "python3 -m unittest"
```

It must run from the clone, where `agent-forge.toml` defines the profiles, and needs the key for that profile's provider: `ANTHROPIC_API_KEY` for `anthropic-haiku55`.

### 11. Design a multi-agent system (experimental)

Describe agents, tools and budgets in a `system.yaml`, then validate it, draw it, and dry-run it. No model is called.

```bash
pip install -e packages/agent-forge-cloud          # system specs live in this optional package
bash examples/new-buggy-app.sh                     # fresh demo repo in /tmp/buggy-app
agent-forge system validate examples/systems/multi-agent-coding.yaml
agent-forge system plan examples/systems/multi-agent-coding.yaml --output-format mermaid
agent-forge system run examples/systems/single-agent.yaml --goal "Fix the health check" --repo /tmp/buggy-app
```

`system run` uses a stub simulator, and real execution is planned. See the [system spec](system-spec.md) and the [control plane](control-plane.md) for deployed systems.
