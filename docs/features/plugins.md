# Plugins

A plugin is one folder that ships skills, MCP servers and hooks together. Agent Forge loads plugins written to the open [Agent Plugins specification v1.0.0](https://agent-plugins.org/specification), and plugins in the Claude Code layout. Rationale: [ADR-051](../adr/051-open-standards-for-plugins-skills-and-hooks.md).

## What it does

- Validates `plugin.json` and rejects a plugin whose manifest breaks the specification.
- Adds the plugin's skills to the [skill catalog](agent-skills.md) and its MCP servers to the run.
- Runs the plugin's [hooks](lifecycle-hooks.md), when it ships any.
- Reports every item it skipped, and why.

```mermaid
flowchart LR
    Folder["Plugin folder"] --> Manifest{"plugin.json valid?"}
    Manifest -->|"no"| Rejected["Rejected: nothing loads"]
    Manifest -->|"yes"| Parts["skills/ · mcp.json · hooks"]
    Parts --> Skills["Skill catalog"]
    Parts --> Servers["MCP servers (host)"]
    Parts --> Hooks["Hooks (host)"]
```

## Where it runs

`agent-forge run`, `agent-forge chat`, ACP sessions (Studio and editors) and the Python SDK. The hosted service does not load plugins.

## How to use it

Put the plugin folder in `~/.agent-forge/plugins/`, then check it:

```bash
mkdir -p ~/.agent-forge/plugins && cp -r ./devtools ~/.agent-forge/plugins/
agent-forge plugins validate ~/.agent-forge/plugins/devtools
agent-forge plugins list
```

Expected: `✓ devtools (agent-plugins): 1 skills, 1 MCP servers, 0 hooks.` A rejected plugin prints the rule it breaks and exits with code 1.

### A minimal plugin

```text
devtools/
├── plugin.json
├── mcp.json                  # optional
└── skills/
    └── deploy/SKILL.md       # optional, one level deep
```

```json
{
  "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
  "name": "devtools",
  "version": "1.0.0",
  "description": "Deploy helpers"
}
```

### Where plugins are found

| Order | Scope | Folders | Loads |
| --- | --- | --- | --- |
| 1 | User | `~/.agent-forge/plugins/`, `~/.agents/plugins/` | always |
| 2 | Path | each folder in `[plugins] paths` | always |
| 3 | Project | `.agent-forge/plugins/`, `.agents/plugins/` | only with `allow_project = true` |

The first plugin with a name wins. A plugin skill whose name is taken stays reachable as `<plugin>:<skill>`.

### Configuration

```toml
[plugins]                 # user config only; a project file cannot set this section
enabled = true            # AGENT_FORGE_PLUGINS_ENABLED
user = true               # load ~/.agent-forge/plugins and ~/.agents/plugins
allow_project = false     # also load plugins inside the workspace
paths = []                # more plugin folders, or folders that hold plugins
disabled = []             # plugin names to leave unloaded
```

### What Agent Forge reads

| Part | Agent Plugins v1.0.0 | Claude Code layout |
| --- | --- | --- |
| Manifest | `plugin.json` | `.claude-plugin/plugin.json` |
| Skills | `skills/<name>/SKILL.md` | same |
| MCP servers | `mcp.json` (`stdio`, `streamable-http`) | `.mcp.json` |
| Hooks | `io.github.akoita.agent-forge/hooks.json` | `hooks/hooks.json` |
| Variables | `${PLUGIN_ROOT}`, `${PLUGIN_DATA}` | also `${CLAUDE_PLUGIN_ROOT}` |

The specification leaves hooks out of v1, so a v1 plugin carries them in Agent Forge's extension folder (§8). Each plugin's data folder is `~/.agent-forge/plugin-data/<name>/`.

## Security model

- **A project cannot load its own plugins.** Plugin servers and hooks run on your machine, so project plugins stay off until your user config allows them. They are listed as "not loaded".
- **The agent cannot write them.** `.agent-forge/plugins`, `.agents/plugins` and `.agent-forge/hooks.json` are read-only inside the sandbox.
- **Paths stay inside the plugin.** A manifest, skill, command or working folder that resolves outside the plugin root is refused, symlinks included.
- **No host variables.** Only `${PLUGIN_ROOT}` and `${PLUGIN_DATA}` expand. A plugin server starts with a minimal environment, so it cannot name one of your variables and receive it.
- **Remote servers use HTTPS**, a package's `Authorization` header is dropped, and redirects are not followed.
- **Skill scripts run only in the sandbox**, as for any skill. MCP tools go through the approval policy.

## How to test it

```bash
pytest tests/unit/test_plugin_packages.py -v
```

## Limits

- The legacy `sse` transport, and `commands/` and `agents/` in Claude Code plugins, are reported and skipped.
- There is no install command or marketplace: copy or clone the folder.
- Plugin servers start on the host, outside the sandbox, like any configured MCP server.

## Related

- [Open standards conformance](open-standards.md)
- [Extensions, MCP, and model qualification](extensions-and-mcp.md)
- [Configuration](../configuration.md)
