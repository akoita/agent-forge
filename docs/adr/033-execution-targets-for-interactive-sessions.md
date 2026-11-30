# ADR-033: Execution Targets for Interactive Sessions

- **Status:** Accepted
- **Date:** 2026-11-30
- **Issues:** [#350](https://github.com/akoita/agent-forge/issues/350) · Epic [#322](https://github.com/akoita/agent-forge/issues/322) · Related: [#335](https://github.com/akoita/agent-forge/issues/335), [#348](https://github.com/akoita/agent-forge/issues/348), [#349](https://github.com/akoita/agent-forge/issues/349)
- **Deciders:** `@akoita`
- **Amends:** the sandbox rule in `AGENTS.md` section 5 and [ADR-001](001-sandbox-philosophy.md) for interactive sessions only

## Context

In an interactive session (Studio, ACP, `agent-forge chat`) the user needs to use what the agent builds: read its files, open its web UI, run its server. Today:

- **Files are shared.** Docker and bwrap bind-mount the task folder read-write at `/workspace`, so edits land in the user's folder at once.
- **Processes are not reachable.** Agent commands run in a sandbox with no network by default. A server the agent starts cannot be opened from the user's browser. `run --publish-port` needs the network on, and bwrap with the network on shares the host network instead.
- **The two sides disagree.** The Studio terminal runs on the host, but the agent cannot run anything there.

Unattended runs (`agent-forge run`, CI, hosted runs, Super-Agent workers) do not have this problem and keep today's behaviour.

## Decision

Each interactive session runs in one of three execution targets.

| Target | Agent commands run | User can reach agent servers | Outbound network | When |
| --- | --- | --- | --- | --- |
| `sandboxed` | In the sandbox | Through the bridge tunnel (#335) | Off unless `network_enabled` | Default for every folder |
| `sandboxed-app` | In the sandbox | Through the bridge tunnel, opened automatically | Off unless `network_enabled` | User asks for app access in a session |
| `host` | On the host, in the workspace folder | Directly at `localhost` | The user's machine | Only for folders the user marked trusted |

1. **Sandboxed stays the default.** A folder is never `host` because of anything inside it. A repository cannot trust itself.
2. **Trust is the user's, per folder.** Trusted folders live in user config outside any repository, for example `~/.config/agent-forge/trusted-folders.toml`. Studio asks once with the consequences stated. The CLI needs `--execution host` on a trusted folder, or an explicit `--trust`.
3. **The tunnel works with the network off.** The bridge forwards `/preview/<port>/` into the sandbox over an exec channel, not a published port. It reuses the bridge's auth and origin checks and binds to loopback.
4. **Host mode keeps the harness guarantees that do not depend on a container.**
    - The approval policy applies to every shell command; the default approval mode for `host` is `prompt`.
    - Provider API keys are removed from the command environment.
    - File tools stay confined to the workspace folder.
    - Every command is recorded in the run journal and shown in the turn receipt.
5. **Processes belong to a session.** Background processes the agent starts are tracked per session, listed in Studio, and stopped when the session ends unless the user keeps them.
6. **The target is always visible.** Studio shows it in the session header, and the agent prompt states it ([#349](https://github.com/akoita/agent-forge/issues/349)).

```mermaid
flowchart TD
    S[Interactive session starts] --> T{Folder trusted?}
    T -->|no| SB[sandboxed]
    T -->|yes| H{User picked host?}
    H -->|no| SB
    H -->|yes| HO[host: approvals on every command]
    SB -->|user asks for app access| SA[sandboxed-app]
    SB --> P[Bridge tunnel /preview/port/]
    SA --> P
    HO --> L[localhost directly]
```

## Consequences

- The user can run and open what the agent builds without leaving Studio, in every target.
- `host` gives up container isolation for trusted folders. Approvals, key scrubbing and the journal remain. A compromised dependency in a trusted folder can reach the user's machine, as it could from their own terminal.
- `AGENTS.md` section 5 now states the sandbox rule for unattended runs and the trusted-folder exception.
- Unattended runs, hosted runs and Super-Agent workers are unchanged and stay sandboxed.

## Alternatives considered

- **Host by default in Studio.** Lowest friction, but drops isolation for untrusted repositories by default. Rejected.
- **Sandbox only, plus the tunnel.** Keeps one model, but the agent still cannot run anything the user can drive from their own tools. Rejected as the only option; it remains the default.

## Implementation

Follow-up issues under epic [#322](https://github.com/akoita/agent-forge/issues/322): the exec-channel tunnel ([#335](https://github.com/akoita/agent-forge/issues/335)), trusted-folder storage and the Studio prompt, a `host` execution backend behind the `Sandbox` interface, per-session process ownership ([#337](https://github.com/akoita/agent-forge/issues/337)), and target-aware prompt facts.
