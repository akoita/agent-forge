# Studio command palette and shortcuts

Run any Studio action by name, and find what happened in your conversations, without the mouse (`available`).

## What it does

- **Ctrl+Shift+P** (**⌘⇧P** on macOS) opens the command palette. It lists every action Studio has: files, the agent, views, settings and the session.
- Type to filter. Disabled actions are hidden, such as **Save file** with no file open.
- With a query, the palette also searches this conversation's prompts, the commands the agent ran, the files it read or edited, and your other conversations.
- **Help: Keyboard shortcuts** lists every bound key, from the same registry. It is also in the **Help** menu.

## Where it runs

Agent Forge Studio (`agent-forge studio`), in the browser. No server call is needed. History comes from the conversation Studio already shows.

## How to use it

```mermaid
flowchart LR
    A[Ctrl+Shift+P] --> B[Type]
    B --> C{Pick a result}
    C -->|Action| D[Runs it]
    C -->|File| E[Opens it]
    C -->|Prompt or command| F[Puts it in the prompt box to edit and send]
    C -->|Conversation| G[Switches to it]
```

| Key | Action |
| --- | --- |
| `Ctrl+Shift+P` | Show all actions |
| `Ctrl+P` | Go to file |
| `Ctrl+S` | Save file |
| `Ctrl+L` | Focus the prompt box |
| `` Ctrl+` `` | Show or hide the terminal |
| `Ctrl+Shift+V` | Toggle Markdown preview |
| `Ctrl+B` | Show or hide files |
| `Ctrl+Shift+S` | Show or hide sessions |
| `Ctrl+Shift+E` | Focus the editor, or focus the agent again |

- In the palette, `↑` and `↓` move, `Enter` runs, and `Esc` closes.
- A history search needs every word you type, in any order. For example, `app src` finds `src/app.py`.
- A command the agent ran comes back as ``Run `<command>` `` in the prompt box, so you can ask again or edit it first.

## How to test it

```bash
(cd apps/studio && npx vitest run src/__tests__/actions.test.ts)
(cd apps/studio && npm run build && npx playwright test e2e/palette.spec.ts)   # opens the terminal, the shortcuts view and a file from the palette only
```

## Limits

- Shortcuts cannot be rebound yet.
- History covers the open conversation's timeline. Other conversations are searched by title only.
- Inside the code editor, the editor's own keys win where they overlap. `Ctrl+/` stays the editor's comment toggle.

## Related

- [Working with the agent in Studio](studio-agent-workflow.md)
- [Following the agent's turn](studio-turn-timeline.md)
- [Studio layout, themes and activity bar](studio-layout.md)
