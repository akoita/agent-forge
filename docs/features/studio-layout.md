# Studio layout and activity bar

Arrange Studio's panes around the agent conversation, and get the same layout back the next time you open the folder (`available`).

## What it does

- The **activity bar** on the left lists every view as an icon: Files, Search, Changes, Agent, Terminal, Runs, Ports, Memory and Super-Agent, then Focus, API Keys and Shortcuts.
- Each icon runs the same action as the command palette, with the same title, shortcut and enabled state. Open views show as pressed, and counts show as badges.
- The agent conversation stays the main surface. Files and the editor sit beside it.
- Drag the handle between panes, or focus it and press the arrow keys, to resize the files pane or the editor.
- **Focus mode** (`Ctrl+Shift+E`) gives the editor most of the width. Press it again to give the room back to the agent.
- Studio saves the layout for each folder on the bridge host, so a reload or a later visit restores it.

## Where it runs

Agent Forge Studio (`agent-forge studio`). Studio keeps nothing in browser storage. The bridge saves layouts in `~/.agent-forge/studio-layout.json`, or in the file named by `AGENT_FORGE_STUDIO_LAYOUT_FILE`.

```mermaid
sequenceDiagram
    participant S as Studio
    participant B as Bridge
    participant F as studio-layout.json
    S->>B: GET /settings/layout (folder opens)
    B->>F: read layout for the folder
    B-->>S: layout, or null for defaults
    Note over S: you resize or toggle focus
    S->>B: POST /settings/layout (400 ms after the last change)
    B->>F: atomic rewrite, keeps the 200 most recent folders
```

## How to use it

| Key | Action |
| --- | --- |
| `Ctrl+B` | Show or hide files |
| `Ctrl+Shift+E` | Focus the editor, or focus the agent again |
| `←` `→` on a pane handle | Resize by 16 px (files) or 2% (editor) |
| `Home` on a pane handle, or double-click it | Default size |

Saved values and their ranges:

| Field | Range | Default |
| --- | --- | --- |
| `editorWidth` | 20–70 % | 40 |
| `explorerWidth` | 160–480 px | 240 |
| `explorerCollapsed` | true or false | false |
| `focus` | `agent` or `editor` | `agent` |

The bridge refuses values outside these ranges with `422`. A damaged file falls back to the defaults.

## How to test it

```bash
pytest tests/unit/test_studio_layout.py
(cd apps/studio && npm run build && npx playwright test e2e/layout.spec.ts)   # keyboard only, at 1280 and 1920 px
```

## Limits

- The layout follows the folder, not the browser. Two tabs on the same folder share one layout, and the last change wins.
- The terminal, memory and Super-Agent panels open and close per visit. Only pane sizes and focus mode are saved.

## Related

- [Studio command palette and shortcuts](studio-command-palette.md)
- [ACP and Studio](acp-and-studio.md)
