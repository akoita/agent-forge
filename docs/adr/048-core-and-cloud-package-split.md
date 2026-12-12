# ADR-048: Core and Cloud Package Split

- **Status:** Accepted
- **Date:** 2026-12-09
- **Issues:** [#297](https://github.com/akoita/agent-forge/issues/297) · Epic [#276](https://github.com/akoita/agent-forge/issues/276)
- **Deciders:** `@akoita`
- **Implements:** decision 4 of [ADR-032](032-evidence-gated-orchestration-and-core-package-boundary.md)

## Context

The hosted service, control plane and declarative system specs shipped in the core wheel. Only their third-party dependencies sat behind extras, so `pip install agent-forge` installed server code that an embedded harness never runs, and nothing stopped core modules from importing it.

## Decision

1. **A second distribution in this repository.** `packages/agent-forge-cloud/` builds the `agent-forge-cloud` wheel with the top-level package `agent_forge_cloud`:
   - `agent_forge_cloud.service`: hosted run service, control plane, client;
   - `agent_forge_cloud.systems`: `system.yaml` schema, Python SDK, validator, simulator;
   - `agent_forge_cloud.cli`: the `serve`, `deploy` and `system` commands.
2. **One direction of imports.** The cloud package imports the core. The core never imports the cloud package, not even lazily or through `importlib`. `scripts/check_boundaries.py` fails on any such import in `agent_forge/`.
3. **Commands through entry points.** The cloud package registers its commands in the `agent_forge.cli` entry-point group, and the core CLI loads that group. Without the package, `agent-forge serve`, `deploy` and `system` still appear in `--help` and exit with the command that installs it (`pip install -e packages/agent-forge-cloud` from a checkout, until it is on PyPI).
4. **Versions move together.** `agent-forge-cloud` has the core's version and depends on `agent-forge==<that version>`. `scripts/milestone_release.py prepare` bumps both; `scripts/check_release.py` fails on drift. Each release attaches both wheels.
5. **Tests follow the code.** Cloud tests live in `tests/cloud/` and are skipped when the package is absent. A CI job installs the core alone, checks that `agent_forge_cloud` is not importable, and runs `tests/unit`.
6. **Super-Agent stays in the core for now.** Studio's bridge (`agent_forge.acp`) imports the Super-Agent in many places, and Studio is part of the core install. Moving it is a separate change.

```mermaid
flowchart LR
    subgraph core["agent-forge (core wheel)"]
        CLI["agent_forge.cli"]
        Harness["agent, sandbox, tools, acp, orchestration"]
    end
    subgraph cloud["agent-forge-cloud"]
        Service["service: FastAPI, control plane"]
        Systems["systems: spec, SDK, simulator"]
        Cmds["cli: serve, deploy, system"]
    end
    cloud -->|imports| core
    CLI -.->|"entry points: agent_forge.cli"| Cmds
```

## Consequences

- `pip install agent-forge` installs no FastAPI app, control plane or system-spec code. Studio still needs the core's `service` extra for its own web server.
- Import paths changed: `agent_forge.service.*` is now `agent_forge_cloud.service.*`, and `agent_forge.systems.*` is now `agent_forge_cloud.systems.*`. There are no shims, because a shim in the core would import the cloud package.
- Installs from a checkout add `-e packages/agent-forge-cloud`; the Docker images install it.
- The Proof-of-Audit plugin uses the hosted client, so it needs the cloud package.

## Alternatives considered

- **Keep one wheel, gate code behind extras.** Smallest change, but the code still ships and the import direction stays unenforced.
- **Ship the cloud modules under `agent_forge/` from a second wheel.** Keeps import paths, but two distributions writing into one regular package breaks editable installs and uninstalls.
- **A separate repository.** Cleaner ownership, but every core change would need a coordinated cross-repository release.
