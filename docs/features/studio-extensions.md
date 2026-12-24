# Skills, plugins and hooks in Studio

See which skills, plugins and hooks the agent loads for the open folder, and run a skill by name from the prompt box (`available`).

## What it does

- The **Extensions** view lists what the bridge loads for the open folder, in three tabs: **Skills**, **Plugins** and **Hooks**. The open tab shows its count. A fourth tab, **Connections**, manages the services your agents may use ([guide](connections.md)).
- A skill row shows its name, where it comes from (project, user or a plugin) and its description. **Use** writes `/<skill-name> ` into the prompt box. **Open** opens a project skill's `SKILL.md` in the editor.
- A plugin row shows its version, layout, and the skills, MCP servers and hooks it brings. Anything the loader skipped is listed under the row with the reason.
- A hook row shows the event, the tools it matches, its command and the file or plugin it comes from.
- Plugins and hook files in the folder that are **not loaded** appear in a notice with the setting that allows them. Studio never changes that setting for you.
- Typing `/` in the prompt box lists the folder's skills after the built-in commands, marked **Skill**. Sending `/<skill-name> your request` loads that skill's instructions for the turn.

The view opens in the side panel that Sessions and Repo memory share, so it adds no bar. The visual design follows the Studio redesign made with [Stitch](https://stitch.google.com), a Google Labs project.

## Where it runs

Agent Forge Studio, on every execution target. The list is read on the bridge host by the same loaders the agent uses, so the view and the agent agree.

```mermaid
flowchart LR
    P[Extensions view] -->|GET /workspace/extensions| B[Bridge]
    B --> L[Skill, plugin and hook loaders]
    C[Prompt box] -->|"/skill-name request"| B
    B -->|skill instructions + request| A[Agent turn]
```

## How to use it

| Action | Result |
| --- | --- |
| **Extensions** in the activity bar, or **Show skills, plugins, hooks and connections** in the palette | Open or close the view |
| **Use** on a skill | Put `/<skill-name> ` in the prompt box, ready for your request |
| Type `/` in the prompt box | Pick a command or a skill with the arrow keys and `Enter` |
| **Reload** in the view | Read the folder again after you add or change a skill, plugin or hook file |

To add something to the lists, follow [Agent Skills](agent-skills.md), [Plugins](plugins.md) or [Lifecycle hooks](lifecycle-hooks.md).

## How to verify it

```bash
pytest tests/unit/test_acp_extensions.py -v
cd apps/studio && npx vitest run src/__tests__/ExtensionsPanel.test.tsx && npx playwright test e2e/extensions.spec.ts
```

The same lists are available without Studio: `agent-forge skills list`, `agent-forge plugins list` and `agent-forge hooks list`.

## Limits

- The Skills, Plugins and Hooks tabs are read-only. Install, remove, enable and allow happen in files and in your user config.
- A skill with the name of a built-in command (`/plan`, `/compact`, and so on) is listed but not offered as a slash command. The model can still load it.
- The Super-Agent's own chat offers no skill commands and runs no hooks. Its threads do.
- Hook decisions are not shown in the timeline yet, beyond the tool error the model reads.

## Related

- [Open standards conformance](open-standards.md)
- [Studio layout, themes and activity bar](studio-layout.md)
- ACP: skills arrive in `available_commands_update` with `_meta.agentForge.kind = "skill"`.
