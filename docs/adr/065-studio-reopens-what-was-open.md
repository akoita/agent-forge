# ADR-065: Studio opens again what was open

- **Status:** Accepted
- **Date:** 2026-12-23
- **Deciders:** `@akoita`
- **Amends:** [ADR-038](038-multi-project-studio.md), which kept open projects in memory only

## Context

After a restart, Studio opened on an empty conversation. The user had to find each project and conversation again. The desktop app now restarts by itself to update ([ADR-062](062-desktop-app-updates-on-one-click.md)), so this happened on every update.

The page cannot remember them: Studio keeps nothing in browser storage, and the desktop window forgets its storage when it closes.

## Decision

1. **The bridge saves what is open:** the projects, the one on screen, and the conversation each one shows. The file is `~/.agent-forge/studio-open-projects.json`, which no sandbox mounts. It holds paths and conversation ids, never content.
2. **The page reports what it shows** with `POST /workspace/projects/shown`. The bridge saves at each change, not at exit, so a crash loses nothing.
3. **Every start restores them,** in the desktop app and in a browser. A folder that no longer exists is skipped. A conversation that was archived or deleted gives way to the project's newest one.
4. **`--workspace` opens that folder only.** It is an explicit choice, so that Studio neither restores nor overwrites the saved projects.

```mermaid
sequenceDiagram
    participant P as Studio page
    participant B as Bridge
    participant F as Saved file
    P->>B: open or close a project, show a conversation
    B->>F: save what is open
    Note over B: Studio restarts
    F->>B: folders that still exist
    B->>P: projects, the one on screen, each conversation
```

## Alternatives

| Option | Why not |
| --- | --- |
| Restore only after an update | A normal restart loses the same place, and one mechanism covers both. |
| Browser storage | Each start of the desktop app uses a new port, so it is a new site to the browser. |
| Save when Studio stops | A crash, a power cut or a killed process would lose it. |
| Show each project's newest conversation | The user may have been reading an older one. |

## Consequences

- Two Studios without `--workspace` at the same time share the file, and the last change wins.
- Open editor tabs and terminals are not restored.
- An update from a version without this has nothing saved, so the first restart after it still opens empty.
