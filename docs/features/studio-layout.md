# Studio layout, themes and activity bar

Arrange Studio's panes around the agent conversation, pick a light, dark or high-contrast theme, and get both back the next time you open the folder (`available`).

## What it does

The window has three zones, and each control sits beside what it opens:

| Zone | What it holds | Where you open it |
| --- | --- | --- |
| Conversation | One chat for the Agent and the [Super-Agent](studio-super-agent.md); the switch in the prompt box picks who takes the next message. It is the main surface and never gets narrower than 460 px. | Top of the activity bar |
| Side panel | One of Sessions, Files, Memory or [Extensions](studio-extensions.md). Opening one replaces the other. | Activity bar, under the divider |
| Right column | Open files, the changes to review, an app preview or the terminal | **Changes** and **Terminal** at the top right |

- One thin bar runs across the top: projects, branch, the open chat's controls, then the view buttons. The conversation starts right under it. On windows up to 1500 px wide, the view buttons show icons only; hover one for its name and shortcut.
- Each column has at most one header above its content. **Save** and **Revert** show only when the file has unsaved edits. **Changes** hides the file tabs until you close it. Errors and notices float over the page instead of adding a bar.
- Each button is a toggle and runs the same action as the command palette, with the same shortcut. Open views show as pressed, and counts show as badges.
- **Settings**, at the foot of the activity bar, holds the theme, API keys and **Disconnect**. In the [desktop app](studio-desktop.md) it also holds updates and **Quit**.
- **Help**, above **Settings**, opens the [user guide](../guide/README.md), the keyboard shortcuts, the release notes and a problem report. **About Agent Forge Studio** shows the version that runs, and **Copy details** copies it for a bug report.
- **Collapse** and **Expand**, above **Help**, switch the activity bar between icons and names. The first button of the top bar (`Ctrl+Shift+B`) hides the whole bar and brings it back. While it is hidden, that button shows how many things need you.
- **Actions**, the magnifier in the top bar (`Ctrl+Shift+P`), searches everything Studio can do. The **+** after the project tabs opens another folder.
- **Threads** in the top bar holds everything about threads: the list with its counts, swarms and the thread settings. With the Super-Agent chosen, **Thread settings** under the prompt box opens that same panel. Its number is what needs you, the same as on the **Chat** button.
- One pill beside **Changes** says **Running** while the open chat works, then how the turn was checked. Click it for the log.
- The status bar shows only what needs a look: problems in open files, running servers and **Processes**. With none of these and no file open, it is not there. A message about your last action leaves after 6 seconds.
- Verification and Processes open as a tray docked above the status bar, so they never cover the prompt box. An empty tray says what will show there and offers a button that writes the matching prompt.
- Until a folder is open, only the getting-started steps show, and the chat and panel buttons are off. The steps stay until the first conversation starts. The terminal fills the right column when nothing else is open in it.
- To copy and paste in the terminal, right-click, or use the keys:

  | System | Copy the selection | Paste |
  | --- | --- | --- |
  | Windows | `Ctrl+C` or `Ctrl+Shift+C` | `Ctrl+V` or `Ctrl+Shift+V` |
  | Linux | `Ctrl+Shift+C` | `Ctrl+Shift+V` |
  | macOS | `Cmd+C` | `Cmd+V` |

  `Ctrl+C` with nothing selected stops the running command.
- When its sign-in expired, the terminal signs in again by itself. If it still cannot connect, it says so and offers **Reconnect**.
- The **Files** tree opens with every folder closed, so a large project (build output, dependencies) loads as a short list. The folders of the open file open by themselves; a click opens or closes any folder.
- Drag the handle between panes, or focus it and press the arrow keys, to resize the files pane or the editor.
- **Focus mode** (`Ctrl+Shift+E`, or the split icon at the top right) gives the editor most of the width. Press it again to give the room back to the agent.
- **Themes:** Dark, Light and High contrast. **System** (the default) follows the OS light and contrast settings. The editor and terminal follow the theme too.
- Studio saves the layout for each folder on the bridge host, so a reload or a later visit restores it. The theme and the state of the activity bar are saved once for every folder.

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
| **Settings** > **Theme** | Pick System, Dark, Light or High contrast |
| **Expand** or **Collapse** on the activity bar | Show or hide view names beside the icons |
| First button of the top bar, or `Ctrl+Shift+B` | Hide or show the activity bar |

In the command palette, **Theme: Light** (and the others) picks one directly.

Saved values and their ranges:

| Field | Range | Default |
| --- | --- | --- |
| `editorWidth` | 20–70 % | 40 |
| `explorerWidth` | 160–480 px | 240 |
| `explorerCollapsed` | true or false | false |
| `threadPaneWidth` | 25–75 % (open thread beside the chat) | 50 |
| `focus` | `agent` or `editor` | `agent` |
| `theme` | `system`, `dark`, `light` or `contrast` | `system` |
| `activityExpanded` | true or false | false |
| `notifications` | true or false (shared by every folder) | false |

The bridge refuses values outside these ranges with `422`. A damaged file falls back to the defaults.


## Previewing Markdown

A `.md` tab opens rendered. Switch views with the **Edit**, **Split** and **Preview** buttons beside the tabs, or press `Ctrl+Shift+V` (`Cmd+Shift+V` on macOS) to flip between source and preview. The view applies to every Markdown tab.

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

Every colour is a token in `apps/studio/src/theme/tokens.css`; `styles.css` names none. Spacing (4 px grid), type sizes, radius and elevation are tokens too. The `--status-*` colours are reserved for run evidence: verified, failed, pending and needs approval. `--accent-soft-*` marks a selected view, and `--motion-*` sets transition timing. The visual design follows a December 2026 redesign made with [Stitch](https://stitch.google.com), a Google Labs project: one blue accent, tonal surfaces with 1 px borders, and monospace for paths, commands and numbers. Every column header uses `--header-height`, so they line up. `HeaderSlotContext` (`src/state/headerSlot.ts`) is where the open chat puts its header in the top bar; do not add a second row above a pane's content.

Dialogs share one frame from `DialogHeader.tsx` and the `.dialog-*` classes: an elevated header with an icon, the title, an Esc hint and a close button, then a scrolling body and an elevated footer for the main action. Use it for any new dialog.

## Limits

- The layout follows the folder, not the browser. Two tabs on the same folder share one layout, and the last change wins.
- The terminal and memory panels open and close per visit. Only pane sizes, focus mode, the theme and the state of the activity bar are saved. Before you connect, Studio follows the OS theme.

## Related

- [Studio command palette and shortcuts](studio-command-palette.md)
- [ACP and Studio](acp-and-studio.md)
