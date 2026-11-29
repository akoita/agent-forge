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

[What it does](#what-it-does) &middot; [Quick start](#quick-start) &middot; [Project status](#project-status) &middot; [Architecture](#architecture) &middot; [Docs](#documentation) &middot; [Contributing](#contributing)

</div>

---

Agent Forge gives a coding task to an AI model, lets it work inside an isolated sandbox, and then checks the resulting patch on a fresh copy of your repository. A run counts as successful only when your own check command passes on that clean copy.

It works with Gemini, OpenAI, Anthropic, OpenRouter, or a local model. You can drive it from the command line, an IDE, or a built-in web editor, and run it on a laptop, in CI, or on your own server.

> [!IMPORTANT]
> **Alpha software. No current live-model benchmark.** The harness is built and tested, but the only live-model run (v0.4.0, 2026-11-22) used Gemini models that are now retired. The [status page](docs/status.md) lists what is measured live, tested deterministically, or planned.

## Start here

| If you want to… | Go to |
| --- | --- |
| Try it on your own code | [Quick start](#quick-start) |
| Know what works today and how it was tested | [Project status](#project-status) and [docs/status.md](docs/status.md) |
| Understand the design | [Architecture](#architecture) and [docs/architecture.md](docs/architecture.md) |
| See where the project is going | [Vision](docs/vision.md) and [Roadmap](docs/roadmap.md) |
| Contribute code | [Contributing guide](CONTRIBUTING.md) and [Engineering guides](docs/engineering/README.md) |
| Report a security issue | [Security policy](SECURITY.md) |

## What it does

- **Verifies every patch.** The agent works against a pinned Git revision. Its patch is applied to a clean checkout and graded by your `--verify-command`, so a run cannot pass just because the agent says it is done.
- **Runs in a sandbox.** Tools execute in a Docker container with no network and CPU, memory and process limits, or in Linux Bubblewrap. API keys never enter the sandbox.
- **Works with any major model.** Adapters for Gemini, OpenAI, Anthropic, OpenRouter, and OpenAI-compatible local servers such as Ollama or vLLM.
- **Stays under budget.** Hard caps on cost, tokens and time, plus approval rules (`auto`, `prompt`, `deny`) for risky actions.
- **Fits your tools.** A CLI, an interactive chat, a web editor (Agent Forge Studio), the standard [Agent Client Protocol](https://agentclientprotocol.com/get-started/introduction) for Zed, JetBrains and Neovim, MCP tools, and an HTTP API.
- **Keeps a record.** Every run writes an event journal you can follow live, resume from a checkpoint, or inspect later.
- **Has a small, generic core.** Domain features such as cloud deployment or smart-contract tooling live in plugins. A CI check stops domain code from leaking into the core.

### How a verified run works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/workflow-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/workflow-light.svg" />
  <img alt="Verified run: pin HEAD, work in the sandbox, export the patch, verify on a clean checkout, report the result" src="assets/workflow-light.svg" width="100%" />
</picture>

<details>
<summary>Watch a scripted replay of a run</summary>

<div align="center">
  <img alt="Scripted terminal replay of Agent Forge fixing a health endpoint bug" src="assets/demo.svg" width="840" />
</div>

This animation is a scripted replay (`bash scripts/demo.sh`), not a recording of a live model.

</details>

## Quick start

**You need:** Python 3.11+, Git, and either Docker or Linux Bubblewrap (`bwrap`). A model API key is needed only for real runs.

```bash
git clone https://github.com/akoita/agent-forge.git
cd agent-forge
pip install -e .
```

**1. Check the harness without an API key.** This replays scripted fixes through the full loop and verifier. No model is called.

```bash
python -m agent_forge.eval --suite smoke
```

Scripted fixes should report `verified`. The `noop` and `incomplete` controls should report `failed`, which shows the verifier rejects bad patches.

**2. Fix a bug in your own repository.**

```bash
make build-sandbox                 # skip if you use --sandbox-backend bwrap
export GEMINI_API_KEY="your-key"   # or OPENAI_API_KEY / ANTHROPIC_API_KEY

agent-forge run \
  --task "Fix the failing /health check to return 200 OK" \
  --repo ./path/to/your/repo \
  --verify-command "python -m pytest -q"
```

The run ends with a verified or failed result and the patch. If the sandbox fails to start, check that Docker is running or try `--sandbox-backend bwrap`.

<details>
<summary><strong>More ways to run it</strong>: chat, Studio, IDE, budgets, hosted API</summary>

```bash
# Interactive session with /diff, /undo, /sessions and /memory
agent-forge chat --repo ./my-app

# Agent Forge Studio, the web editor (needs Node.js 22+ and the [service] extra)
pip install -e ".[service]"
export AGENT_FORGE_ACP_TOKEN="local-dev-secret"
(cd apps/studio && npm install && npm run build)
agent-forge studio --workspace ./my-app

# ACP server for Zed, JetBrains or Neovim (see docs/acp-ide-interop.md)
agent-forge acp

# Cap cost and time, and ask before risky actions
agent-forge run --task "Refactor the pagination helper" --repo ./my-app \
  --approval-mode prompt --max-cost 0.50 --max-duration 300

# Follow, resume or cancel a run
agent-forge events <run-id> --follow
agent-forge resume <run-id>
agent-forge cancel <run-id>

# Hosted HTTP API with /v1/runs and live event streams
agent-forge serve --host 127.0.0.1 --port 8000
```

Settings come from CLI flags, then `AGENT_FORGE_*` environment variables, then `agent-forge.toml`. See the [configuration guide](docs/configuration.md).

</details>

## Project status

Agent Forge is **alpha**. The table below separates what is measured with real models from what is only built and tested. The [status page](docs/status.md) has the full list with dates and commands.

| Area | State |
| --- | --- |
| Sandboxed runs with clean-checkout verification | Built, tested in CI. Last live-model run is stale (2026-11-22, retired models). |
| Code Mode and bounded subagents | Built, tested with scripted runs only. |
| Chat sessions, ACP server, Studio, hosted API | Built, tested in CI. |
| Model profiles in `agent-forge.toml` | Configured, not yet qualified against live models. |
| Super-Agent and multi-agent `system.yaml` | Experimental and opt-in. Control-plane runs are simulated. |
| [Harbor benchmark adapter](plugins/harbor_adapter/README.md) | Built, tested with a scripted run only. |
| Live benchmarks (Terminal-Bench, SWE-bench subsets) | Planned in [milestone 19](https://github.com/akoita/agent-forge/issues/274). |

The [v0.8.0 plumbing test](docs/eval/baseline-v0.8.0.md) replays hand-written scripts on 12 tasks. It shows the loop and verifier work, and that bad patches are rejected. It is not a measure of model quality.

## Architecture

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/architecture-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/architecture-light.svg" />
  <img alt="Agent Forge architecture: clients, agent core, LLM adapters, sandbox and tools, verification, extensions" src="assets/architecture-light.svg" width="100%" />
</picture>

| Layer | Package | What it does |
| --- | --- | --- |
| Clients | `agent_forge.cli`, `agent_forge.acp`, `apps/studio/` | CLI, ACP server, web editor |
| Hosted API | `agent_forge.service` | HTTP `/v1/runs`, live event streams |
| Agent core | `agent_forge.agent`, `agent_forge.orchestration` | Agent loop, Code Mode, subagents, budgets, approvals, sessions |
| Models | `agent_forge.llm` | Provider adapters and capability checks |
| Sandbox and tools | `agent_forge.sandbox`, `agent_forge.tools` | Docker and Bubblewrap isolation, file, shell, search, patch and MCP tools |
| Verification | `agent_forge.agent.verification` | Applies the patch to a clean checkout and runs your check |
| Extensions | `agent_forge.extensions`, `plugins/` | Profiles, tools and plugins loaded at runtime |

Design decisions are recorded as [ADRs](docs/adr). [ADR-032](docs/adr/032-evidence-gated-orchestration-and-core-package-boundary.md) sets the current direction: harden and measure the core harness before growing multi-agent features.

## Documentation

| Topic | Read |
| --- | --- |
| Overview | [Documentation map](docs/README.md) &middot; [Feature catalog](docs/features/README.md) &middot; [Status](docs/status.md) |
| Direction | [Vision](docs/vision.md) &middot; [Strategy](docs/strategy.md) &middot; [Roadmap](docs/roadmap.md) |
| Design | [Architecture](docs/architecture.md) &middot; [Technical spec](docs/spec.md) &middot; [ACP and IDEs](docs/acp-ide-interop.md) |
| Running it | [Configuration](docs/configuration.md) &middot; [Hosted service](docs/hosted-service.md) &middot; [Extending](docs/extending.md) &middot; [Releasing](RELEASING.md) |
| Quality and safety | [Testing](docs/testing.md) &middot; [Evaluation reports](docs/eval/) &middot; [Threat model](docs/security/threat-model.md) |

## Contributing

Contributions are welcome. Read the [contributing guide](CONTRIBUTING.md) and the [code of conduct](CODE_OF_CONDUCT.md), then:

```bash
pip install -e ".[dev]"
make check   # lint, boundary, release and docs checks, unit tests
```

The [engineering guides](docs/engineering/README.md) cover adding a tool, a model provider, or an extension, and shipping a change. Report vulnerabilities through the [security policy](SECURITY.md).

## License

[MIT](LICENSE)
