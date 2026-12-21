# Studio layout, themes and activity bar

Arrange Studio's panes around the agent conversation, pick a light, dark or high-contrast theme, and get both back the next time you open the folder (`available`).

## What it does

- The **activity bar** on the left lists the views: Files, Changes, Agent, Sessions, Terminal, Memory, [Extensions](studio-extensions.md) and Super-Agent, then Focus, Theme, API Keys and Shortcuts. Each button is a toggle: a second click closes its view.
- Three views have no activity bar button because another control already opens them: the action palette (`Ctrl+Shift+P`, shown in the header), **Verification** (the **Verify** pill in the status bar) and **Processes** (the status bar button that appears once the agent starts a server or a background command, or **Show running processes** in the palette).
- Verification and Processes open as a tray docked above the status bar, so they never cover the prompt box. An empty tray says what will show there and offers a button that writes the matching prompt.
- Each icon runs the same action as the command palette, with the same title, shortcut and enabled state. Open views show as pressed, and counts show as badges.
- **Show labels** at the bottom of the bar widens it to show each view's name beside its icon. **Hide labels** goes back to icons only.
- The agent conversation stays the main surface. Files and the editor sit beside it. The Super-Agent chat takes the same place, with the same resizable split.
- The conversation never gets narrower than 460 px. **Sessions** and **Memory** share one side panel beside it, so opening one closes the other.
- The **Files** tree opens with every folder closed, so a large project (build output, dependencies) loads as a short list. The folders of the open file open by themselves; a click opens or closes any folder.
- Drag the handle between panes, or focus it and press the arrow keys, to resize the files pane or the editor.
- **Focus mode** (`Ctrl+Shift+E`) gives the editor most of the width. Press it again to give the room back to the agent.
- **Themes:** Dark, Light and High contrast. **System** (the default) follows the OS light and contrast settings. The editor and terminal follow the theme too.
- Studio saves the layout for each folder on the bridge host, so a reload or a later visit restores it. The theme and the activity bar labels are saved once for every folder.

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
| **Theme** button in the activity bar | Step through System, Dark, Light and High contrast |
| **Show labels** / **Hide labels** in the activity bar | Show or hide view names beside the icons |

In the command palette, **Theme: Light** (and the others) picks one directly.

Saved values and their ranges:

| Field | Range | Default |
| --- | --- | --- |
| `editorWidth` | 20–70 % | 40 |
| `explorerWidth` | 160–480 px | 240 |
| `explorerCollapsed` | true or false | false |
| `threadPaneWidth` | 25–75 % (open thread beside the Super-Agent chat) | 50 |
| `focus` | `agent` or `editor` | `agent` |
| `theme` | `system`, `dark`, `light` or `contrast` | `system` |
| `activityExpanded` | true or false | false |
| `notifications` | true or false (shared by every folder) | false |

The bridge refuses values outside these ranges with `422`. A damaged file falls back to the defaults.


## Previewing Markdown

A `.md` tab opens rendered. Switch views with the **Edit**, **Split** and **Preview** buttons beside **Save**, or press `Ctrl+Shift+V` (`Cmd+Shift+V` on macOS) to flip between source and preview. The view applies to every Markdown tab.

- **Split** shows the source beside a live preview that follows your typing and the editor's scroll position.
- The preview renders GitHub Flavored Markdown: tables, fenced code with a **Copy** button, task lists, strikethrough, footnotes and autolinks.
- A relative link opens that workspace file in a tab. A `#heading` link scrolls the preview. `http(s)` and `mailto` links open in a new browser tab.
- Relative images load through `GET /workspace/image` (PNG, JPEG, GIF, WebP, AVIF, BMP, ICO and SVG, up to 10 MB).

Safety rules:

- Raw HTML in the file is dropped, never injected, and `javascript:` or other unknown link schemes render as plain text.
- Remote images are not fetched, so a README cannot track who opens it and Studio's CSP stays strict. They show as an **[image: alt]** link instead.
- Paths that leave the workspace are not resolved. The image route serves files with a sandboxing CSP and `nosniff`, so an SVG opened directly cannot run script.

## How to test it

```bash
pytest tests/unit/test_studio_layout.py
(cd apps/studio && npm run build && npx playwright test e2e/layout.spec.ts e2e/themes.spec.ts e2e/dialogs.spec.ts)
```

`layout.spec.ts` runs keyboard only, at 1280 and 1920 px. `themes.spec.ts` compares each theme with its screenshot in `e2e/__screenshots__/`. `dialogs.spec.ts` does the same for the welcome screen, folder picker and API keys dialog. After an intended visual change, delete the old PNG and refresh it with `npx playwright test <spec> --update-snapshots`. CI has neither Inter nor JetBrains Mono, so render baselines without those fonts.

## For contributors

Every colour is a token in `apps/studio/src/theme/tokens.css`; `styles.css` names none. Spacing (4 px grid), type sizes, radius and elevation are tokens too. The `--status-*` colours are reserved for run evidence: verified, failed, pending and needs approval. `--accent-soft-*` marks a selected view, and `--motion-*` sets transition timing. The visual design follows a December 2026 redesign made with [Stitch](https://stitch.google.com), a Google Labs project: one blue accent, tonal surfaces with 1 px borders, and monospace for paths, commands and numbers.

Dialogs share one frame from `DialogHeader.tsx` and the `.dialog-*` classes: an elevated header with an icon, the title, an Esc hint and a close button, then a scrolling body and an elevated footer for the main action. Use it for any new dialog.

## Limits

- The layout follows the folder, not the browser. Two tabs on the same folder share one layout, and the last change wins.
- The terminal, memory and Super-Agent panels open and close per visit. Only pane sizes, focus mode, the theme and the activity bar labels are saved. Before you connect, Studio follows the OS theme.

## Related

- [Studio command palette and shortcuts](studio-command-palette.md)
- [ACP and Studio](acp-and-studio.md)
