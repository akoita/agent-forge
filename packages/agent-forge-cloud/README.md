# agent-forge-cloud

The optional server side of [Agent Forge](../../README.md): the hosted run service (`agent-forge serve`), the control plane and `agent-forge deploy`, and declarative system specs (`agent-forge system`). The core `agent-forge` package does not include it ([ADR-048](../../docs/adr/048-core-and-cloud-package-split.md)).

```bash
pip install -e . -e packages/agent-forge-cloud   # from a checkout
```

Its version always matches the core's, and it requires that exact core version.
