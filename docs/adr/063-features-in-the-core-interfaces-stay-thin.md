# ADR-063: Features live in the core, interfaces stay thin

- **Status:** Accepted
- **Date:** 2026-12-23
- **Deciders:** `@akoita`
- **Builds on:** [ADR-048](048-core-and-cloud-package-split.md)

## Context

People reach Agent Forge through terminal chat, `agent-forge run`, Studio, editors over ACP, the Python SDK and the hosted REST API. They expect one config file and one agent to behave the same in all of them.

They all use the same agent loop, tools, sandbox and saved sessions. The code around the loop had drifted, because each interface built its own run settings:

| Setting in the user's config | `run` | Terminal chat | Studio |
| --- | --- | --- | --- |
| Lifecycle hooks, such as one that blocks a command | applied | **ignored** | applied |
| Custom model prices in the cost limit | applied | applied | **ignored** |
| OpenTelemetry export | applied | **ignored** | **ignored** |

Several features also exist only inside Studio's server package, so the terminal cannot offer them.

## Decision

1. **A feature is written once, in the core.** The core is every `agent_forge` package except the interfaces and `agent_forge.eval`.
2. **An interface holds only what is specific to it:** reading input, showing output, its protocol, sign-in and layout. It passes the user's picks to the core and shows what comes back.
3. **Run settings have one builder,** `build_agent_config` in `agent_forge/agent/runner.py`. An interface replaces only the fields its user picked.
4. **Interfaces do not import each other, and the core imports none of them.** CI checks this. A feature two interfaces need must therefore move to the core first.
5. **An interface may offer less, never something different.** A feature can be missing from the terminal. One that is present follows the same rules everywhere.

```mermaid
graph TD
    CLI["Terminal<br/>agent_forge.cli"] --> Core
    ACP["Studio and editors<br/>agent_forge.acp"] --> Core
    SDK["Python SDK<br/>agent_forge.sdk"] --> Core
    REST["Hosted REST API<br/>agent_forge_cloud.service"] --> Core
    CLI -.->|"starts the server only"| ACP
    Core["Core: agent loop, settings, sessions, skills,<br/>hooks, tools, sandbox, orchestration"]
```

## Consequences

- Hooks and tracing now work in terminal chat, tracing works in Studio, and Studio's cost limit uses custom prices.
- The settings for unattended long runs (context reset, done condition, judge) stay off in chat and Studio, where a person watches each turn.
- `agent_forge.acp` still holds features that are not specific to Studio: checkpoints, plans and the Super-Agent's threads. They move to the core one at a time, each when a second interface needs it.
- The hosted service still builds its own run settings. It names each of the operator's settings that applies to a client's run, such as the cost and time limits, so a hook or tool meant for the operator never applies by accident.

**Revisit when** an interface needs a rule the core cannot express without knowing which interface called it.
