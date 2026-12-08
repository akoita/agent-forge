<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/banner-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/banner-light.svg" />
  <img alt="Agent Forge" src="assets/banner-light.svg" width="100%" />
</picture>

<br /><br />

**An open, self-hostable coding agent that proves its patches work before calling a task done.**

<p>
  <a href="https://github.com/akoita/agent-forge/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/akoita/agent-forge/ci.yml?branch=main&style=flat-square&label=CI" alt="CI" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-0284c7?style=flat-square" alt="License: MIT" /></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.11%2B-4f46e5?style=flat-square" alt="Python 3.11+" /></a>
  <img src="https://img.shields.io/badge/status-alpha-f59e0b?style=flat-square" alt="Status: alpha" />
</p>

[Quick start](#quick-start) &middot; [Features](#features) &middot; [Guides](docs/getting-started.md) &middot; [How it works](#how-a-verified-run-works) &middot; [Status](#project-status) &middot; [Docs](#documentation)

</div>

---

Agent Forge hands a coding task to an AI model, lets it work in an isolated sandbox, and then checks the patch on a clean copy of your code. A run succeeds only when your own check command, such as your test suite, passes on that copy.

> [!IMPORTANT]
> **Alpha software.** The harness is built and tested, but there is no current live-model benchmark. The [status page](docs/status.md) says what is measured, what is only tested, and what is planned.

## Quick start

You need Python 3.11+, Git, and Docker or (on Linux) [Bubblewrap](https://github.com/containers/bubblewrap).

```bash
git clone https://github.com/akoita/agent-forge.git && cd agent-forge
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[service]"
python -m agent_forge.eval --suite smoke   # no key needed: replays scripted fixes through the verifier
```

For real runs, set up a sandbox once: run `make build-sandbox` with Docker, or `export AGENT_FORGE_SANDBOX_BACKEND=bwrap` with Bubblewrap. Then export one model key, such as `GEMINI_API_KEY` (a free-tier key works) or `ANTHROPIC_API_KEY`, and fix a real bug:

```bash
bash examples/new-buggy-app.sh   # demo repo with one failing test, in /tmp/buggy-app
agent-forge run --repo /tmp/buggy-app \
  --task "Make the health check return 200 with status ok" \
  --verify-command "python -m unittest"
```

Step-by-step guides for every provider and every way to use it are in [getting started](docs/getting-started.md).

## Features

**Ways to use it**

- **Verified runs** from the terminal or CI: the run passes only when your check command passes. [Guide](docs/features/verified-coding-runs.md)
- **Terminal chat** with `/diff`, `/undo`, resumable sessions and repo memory. [Guide](docs/features/interactive-chat-and-sessions.md)
- **Studio**, a local web editor with a file tree, Monaco editor, terminal and agent panel. [Guide](docs/features/acp-and-studio.md)
- **Your IDE** (Zed, JetBrains, Neovim) over the Agent Client Protocol. [Guide](docs/acp-ide-interop.md)
- **HTTP API** with authenticated clients, quotas and event streams. [Guide](docs/features/hosted-service.md)

**Studio**

- Live turn timeline with inline approvals, a cost and time meter, and a receipt per turn. [Guide](docs/features/studio-turn-timeline.md)
- Editable plans, `@` context chips, inline edits and a command palette. [Plans](docs/features/studio-plans.md) &middot; [Context](docs/features/studio-context.md) &middot; [Palette](docs/features/studio-command-palette.md)
- Checkpoints, rewind, and hunk-by-hunk review of the agent's changes. [Guide](docs/features/studio-rewind.md)
- Parallel sessions on their own Git worktrees, with fork, compare and merge. [Guide](docs/features/studio-sessions.md)
- App preview for servers the agent starts, Git status, themes and layouts. [Preview](docs/features/studio-agent-workflow.md) &middot; [Git](docs/features/studio-git.md) &middot; [Layout](docs/features/studio-layout.md)

**Control and extension**

- Any model: Gemini, Claude, GPT, OpenRouter or a local model. [Configuration](docs/configuration.md)
- Sandboxed tools, cost and time budgets, and approval rules. [Threat model](docs/security/threat-model.md)
- MCP servers, your own tools and profiles, and model qualification probes. [Guide](docs/features/extensions-and-mcp.md)
- Experimental Super-Agent that splits a job across parallel agents, with swarms and a judge. [Guide](docs/features/super-agent-and-systems.md) &middot; [Swarms](docs/features/super-agent-swarms.md)

All features and their status are in the [feature catalog](docs/features/README.md).

## How a verified run works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/workflow-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/workflow-light.svg" />
  <img alt="Verified run: pin HEAD, work in the sandbox, export the patch, verify on a clean checkout, report the result" src="assets/workflow-light.svg" width="100%" />
</picture>

The agent works against a pinned Git revision in a sandbox. Its patch is applied to a clean checkout and graded by your `--verify-command`, so a run cannot pass just because the agent says it is done. Every run leaves an event journal you can follow live, resume or replay.

<details>
<summary>Watch a scripted replay of a run</summary>

<div align="center">
  <img alt="Scripted terminal replay of Agent Forge fixing a health endpoint bug" src="assets/demo.svg" width="840" />
</div>

This animation is a scripted replay (`bash scripts/demo.sh`), not a recording of a live model.

</details>

## Project status

Agent Forge is **alpha**. The [status page](docs/status.md) has every capability with its evidence and date.

| Area | State |
| --- | --- |
| Verified runs, chat, Studio, ACP, hosted API | Available. Tested in CI with scripted models. |
| Super-Agent | Experimental and opt-in. |
| `system.yaml` and control-plane deployments | Experimental. Runs are simulated. |
| Live benchmarks (Terminal-Bench, SWE-bench subsets) | Planned in [milestone 19](https://github.com/akoita/agent-forge/issues/274). |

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
| Using it | [Getting started](docs/getting-started.md) |
| Every feature | [Feature catalog](docs/features/README.md) &middot; [Documentation map](docs/README.md) &middot; [Status](docs/status.md) |
| Running it | [Configuration](docs/configuration.md) &middot; [Hosted service](docs/hosted-service.md) &middot; [ACP and IDEs](docs/acp-ide-interop.md) &middot; [Extending](docs/extending.md) |
| Design | [Architecture](docs/architecture.md) &middot; [Technical spec](docs/spec.md) &middot; [Threat model](docs/security/threat-model.md) |
| Direction | [Vision](docs/vision.md) &middot; [Strategy](docs/strategy.md) &middot; [Roadmap](docs/roadmap.md) |

## Contributing

Contributions are welcome. Read the [contributing guide](CONTRIBUTING.md) and the [code of conduct](CODE_OF_CONDUCT.md), then:

```bash
pip install -e ".[dev]"
make check   # lint, boundary, release and docs checks, unit tests
```

The [engineering guides](docs/engineering/README.md) cover adding a tool, a model provider, or an extension. Report vulnerabilities through the [security policy](SECURITY.md).

## Acknowledgements

Studio's UI, UX and branding were designed with help from [Stitch](https://stitch.google.com), a Google Labs project, among other tools.

## License

[MIT](LICENSE)
