<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/banner-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/banner-light.svg" />
  <img alt="Agent Forge" src="assets/banner-light.svg" width="100%" />
</picture>

<br /><br />

**A platform for AI agents that I build as a personal project: an agent-based IDE, a framework for agent systems, infrastructure to run them, and a software factory.**

<p>
  <a href="https://github.com/akoita/agent-forge/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/akoita/agent-forge/ci.yml?branch=main&style=flat-square&label=CI" alt="CI" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-0284c7?style=flat-square" alt="License: MIT" /></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.11%2B-4f46e5?style=flat-square" alt="Python 3.11+" /></a>
  <img src="https://img.shields.io/badge/status-alpha-f59e0b?style=flat-square" alt="Status: alpha" />
</p>

[User guide](docs/guide/README.md) &middot; [Quick start](#quick-start) &middot; [The four parts](#the-four-parts) &middot; [Guides](docs/getting-started.md) &middot; [How it works](#how-a-verified-run-works) &middot; [Status](docs/status.md) &middot; [Roadmap](docs/roadmap.md) &middot; [Docs](#documentation)

</div>

---

Agent Forge is a work in progress. The IDE is the part you can use today. The others go from early to mostly ideas:

| Part | Stage | What works today | What I plan next |
| --- | --- | --- | --- |
| [Agent-based IDE](#agent-based-ide) | Alpha | Studio, in a browser or as a desktop app, and the same agent in a terminal or your own editor | A clearer first visit, and a shared chat tried by two people |
| [Framework for agent systems](#framework-for-agent-systems) | Early | A Python SDK, agents that call other agents, a command that scores your own agent, and systems described in one YAML file | Approvals that can wait |
| [Infrastructure](#infrastructure) | First steps | Sandboxes, and an HTTP service and control plane you start yourself. No public server is running | Self-hosting that works from start to finish, then agents on a schedule |
| [Software factory](#software-factory) | Experiments | Plan an idea, hand its work to agents, keep decision records. Several ideas were tried and stopped | One flow from idea to release, pull requests that are quick to review, and results posted on the issue |

All four share one agent core. You give it a task and a command that checks the result, and a run passes only when that command passes. The [roadmap](docs/roadmap.md) has the plans in more detail, and the [status page](docs/status.md) says what was measured with real models and what is only tested.

## Quick start

**What you need.** Linux or macOS (on Windows, use [WSL 2](https://learn.microsoft.com/windows/wsl/install)), and:

| Need | For | Get it |
| --- | --- | --- |
| Python 3.11+ with `venv`, and Git | Everything | Debian and Ubuntu: `sudo apt install python3-venv git`. macOS: `brew install python git` |
| A sandbox: the OS sandbox (Bubblewrap on Linux and WSL 2, Seatbelt on macOS), or Docker | Real runs | [Set up a sandbox](docs/getting-started.md#set-up-a-sandbox) |
| One model key | Real runs | A free [Gemini key](https://aistudio.google.com/apikey), or a key from Anthropic, OpenAI, Mistral, DeepSeek, Moonshot (Kimi) or OpenRouter |
| Node.js 22+ | Studio only | [nodejs.org](https://nodejs.org); on Windows, install it inside WSL 2 |

```bash
git clone https://github.com/akoita/agent-forge.git && cd agent-forge
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[service]"
python -m agent_forge.eval --suite smoke   # no key or sandbox: oracle rows pass, the others fail on purpose
```

For real runs, [set up a sandbox](docs/getting-started.md#set-up-a-sandbox) and export one key; Agent Forge uses that provider's model. `agent-forge doctor` names anything still missing and how to fix it. [Getting started](docs/getting-started.md) walks through every use case. To try only Studio, install the [desktop app](docs/features/studio-desktop.md#install-it).

```bash
export GEMINI_API_KEY="your-key"   # or ANTHROPIC_API_KEY, OPENAI_API_KEY, MISTRAL_API_KEY…
agent-forge doctor
bash examples/new-buggy-app.sh     # demo repo with one failing test, in /tmp/buggy-app
agent-forge run --repo /tmp/buggy-app \
  --task "Make the health check return 200 with status ok" \
  --verify-command "python3 -m unittest"
agent-forge studio --workspace /tmp/buggy-app   # the web editor; builds its UI on first start
```

## The four parts

The [feature catalog](docs/features/README.md) lists every feature with its status.

### Agent-based IDE

- **Studio**, a local web editor with an agent panel, file tree, editor and terminal. [Guide](docs/features/acp-and-studio.md) &middot; [Desktop app](docs/features/studio-desktop.md)
- Follow each turn live, approve actions, and read a receipt with the cost and the check's result. [Guide](docs/features/studio-turn-timeline.md)
- Plans you can edit, `@` context, checkpoints, rewind and review of each change. [Plans](docs/features/studio-plans.md) &middot; [Context](docs/features/studio-context.md) &middot; [Rewind](docs/features/studio-rewind.md)
- Several projects and parallel sessions at once, and chats you can share with another person. [Projects](docs/features/studio-projects.md) &middot; [Sessions](docs/features/studio-sessions.md) &middot; [Sharing](docs/guide/projects-and-chats.md)
- A **Super-Agent** that splits a job across parallel agents (experimental). [Guide](docs/features/studio-super-agent.md) &middot; [Swarms](docs/features/super-agent-swarms.md)
- The same agent in a terminal chat, Zed, JetBrains or Neovim. [Chat](docs/features/interactive-chat-and-sessions.md) &middot; [Editors](docs/acp-ide-interop.md)

### Framework for agent systems

- A **Python SDK** for agents in your own program: your functions as tools, typed results, streaming and sessions. [Guide](docs/features/agentic-apps.md) &middot; [First run](docs/features/python-sdk.md#first-run)
- Several agents: agents that call other agents from Python, or a `system.yaml` file, simulated by default or run with real models (both experimental). [Agent teams](docs/features/agent-teams.md) &middot; [`system.yaml`](docs/system-spec.md)
- Gemini, Claude, GPT, DeepSeek, Kimi, Mistral, OpenRouter or a local model, and a command that scores your agent on a file of cases. [Configuration](docs/configuration.md) &middot; [Scoring](docs/features/score-your-agent.md)
- Agent Skills, hooks, plugins and MCP servers. [Extensions](docs/features/extensions-and-mcp.md) &middot; [Skills](docs/features/agent-skills.md) &middot; [Hooks](docs/features/lifecycle-hooks.md)

### Infrastructure

- Sandboxes for what agents run: the OS sandbox, Docker, gVisor or an E2B microVM. [Threat model](docs/security/threat-model.md) &middot; [Remote sandbox](docs/features/remote-sandbox.md)
- An HTTP service with API keys, quotas and event streams, for a server of your own. [Guide](docs/features/hosted-service.md)
- A control plane that deploys, versions and rolls back agent systems (experimental). [Guide](docs/control-plane.md)

### Software factory

- A plan from an idea in plain words, whose items [agents build](docs/features/build-from-a-plan.md), and decision records that an agent drafts and a person decides: direction, release, obligations, retirement. [Guide](docs/features/software-factory.md)
- Protected checks, so a run fails when the agent edits them, and signed evidence of a run. [Checks](docs/features/check-integrity.md) &middot; [Evidence](docs/features/signed-evidence.md)
- A monthly report of cost and waiting time, and a bug report turned into a failing test and a fix. [Report](docs/features/factory-report.md) &middot; [Incidents](docs/features/incident-to-fix.md)

<details>
<summary>Watch a scripted tour: a verified run, chat, Studio, the Super-Agent and systems</summary>

<div align="center">
  <img alt="Scripted terminal tour of Agent Forge: a verified run, terminal chat, Studio, a Super-Agent run, and a system.yaml plan and deploy" src="assets/demo.svg" width="840" />
</div>

This animation is a scripted replay (`bash scripts/demo.sh`) with made-up run data, not a recording of a live model.

</details>

## How a verified run works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/workflow-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/workflow-light.svg" />
  <img alt="Verified run: pin HEAD, work in the sandbox, export the patch, verify on a clean checkout, report the result" src="assets/workflow-light.svg" width="100%" />
</picture>

The agent works against a pinned Git revision in a sandbox. Its patch is applied to a clean checkout and graded by your `--verify-command`, so a run cannot pass just because the agent says it is done. Every run leaves an event journal you can follow live, resume or replay. Two economy models ran subsets of two public benchmarks this way ([report](docs/eval/public-benchmarks-2026-12.md)).

## Architecture

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/architecture-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/architecture-light.svg" />
  <img alt="Agent Forge architecture: clients, agent core, LLM adapters, sandbox and tools, verification, extensions" src="assets/architecture-light.svg" width="100%" />
</picture>

Clients (CLI, Studio, ACP, HTTP API) drive one agent core. The core calls models through provider adapters, runs tools in the sandbox, and verifies patches on a clean checkout. The [architecture overview](docs/architecture.md) explains how they fit, and each component has its own page: [agent loop](docs/architecture.md#react-loop-sequence), [model providers](docs/engineering/add-tool-or-provider.md), [sandbox and security](docs/security/threat-model.md), [Studio and ACP](docs/features/acp-and-studio.md), [hosted service](docs/hosted-service.md), [extensions](docs/extending.md). Design decisions are in the [ADRs](docs/adr).

## Documentation

| Topic | Read |
| --- | --- |
| Using it | [User guide](docs/guide/README.md) &middot; [Getting started](docs/getting-started.md) |
| Every feature | [Feature catalog](docs/features/README.md) &middot; [Documentation map](docs/README.md) &middot; [Status](docs/status.md) |
| Running it | [Configuration](docs/configuration.md) &middot; [Hosted service](docs/hosted-service.md) &middot; [ACP and IDEs](docs/acp-ide-interop.md) &middot; [Extending](docs/extending.md) |
| Design | [Architecture](docs/architecture.md) &middot; [Threat model](docs/security/threat-model.md) |
| Direction | [Vision](docs/vision.md) &middot; [Strategy](docs/strategy.md) &middot; [Roadmap](docs/roadmap.md) |

## Contributing

Outside pull requests are not accepted for now. Issues, bug reports, feature ideas and discussions are welcome: open a [GitHub issue](https://github.com/akoita/agent-forge/issues). Report vulnerabilities through the [security policy](SECURITY.md). The [contributing guide](CONTRIBUTING.md) explains why and how to help.

## Acknowledgements

Studio's UI, UX and branding were designed with help from [Stitch](https://stitch.google.com), a Google Labs project, among other tools.

## License

[MIT](LICENSE)
