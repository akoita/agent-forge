# Open standards conformance

Agent Forge reads the open formats for agent extensions, so a skill, plugin, hook file or `AGENTS.md` written for another agent works here unchanged. This page states what conforms and what does not. Decision record: [ADR-051](../adr/051-open-standards-for-plugins-skills-and-hooks.md).

| Standard | Version | Support | Guide |
| --- | --- | --- | --- |
| [Agent Skills](https://agentskills.io/specification) | current | Full | [Agent Skills](agent-skills.md) |
| [Agent Plugins](https://agent-plugins.org/specification) | 1.0.0 | Client minimums (§11), skills and MCP | [Plugins](plugins.md) |
| [AGENTS.md](https://agents.md/) | current | Full | below |
| `hooks.json` (Claude Code format) | de facto | Five events, command handlers | [Lifecycle hooks](lifecycle-hooks.md) |
| [Model Context Protocol](https://modelcontextprotocol.io) | 2026-07-28 | Client and server | [Extensions and MCP](extensions-and-mcp.md) |
| [Agent Client Protocol](https://agentclientprotocol.com) | current | Agent side | [ACP and Studio](acp-and-studio.md) |

## Check your own files

```bash
agent-forge skills validate ./my-skill      # Agent Skills front matter and naming
agent-forge plugins validate ./my-plugin    # plugin.json, mcp.json, containment
agent-forge skills list                     # what a run in this folder loads
agent-forge plugins list
agent-forge hooks list
```

Each `validate` command exits with code 1 and names the broken rule. Each `list` command takes `--output-format json`.

## Agent Skills

| Rule | Status |
| --- | --- |
| `name`: 1-64 characters, `a-z 0-9 -`, no leading, trailing or double hyphen, equals the folder name | Checked. Discovery warns and still loads; `validate` fails. |
| `description`: 1-1024 characters | A skill without one is skipped. |
| `license`, `compatibility` (max 500), `metadata` (text to text) | Read and checked. |
| `allowed-tools` (experimental) | Read, not enforced: the approval policy decides. |
| Progressive disclosure | Name and description at start, body on activation, files on request. |

`disable-model-invocation` is the one field read beyond the specification.

## Agent Plugins

| Client rule | Status |
| --- | --- |
| Load a plugin from a directory path (§11.1) | Yes |
| Validate `plugin.json`; reject on violation; report unknown fields (§5) | Yes |
| Ignore `extensions` namespaces not implemented (§8) | Yes |
| Skills in `skills/<name>/SKILL.md`, no deeper search (§7.1) | Yes |
| MCP servers in `mcp.json`: `stdio` and `streamable-http` (§7.2) | Yes. `sse` is optional and not supported. |
| Package paths stay inside the plugin root (§4.1) | Yes |
| `PLUGIN_ROOT`, `PLUGIN_DATA`, single-pass placeholders (§9) | Yes |
| Schemas are not fetched while loading (§10) | Yes: checked in code. |

Agent Forge's extension namespace is `io.github.akoita.agent-forge`. It holds `hooks.json`.

## AGENTS.md

| Rule | Status |
| --- | --- |
| Read `AGENTS.md` at the project root | Yes, also from parent folders up to the git root. A link to a file outside the git root is skipped. |
| Nested files; the closest one to the edited file wins | Yes. A nested file loads when the agent works in its folder, and the prompt says the more specific file wins. |
| The user's request overrides the files | Yes: stated in the prompt block. |
| Run the checks the file lists | The model decides; `--verify-command` enforces one. |

`CLAUDE.md` and `.agent-forge/instructions.md` are read the same way.

## Hooks

No single hooks standard exists, and Agent Plugins v1 leaves hooks out. Agent Forge reads the format most agents share.

| Item | Status |
| --- | --- |
| `SessionStart`, `PreToolUse`, `PostToolUse`, `Stop`, `SessionEnd` | Yes, also as `pre-tool-use` and `preToolUse`. |
| Other events (`UserPromptSubmit`, `Notification`, `PreCompact`, …) | Reported and skipped. |
| `command` handlers, `matcher`, `timeout` | Yes |
| `prompt` and HTTP handlers | Reported and skipped. |
| Standard tool names in matchers and events (`Bash`, `Read`, `Write`, `Edit`, `Grep`, …) | Yes |
| Exit code 2 blocks; `hookSpecificOutput` answers | Yes |

## Related

- [Feature catalog](README.md)
- [Configuration](../configuration.md)
