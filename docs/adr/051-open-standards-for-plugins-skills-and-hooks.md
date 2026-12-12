# ADR-051: Open Standards for Plugins, Skills and Hooks

- **Status:** Accepted
- **Date:** 2026-12-12
- **Issues:** [#623](https://github.com/akoita/agent-forge/issues/623) · [#624](https://github.com/akoita/agent-forge/issues/624) · [#625](https://github.com/akoita/agent-forge/issues/625) · Epic [#627](https://github.com/akoita/agent-forge/issues/627)
- **Deciders:** `@akoita`
- **Builds on:** [ADR-033](033-execution-targets-for-interactive-sessions.md), [ADR-041](041-lifecycle-hooks.md), [ADR-044](044-mcp-2026-07-28-client-and-host-oauth.md)

## Context

Skills and hooks shipped with their own configuration, and there was no package format. Public specifications now exist: [Agent Skills](https://agentskills.io/specification), [Agent Plugins v1.0.0](https://agent-plugins.org/specification) and [AGENTS.md](https://agents.md/). Hooks have no published standard; Claude Code's `hooks.json` is the format other agents copy. A model-agnostic runtime should load what users already have.

## Decision

1. **Conform to the published specifications, and test each client rule.** The conformance table lives in [open-standards.md](../features/open-standards.md).
2. **A plugin is an Agent Plugins v1.0.0 package.** The loader also reads the Claude Code plugin layout, because most published plugins use it.
3. **Plugin hooks use the extension mechanism.** v1 defines no hooks, so a v1 plugin carries them in `io.github.akoita.agent-forge/hooks.json` (§8). Claude Code plugins keep `hooks/hooks.json`.
4. **Hook files use the Claude Code format.** A hook loaded from a file is matched against, and receives, the standard event and tool names. TOML hooks keep Agent Forge's names, so nothing existing changes.
5. **Project content that starts host processes stays opt-in.** Project plugins need `plugins.allow_project`, a project hook file needs `hooks.allow_project`, and a project's config cannot set either. Both paths are read-only in the sandbox, so the agent cannot plant them.
6. **A package is not user config.** Plugin MCP servers get no host environment expansion, a minimal environment, no redirects, and no package-supplied `Authorization` header.

```mermaid
flowchart TD
    User["User scope\n~/.agent-forge, ~/.agents"] --> Load["Loaded"]
    Paths["plugins.paths, hooks.files\n(user config)"] --> Load
    Project["Project scope\n.agent-forge/plugins, hooks.json"] --> Gate{"User config\nallows project?"}
    Gate -->|"yes"| Load
    Gate -->|"no"| Listed["Listed as not loaded"]
    Load --> Skills["Skills: sandbox only"]
    Load --> Host["MCP servers and hooks: host"]
```

## Consequences

- **Positive:** One plugin folder works here and in other clients. Hook scripts written for other agents run unchanged.
- **Accepted costs:** Two plugin layouts to maintain. Standard tool names are an alias table that must follow new tools. Plugin discovery scans the folders several times per run.
- **Not covered:** installing plugins, marketplaces, `sse` servers, `prompt` hooks, and Claude Code `commands/` and `agents/`.
- **Revisit when:** Agent Plugins defines hooks or commands, or a hooks standard is published.
