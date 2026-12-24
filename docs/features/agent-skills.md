# Agent Skills

Agent Forge loads skills written to the open [Agent Skills specification](https://agentskills.io/specification): a folder with a `SKILL.md` file, plus optional `scripts/`, `references/` and `assets/`. The same skills work in Claude Code, Codex and other supporting tools.

## What it does

- Finds skill folders at run start and lists each skill's name and description to the model.
- Loads a skill's instructions only when the model or you choose that skill.
- Reads bundled files on request, and runs bundled scripts only inside the sandbox.

```mermaid
flowchart LR
    Start["Run starts"] --> Scan["Scan skill folders"]
    Scan --> Catalog["activate_skill tool lists\nname + description"]
    Catalog -->|"model picks a skill"| Body["Tool returns SKILL.md body\nand a list of bundled files"]
    Body -->|"model asks for a file"| File["Tool returns that file"]
    Body -->|"model runs a script"| Shell["Shell tool in the sandbox\n(ApprovalGate applies)"]
```

## Where it runs

`agent-forge run`, `agent-forge chat`, and ACP sessions (Studio and editors). The hosted service does not load skills yet.

## How to use it

Put a skill in one of the folders below, then start a run as usual.

```bash
mkdir -p .agents/skills/release-notes
cat > .agents/skills/release-notes/SKILL.md <<'EOF'
---
name: release-notes
description: Write release notes from the git log. Use when asked for a changelog or release notes.
---
Group commits by type and write one line per user-visible change.
EOF
agent-forge run --task "Write release notes for the last 10 commits" --repo .
```

In `agent-forge chat`, `/skills` lists what was found and `/<name> [request]` loads a skill yourself, as in Studio. Use `/skill <name> [request]` for a skill named like a chat command. From a shell, `agent-forge skills list` shows the same list, and `agent-forge skills validate <folder>` checks a skill against every rule of the specification (exit code 1 on a problem).

### Discovery order

Folders are scanned in this order. When two skills share a name, the first one wins and the other is reported as shadowed.

| Order | Scope | Folders |
| --- | --- | --- |
| 1 | Project (the workspace) | `.agent-forge/skills/`, `.agents/skills/`, `.claude/skills/` |
| 2 | User (home directory) | `~/.agent-forge/skills/`, `~/.agents/skills/`, `~/.claude/skills/` |
| 3 | Extra | each folder in `[skills] extra_dirs` |
| 4 | Plugin | `skills/` of each enabled [plugin](plugins.md) |

### Front matter

| Field | Effect |
| --- | --- |
| `name`, `description` | Shown to the model. A skill without a description is skipped. |
| `disable-model-invocation: true` | Hidden from the model; load it with `/skill`. |
| `compatibility` | Shown with the instructions when the skill loads. |
| `license`, `metadata` | Read and listed by `agent-forge skills list --output-format json`. |
| `allowed-tools` | Read but not enforced. Approval policy still applies. |

Parsing is lenient, as the spec's [client guide](https://agentskills.io/client-implementation/adding-skills-support) recommends. A name that breaks the naming rules loads with a warning, and an unquoted value with a colon is retried as a quoted string.

### Configuration

```toml
[skills]
enabled = true      # AGENT_FORGE_SKILLS_ENABLED
project = true      # AGENT_FORGE_SKILLS_PROJECT: load skills from the workspace
user = true         # AGENT_FORGE_SKILLS_USER: load skills from your home directory
extra_dirs = []     # more folders that hold skill subfolders
```

## Security model

- **Instructions are untrusted text.** Project skills come from the repository, like `AGENTS.md`. Set `project = false` for a repository you do not trust.
- **Nothing runs on the host.** Agent Forge reads skill files on the host, confined to the skill's folder. Scripts run only through the shell tool in the sandbox, under the approval mode in force.
- **User skills are copied, not mounted.** When a skill outside the workspace has a `scripts/` folder, it is copied into the sandbox's temporary directory on first load (2 MB limit). Your home directory is never mounted.
- **No catalog without skills.** With no skills found, the `activate_skill` tool is not registered and the first request is unchanged.

## How to test it

```bash
pytest tests/unit/test_skills_loader.py -v
```

`test_bodies_add_no_tokens_to_first_request` checks that skill bodies stay out of the first request.

## Limits

- Only immediate subfolders of each skills folder are scanned.
- Context compaction keeps skill instructions out of tool-result pruning, but a long session can still summarize them away. The model is told to load the skill again in that case.

## Related

- [Skills, plugins and hooks in Studio](studio-extensions.md): the list, and `/<skill-name>` in the prompt box
- [Plugins](plugins.md) and [open standards conformance](open-standards.md)
- [Extensions, MCP, and model qualification](extensions-and-mcp.md)
- [Configuration](../configuration.md)
- [Live check, December 2026](../eval/agent-skills-2026-12.md)
