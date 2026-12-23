# ADR-061: A conversation without a project works in a folder Studio owns

- **Status:** Accepted
- **Date:** 2026-12-23
- **Deciders:** `@akoita`
- **Builds on:** [ADR-038](038-multi-project-studio.md)

## Context

Studio needed an open folder before a conversation could start. Questions and quick ideas have no folder, so users had to pick an unrelated project or create an empty one.

Sessions, sandboxes, checkpoints, approvals and the Super-Agent are all built on a folder.

A conversation also has to be kept, found, put away and removed. The first version, which was never released, gave them all one shared folder. Files and memory then leaked from one conversation into the next, and none could be deleted or continued as a project.

## Decision

1. **Each conversation has its own folder.** Studio creates `~/.local/share/agent-forge/conversations/<session id>` with the conversation. Files, memory, checkpoints, terminal and Super-Agent threads work there unchanged. A fork gets a copy.
2. **The isolation is the same as in a project.** The sandbox mounts only that folder, with the same approvals and network rules. Only the user can read it, and the same holds for saved messages, checkpoints and run logs.
3. **It stays out of `~/.agent-forge`.** That folder holds keys, and no sandbox mounts it.
4. **Messages stay in the one session store.** Conversations with and without a project are saved, resumed and searched the same way. Studio lists those without a project under one **Conversations** tab.
5. **The user decides how long one is kept.** Archive takes it out of the list and deletes nothing. Delete removes the messages, files, checkpoints and run logs, after a confirmation. Nothing is deleted automatically.
6. **A conversation can become a project.** Move copies its files into a folder the user picks, then carries on there. It refuses if a name is already taken, never follows links, and leaves both sides as they were when it fails.
7. **It is where Studio starts.** With nothing to [open again](065-studio-reopens-what-was-open.md), Studio opens on an empty conversation, so a new user has a prompt box at once. It closes by itself if a project opens before anything was written.

```mermaid
stateDiagram-v2
    [*] --> Listed: first message
    Listed --> Archived: Archive
    Archived --> Listed: Restore
    Listed --> Project: Move to a project
    Listed --> [*]: Delete
    Archived --> [*]: Delete
```

## Alternatives

| Option | Why not |
| --- | --- |
| Sessions with no folder at all | Every tool, checkpoint and sandbox would need a second path with weaker guarantees. |
| A chat without tools | The agent could not write or run a small script, which is a common reason to ask. |
| One folder shared by all of them | One conversation's files and memory reach the next, and deleting one cannot remove its files. |
| Delete after a set time | Losing a conversation is worse than keeping one. The user can delete it. |
| The home folder | The agent would read every file the user has. |

## Consequences

- A conversation knows nothing of the others. To share files or memory between conversations, use a project.
- Folders add up until the user deletes conversations.
- The undo history of file changes stays behind when a conversation moves; the project starts its own.
