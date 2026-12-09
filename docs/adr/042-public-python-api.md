# ADR-042: A Small Public Python API with Three Replaceable Seams

- **Status:** Accepted
- **Date:** 2026-12-09
- **Issues:** [#287](https://github.com/akoita/agent-forge/issues/287) · Epic [#275](https://github.com/akoita/agent-forge/issues/275)
- **Deciders:** `@akoita`
- **Builds on:** [ADR-032](032-evidence-gated-orchestration-and-core-package-boundary.md)

## Context

`agent_forge/__init__.py` exported only `__version__`. Hosts that wanted to embed Agent Forge imported internal modules such as `agent_forge.agent.runner`, which change often. ADR-032 makes the core an embeddable runtime, which needs a surface that stays put.

## Decision

1. **The public API is `agent_forge.__all__`.** About thirty names: `Agent`, `RunResult`, `run`, config, the loop, sandbox, journal and tool types, hooks, and events. Anything else is internal, even if importable.
2. **Three seams are public interfaces.** The model loop (`react_loop`), the execution sandbox (`Sandbox`), and the durable session log (`SessionStore` opening a `RunJournal`). `Agent` also accepts factories for the model client and the tools. A host replaces any of them without forking.
3. **A snapshot test guards compatibility.** `tests/unit/test_public_api.py` records every public name with its signature and class members. Removing or changing one fails CI until the snapshot is regenerated, and the change is listed in the CHANGELOG as breaking.
4. **Imports stay lazy.** `import agent_forge` loads nothing beyond the version; each public name imports its module on first use.
5. **`Agent` is a thin layer.** It builds the same configuration and calls the same `run_agent_task` as the CLI, so library and CLI runs behave alike.

## Consequences

- **Positive:** Hosts embed Agent Forge with one import, and a signature change is visible in review.
- **Accepted costs:** Renaming a public name now needs a deprecation period. The snapshot must be regenerated on intended changes.
- **Revisit when:** the package split in ADR-032 moves service or Super-Agent code out of the core; the public API stays in the core package.
