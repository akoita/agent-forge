<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/banner-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/banner-light.svg" />
  <img alt="Agent Forge" src="assets/banner-light.svg" width="100%" />
</picture>

<br /><br />

**An open, self-hostable framework for building, running and hosting AI agents whose results are verified before a task counts as done.**

<p>
  <a href="https://github.com/akoita/agent-forge/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/akoita/agent-forge/ci.yml?branch=main&style=flat-square&label=CI" alt="CI" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-0284c7?style=flat-square" alt="License: MIT" /></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.11%2B-4f46e5?style=flat-square" alt="Python 3.11+" /></a>
  <img src="https://img.shields.io/badge/status-alpha-f59e0b?style=flat-square" alt="Status: alpha" />
</p>

[User guide](docs/guide/README.md) &middot; [Quick start](#quick-start) &middot; [Features](#features) &middot; [Guides](docs/getting-started.md) &middot; [How it works](#how-a-verified-run-works) &middot; [Status](#project-status) &middot; [Docs](#documentation)

</div>

---

Agent Forge gives an AI model a task, lets it work in an isolated sandbox, and checks the result with your own command before the run succeeds. It powers an [agentic coding Studio](docs/features/acp-and-studio.md), a [framework for agentic apps](docs/features/agentic-apps.md), and [multi-agent systems](docs/system-spec.md) you can [host](docs/hosted-service.md). Coding is the first and most mature use case.

> [!IMPORTANT]
> **Alpha software.** The harness is built and tested, and live checks so far mostly use one model (Claude Haiku 5.5). [Subsets of two public benchmarks](docs/eval/public-benchmarks-2026-12.md) ran on Claude Haiku 5.5 and OpenAI's gpt-6-luna. The [status page](docs/status.md) says what is measured, what is only tested, and what is planned.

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

For real runs, [set up a sandbox](docs/getting-started.md#set-up-a-sandbox) and export one key; Agent Forge uses that provider's model. `agent-forge doctor` names anything still missing and how to fix it. [Getting started](docs/getting-started.md) walks through every use case.

```bash
export GEMINI_API_KEY="your-key"   # or ANTHROPIC_API_KEY, OPENAI_API_KEY, MISTRAL_API_KEY…
agent-forge doctor
bash examples/new-buggy-app.sh     # demo repo with one failing test, in /tmp/buggy-app
agent-forge run --repo /tmp/buggy-app \
  --task "Make the health check return 200 with status ok" \
  --verify-command "python3 -m unittest"
agent-forge studio --workspace /tmp/buggy-app   # the web editor; builds its UI on first start
```

## Features

**[Agentic coding Studio](docs/features/acp-and-studio.md)**

- **Studio**, a local web editor with an agent panel, file tree, Monaco editor and terminal. [Guide](docs/features/acp-and-studio.md) &middot; [Desktop app](docs/features/studio-desktop.md)
- Live turn timeline with inline approvals, a cost meter and a receipt per turn. [Guide](docs/features/studio-turn-timeline.md)
- Editable plans, `@` context chips, inline edits and a command palette. [Plans](docs/features/studio-plans.md) &middot; [Context](docs/features/studio-context.md) &middot; [Palette](docs/features/studio-command-palette.md)
- Checkpoints, rewind, and hunk-by-hunk review of the agent's changes. [Guide](docs/features/studio-rewind.md)
- Several projects open at once, parallel sessions on Git worktrees, app preview and Git status. [Projects](docs/features/studio-projects.md) &middot; [Sessions](docs/features/studio-sessions.md) &middot; [Preview](docs/features/studio-agent-workflow.md) &middot; [Git](docs/features/studio-git.md)
- The same agent in a terminal chat or your IDE (Zed, JetBrains, Neovim). [Chat](docs/features/interactive-chat-and-sessions.md) &middot; [ACP](docs/acp-ide-interop.md)

**[Agentic app framework](docs/features/agentic-apps.md)**

- **Verified runs** from Python, a script or CI: a run passes only when your check command passes. [Guide](docs/features/verified-coding-runs.md) &middot; [Python SDK](docs/features/python-sdk.md)
- Any model: Gemini, Claude, GPT, DeepSeek, Kimi, Mistral, OpenRouter or a local model. [Configuration](docs/configuration.md)
- Sandboxed tools (OS sandbox, Docker, gVisor or an E2B microVM), cost and time budgets, and approval rules. [Threat model](docs/security/threat-model.md) &middot; [Remote sandbox](docs/features/remote-sandbox.md)
- Your own tools, profiles, Agent Skills, lifecycle hooks, MCP servers and domain plugins. [Extensions](docs/features/extensions-and-mcp.md) &middot; [Skills](docs/features/agent-skills.md) &middot; [Hooks](docs/features/lifecycle-hooks.md)

**[Agentic systems and hosting](docs/system-spec.md)** (experimental)

- An HTTP service you deploy to your own server or cloud, with clients, quotas and event streams. [Guide](docs/features/hosted-service.md)
- Declarative multi-agent systems (`system.yaml`) and a control plane to deploy them. [Systems](docs/system-spec.md) &middot; [Control plane](docs/control-plane.md)
- A Super-Agent that splits a job across parallel agents, in Studio or the CLI, with swarms and a judge. [Guide](docs/features/super-agent-and-systems.md) &middot; [Studio](docs/features/studio-super-agent.md) &middot; [Swarms](docs/features/super-agent-swarms.md)

All features and their status are in the [feature catalog](docs/features/README.md).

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

The agent works against a pinned Git revision in a sandbox. Its patch is applied to a clean checkout and graded by your `--verify-command`, so a run cannot pass just because the agent says it is done. Every run leaves an event journal you can follow live, resume or replay.

## Project status

Agent Forge is **alpha**. The [status page](docs/status.md) has every capability with its evidence and date.

| Area | State |
| --- | --- |
| Verified runs, chat, Studio, ACP, hosted API | Available. Tested in CI with scripted models. |
| Super-Agent | Experimental and opt-in. |
| `system.yaml` and control-plane deployments | Experimental. Dry runs are simulated and say so; `--live` runs real agents. |
| Live benchmarks (Terminal-Bench, SWE-bench subsets) | Subsets measured on two vendors' models. [Report](docs/eval/public-benchmarks-2026-12.md). |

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
