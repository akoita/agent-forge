# ADR-070: Stop ends the running command

- **Status:** Accepted
- **Date:** 2026-12-24
- **Deciders:** `@akoita`

## Context

A command may run for 30 minutes ([ADR-066](066-checks-get-time-and-a-timeout-keeps-the-work.md)). Stop ended a model call at once, but waited for a running command. In the Docker sandbox, a command that reached its time limit even kept running in the container.

## Decision

1. **Stop cancels the running tool call.** The agent loop does it, so Studio, the terminal chat and Super-Agent threads behave the same. The final check of a run stops too.
2. **The sandbox kills the command and every process it started,** and so does the time limit. Commands started with `shell_start` keep running, because they have their own Stop.
3. **The call gets a result:** what it printed so far, and that it was stopped. Calls of the same step that never ran get one too, because providers refuse a conversation with an unanswered call.
4. **A tool that is worse half done asks for time.** `Tool.stop_grace_seconds` lets a file write, a Git command or a deployment finish. The default is 0.

| Sandbox | How it finds the processes |
| --- | --- |
| Native, Linux | Freezes bubblewrap, lists its descendants, kills all of them |
| Native, macOS | Lists the process tree and group, then kills them |
| Docker, remote | Each command has an id in its environment, which its children inherit. A second command kills the processes that carry it, and the sessions they lead |

```mermaid
sequenceDiagram
  participant U as User
  participant L as Agent loop
  participant S as Sandbox
  L->>S: run the command
  U->>L: Stop
  L->>S: cancel
  S->>S: kill the command and its children
  S-->>L: ended
  L->>L: record the output so far, end the turn
```

## Alternatives considered

| Alternative | Why not |
| --- | --- |
| Stop the whole sandbox | It loses running servers and the warm sandbox, and the next message waits for a new one. |
| Ask the command to end first (`SIGTERM`) | A build tool may ignore it or take long. Stop must be sure and quick. |
| Kill the process group | A child can leave its group. |

## Consequences

- Files the command changed before the stop stay changed. Rewind takes them back.
- In Docker and remote sandboxes, a command that is only `env -i program` drops its id and is not found. It ends with the sandbox.
