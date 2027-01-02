# Documentation

Find the one page that answers your question. Feature pages say what a capability does and how to use it; guides walk through a task; references list every setting.

## Find your page

| I want to… | Read |
| --- | --- |
| Use Agent Forge, in Studio or a terminal, step by step | [User guide](guide/README.md) |
| Install from source and run a first verified fix | [Getting started](getting-started.md) |
| See what is measured live, tested deterministically, or planned | [Status and evidence](status.md) |
| Browse what Agent Forge can do | [Feature catalog](features/README.md) |
| Set a config key, environment variable or CLI flag | [Configuration](configuration.md) |
| Copy a setup for a provider, local model, editor or sandbox | [Configuration recipes](configuration-recipes.md) |
| Connect Zed, JetBrains or Neovim over ACP | [ACP IDE interop](acp-ide-interop.md) |
| Build an app with an agent inside | [Build an agentic app](features/agentic-apps.md) |
| Make several agents work together | [Agent teams](features/agent-teams.md) |
| Measure whether a change made your agent better | [Score your own agent](features/score-your-agent.md) |
| Call Agent Forge from Python or another agent | [Python SDK](features/python-sdk.md) · [MCP server](features/extensions-and-mcp.md#serving-verified-runs-over-mcp) |
| Write a `system.yaml` multi-agent system | [System spec](system-spec.md) |
| Deploy systems with the control plane | [Control plane](control-plane.md) |
| Deploy and operate the hosted HTTP service | [Hosted service guide](hosted-service.md) |
| Understand how the components fit together | [Architecture](architecture.md) |
| Review trust boundaries and abuse paths | [Threat model](security/threat-model.md) |
| Add a tool, provider, extension or profile | [Extending](extending.md) · [Engineering guides](engineering/README.md) |
| Run the unit, integration, eval and Studio suites | [Testing guide](testing.md) |
| Ship a change or cut a release | [Verify and ship a change](engineering/verify-and-ship-change.md) · [Release runbook](../RELEASING.md) |
| Follow product direction | [Vision](vision.md) · [Strategy](strategy.md) · [Roadmap](roadmap.md) · [Delivery plan](delivery-plan.md) |

## Document types

| Location | Holds |
| --- | --- |
| `docs/guide/` | The user guide: tasks in plain words, for someone new to the project. Studio's **Help** menu opens it. |
| `docs/features/` | One page per capability: what it does, where it runs, how to use and test it, limits. |
| `docs/*.md` guides | Tasks that span features: getting started, configuration, hosting, extending, testing. |
| `docs/architecture.md` | Current components, data flow and package layout. |
| `docs/engineering/` | Contributor recipes for recurring changes. |
| `docs/security/` | Threat model and trust boundaries. |
| [`docs/adr/`](adr/) | Architecture decision records (`001`–`059`). |
| `docs/rfcs/` | Design proposals that compare options before a decision (`001`–`011`). |
| `docs/eval/` | Reproducible benchmark and evaluation reports. |
| `docs/archive/` | Superseded documents kept for history, such as the original technical specification. Not maintained. |
| `docs/documentation-format.md` | How to choose and format a page. |

## Maintenance

Update documentation in the same branch as behavior changes, and describe what is true now. A change users can see also updates the [user guide](guide/README.md); [how to do it](engineering/update-user-guide.md). Before opening a PR, run the link and catalog check or the full quality gate:

```bash
python3 scripts/docs_check.py
make check
```

Expected: `0 errors`. A broken link or a feature page missing from the catalog is an error; fix it and rerun.
