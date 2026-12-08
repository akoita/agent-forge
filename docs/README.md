# Documentation

Documentation for Agent Forge covers four audiences: CLI users running verified coding tasks, IDE and Studio users driving ACP sessions, operators running the hosted service, and contributors extending the core harness.

## Start here

| Need | Document |
| --- | --- |
| Get started quickly | [README](../README.md) · [Getting started guide](getting-started.md) |
| See what is measured live, tested deterministically, or planned | [Status and evidence](status.md) |
| Browse product features and agent surfaces | [Feature catalog](features/README.md) |
| Understand components and data flow | [Architecture](architecture.md) |
| Read module contracts and schemas | [Technical specification](spec.md) |
| Configure TOML, env vars, and CLI flags | [Configuration](configuration.md) |
| Connect Zed, JetBrains, Neovim, or Studio via ACP | [ACP IDE interop](acp-ide-interop.md) |
| Define declarative multi-agent topologies | [System spec (`system.yaml`)](system-spec.md) |
| Deploy and isolate multi-agent systems | [Control plane](control-plane.md) |
| Run and secure the hosted FastAPI service | [Hosted service guide](hosted-service.md) |
| Review trust boundaries and abuse paths | [Threat model](security/threat-model.md) |
| Add tools, providers, extensions, or ship changes | [Engineering guides](engineering/README.md) |
| Run unit, integration, eval, and Studio suites | [Testing guide](testing.md) |
| Cut and verify a tagged release | [Release runbook](../RELEASING.md) |
| Track product direction and milestones | [Vision](vision.md) · [Strategy](strategy.md) · [Roadmap](roadmap.md) · [Delivery plan](delivery-plan.md) |

## Document types

| Directory / File | Purpose |
| --- | --- |
| `docs/features/` | Current user-facing capabilities, runtime surfaces, limits, and tests. |
| `docs/architecture.md`, `docs/spec.md`, `docs/spec/` | Current-state architecture and interface contracts. |
| `docs/engineering/` | Step-by-step contributor recipes for recurring changes. |
| `docs/security/` | Repository-grounded threat model and trust-boundary analysis. |
| `docs/adr/` | Accepted and proposed Architecture Decision Records (`001`–`032`). |
| `docs/rfcs/` | Design proposals comparing alternatives before implementation (`001`–`009`). |
| `docs/eval/` | Reproducible benchmark reports and paired evaluation baselines. |
| `docs/documentation-format.md` | Page selection and formatting conventions. |

## Maintenance

Update documentation in the same branch as behavior changes. Before opening a PR, run the link/catalog check or the full quality gate:

```bash
python3 scripts/docs_check.py
make check
```
