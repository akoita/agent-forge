# RFC 013 — Super-Agent Threads in the Core

**Status:** Accepted and built · 2026-12-23. The move ([#819](https://github.com/akoita/agent-forge/pull/819)), the folder lock ([#820](https://github.com/akoita/agent-forge/pull/820)) and the terminal commands ([#822](https://github.com/akoita/agent-forge/pull/822)) are merged. Two things are not built: swarms have no terminal command, and `agent-forge super run` still uses the older ticket runtime.
**Related:** [ADR-063](../adr/063-features-in-the-core-interfaces-stay-thin.md) (thin interfaces), [RFC-006](006-super-agent-session-supervisor.md) (the Super-Agent), [ADR-058](../adr/058-one-chat-with-a-role-per-turn.md) (one chat, a role per turn)

**Reader:** a contributor who moves, reviews or extends the Super-Agent.

**Recommendation:** move the thread, swarm and supervisor code from `agent_forge/acp/` to a core package, `agent_forge/super_agent/`. Let one program at a time run a folder's threads. Then give terminal chat the same Super-Agent through three commands.

## Problem

Only Studio can use Super-Agent threads, although nothing in them is about a screen.

| Today | Effect |
| --- | --- |
| About 9,000 lines of thread, swarm and supervisor code sit in `agent_forge/acp/` | The terminal may not import them ([boundary check](../../scripts/check_boundaries.py)) |
| `agent-forge super run` uses the older ticket runtime directly | No chat, steering, apply, undo or thread network requests in the terminal |
| Running threads are known only to the program that started them | A second program shows them as "Stopped when Studio closed", and a message to one starts it twice |

The last row already happens with two Studio windows started separately. It must be fixed before a terminal can join.

## Proposal

```mermaid
flowchart LR
  ST[Studio<br/>cards, panels, HTTP routes] --> SA
  CLI[Terminal chat<br/>commands, printed cards] --> SA
  subgraph SA[Core: super_agent]
    T[Super-Agent turn<br/>prompt, tools, approvals] --> S[Threads and swarms<br/>start, steer, land, undo]
    S --> L[Folder lock<br/>one program runs threads]
  end
  SA --> W[Workers in their own worktrees]
  SA --> G[(Thread ledger<br/>shared by all)]
```

### 1. What moves

| Part | Goes to |
| --- | --- |
| `super_threads`, `super_thread_*`, `super_dispatch`, `super_inbox`, `thread_*` | `super_agent/` |
| `super_swarms`, `super_swarm_*`, `swarm_*` | `super_agent/`, with their file names, so the move reads as renames |
| `supervisor`, `supervisor_files`, `turn_roles`, and the turn itself (`_run_supervisor_turn` in `acp/server.py`) | `super_agent/` |
| `checkout_git`, `checkout_snapshot`, `shadow_repo` | `super_agent/`, imported by Studio where it uses them |
| HTTP routes (`ws_super_routes`), cards, layout, session storage for editors | stay in `acp/` |

The move is small in risk: these files already call only each other. Two imports point back at Studio and need splitting first: the model list (`acp/protocol.py`) and safe file reads (`acp/workspace.py`).

The package is imported only when used, and the Super-Agent stays experimental ([ADR-032](../adr/032-evidence-gated-orchestration-and-core-package-boundary.md)). No old import path is kept, because `agent_forge.acp` is not a public API.

### 2. One program runs a folder's threads

The first program that starts, steers or lands a thread takes a lock file next to the folder's ledger. The operating system releases it when the program ends, even after a crash. Native Windows has no such lock in Python's standard library, so there the rule is not enforced; the supported setup, WSL, has it.

| Without the lock, a program can | It cannot |
| --- | --- |
| List threads, read their conversation and diff, see that they run elsewhere | Start, message, stop, apply or merge one. It says which program holds the folder |

A thread counts as stopped only when no program holds the lock. The lock is given up once no thread is running, so closing Studio is not needed to continue in the terminal.

### 3. The terminal

| Command | What it does |
| --- | --- |
| `/super <request>` | The Super-Agent takes this one message, in the same conversation |
| `/threads` | Lists the threads with their status and result |
| `/threads <id>` | Shows one: its check, diff summary and last messages |
| `/threads <id> apply`, `merge`, `pr`, `stop` or `say <text>` | Acts on it, with the same rules as Studio's buttons |

- **Approvals** use the gate that both interfaces share. Landing asks each time once the Agent has taken a turn in the chat, as in Studio.
- **Live status** prints one line when a thread finishes or needs you.
- **Leaving** with threads still running asks whether to wait or stop them. A script with nobody to answer waits.
- **Not in the terminal:** split views and live diffs. They are display, so they stay in Studio.

## Alternatives

| Option | For | Against |
| --- | --- | --- |
| **Move, lock, then commands** (recommended) | One implementation; each step can be reviewed and reverted alone | A large rename in the first step |
| Let the terminal call a running Studio over HTTP | No move; one program owns the threads | The terminal would need Studio running, which breaks "the CLI works the same way" |
| Extend `agent-forge super run` | No move | Two implementations of steering, landing and undo |
| A background service that owns threads | Threads outlive both programs | A new daemon to start, secure and update; can come later behind the same lock |

## Delivery

One pull request each, in this order:

1. **Move.** No behavior change. The existing thread, swarm and Studio tests prove it.
2. **Lock.** Tests use two real processes on one folder, including one that is killed.
3. **Terminal.** `/super` and `/threads`, tested with scripted models and real worktrees.

`agent-forge super run` keeps working on the same ledger. Whether it should start threads instead is decided after step 3.
Each step can be reverted by itself: the ledger's format does not change.

## Risks

| Risk | Answer |
| --- | --- |
| The rename conflicts with other open work | Merge it on a quiet day; it changes imports, not logic |
| A lock on a network folder is unreliable | The ledger is in the user's home folder by default, not in the project |
| A lock is left behind | The operating system owns it, so there is no file to clean up by hand |
| Core grows | It is a separate package that nothing loads until used, and `check_module_size.py` still applies |
