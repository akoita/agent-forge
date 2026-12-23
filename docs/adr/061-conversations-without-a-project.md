# ADR-061: A conversation without a project works in a folder Studio owns

- **Status:** Accepted
- **Date:** 2026-12-23
- **Deciders:** `@akoita`
- **Builds on:** [ADR-038](038-multi-project-studio.md)

## Context

Studio needed an open folder before a conversation could start. Questions and quick ideas have no folder, so users had to pick an unrelated project or create an empty one.

Sessions, sandboxes, checkpoints, approvals and the Super-Agent are all built on a folder.

## Decision

1. **Studio owns one folder for these conversations.** It opens like any project, and Studio labels it **No project**. Everything built on a folder works there unchanged.
2. **The isolation is the same.** The sandbox mounts only that folder, with the same approvals and network rules. The folder is readable by the user only.
3. **It stays out of `~/.agent-forge`.** That folder holds keys, and no sandbox mounts it. The default is `~/.local/share/agent-forge/no-project`.
4. **It is where Studio starts.** With no project open, Studio opens on an empty conversation here, so a new user has a prompt box at once. It closes by itself if a project opens before anything was written. With a project open, **Start without a project** gives a new conversation. The folder never shows as a recent project.

## Alternatives

| Option | Why not |
| --- | --- |
| Sessions with no folder at all | Every tool, checkpoint and sandbox would need a second path with weaker guarantees. |
| A chat without tools | The agent could not write or run a small script, which is a common reason to ask. |
| One folder for each conversation | Each one would be its own project, with its own tab and session list. |
| The home folder | The agent would read every file the user has. |

## Consequences

- These conversations share files and memory with each other, as conversations in one project do. A file one of them saves, such as `AGENTS.md`, is read by the next.
- A conversation cannot move to a project. The user creates a folder and starts there.
