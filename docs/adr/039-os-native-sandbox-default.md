# ADR-039: OS-Native Sandbox as the Default for Interactive Sessions

- **Status:** Accepted
- **Date:** 2026-12-08
- **Issues:** [#475](https://github.com/akoita/agent-forge/issues/475) · Epic [#474](https://github.com/akoita/agent-forge/issues/474)
- **Deciders:** `@akoita`
- **Builds on:** [RFC-010](../rfcs/010-os-native-sandbox-default.md), [ADR-001](001-sandbox-philosophy.md), [ADR-033](033-execution-targets-for-interactive-sessions.md)

## Context

Interactive sessions ran in Docker with one image per language. Users had to start Docker and build the right image before a first prompt, and fixed images fell behind the toolchain versions projects ask for. Frontier local agents (Codex CLI, Cursor, Claude Code) sandbox commands with the operating system's own primitives instead: bubblewrap or Landlock with seccomp on Linux, Seatbelt on macOS.

## Decision

1. **New backend value `native`.** It resolves to bubblewrap on Linux and WSL2 and to Seatbelt on macOS ([#480](https://github.com/akoita/agent-forge/issues/480)). On other platforms it fails.
2. **Preflight before every native start.** `agent_forge.sandbox.preflight.check_native()` runs a throwaway sandbox with the same namespaces a session uses, and checks `nsenter` and the seccomp architecture.
3. **Fail closed.** A failed preflight raises `SandboxStartupError` with the fix. No backend value ever falls back to running commands on the host. Host execution stays the explicit trusted-folder choice from ADR-033.
4. **The default backend is `auto`: the native sandbox when its preflight passes, else Docker.** This applies to Studio, ACP, `chat` and local `run`. The flip followed the parity evals in [#479](https://github.com/akoita/agent-forge/issues/479): no isolation escapes on either backend ([report](../eval/containment-2026-12.md)).
5. **On macOS the agent works on the project's real path.** Seatbelt cannot remount folders, so `/workspace` does not exist there. Each sandbox reports its root (`Sandbox.workspace_root`), and tools, prompts and path helpers read it (`agent_forge/workspace_root.py`), as Codex and Claude Code do. The profile is generated per command from `(deny default)`, with paths passed as `-D` parameters so a folder name cannot inject rules.
6. **Hosted runs keep Docker,** with gVisor and microVMs as the stronger options ([#294](https://github.com/akoita/agent-forge/issues/294), [#295](https://github.com/akoita/agent-forge/issues/295)).

```mermaid
flowchart LR
    N[native] --> L{Platform?}
    L -->|Linux or WSL2| P{preflight ok?}
    L -->|macOS| M{sandbox-exec works?}
    L -->|other| X[SandboxStartupError]
    P -->|yes| B[BwrapSandbox]
    P -->|no| X
    M -->|yes| S[SeatbeltSandbox]
    M -->|no| X
    D[docker] --> DS[DockerSandbox]
    A[auto, the default] --> AP{native preflight ok?}
    AP -->|yes| NB[BwrapSandbox or SeatbeltSandbox]
    AP -->|no| AD{Docker reachable?}
    AD -->|yes| DS
    AD -->|no| X
```

## Consequences

- A user on Linux or WSL2 with bubblewrap installed runs Studio without Docker or image builds.
- The native backend uses the host's toolchains read-only, so the project's own versions apply.
- OS sandboxes share the host kernel, as Docker does. A kernel exploit escapes both; VM-backed isolation is the answer for untrusted code at scale.
- `auto` now prefers the native sandbox over Docker. Set `backend = "docker"` to keep Docker. The hosted service turns `auto` and `native` into `docker`.
- Where no user systemd manager exists, bubblewrap caps memory per process instead of per sandbox, and does not cap CPU. Each turn's metadata records which limits apply.
- On macOS the kernel cannot cap memory: it ignores `RLIMIT_AS`, and Apple's developer support states the system has no mechanism to aggregate or enforce memory across a process group. A watchdog in the Seatbelt sandbox sums each command's process-tree footprint every 50 ms and kills the tree over `memory_limit` (#499). It stops runaway commands; memory can overshoot for one sample, and a process that detaches with double fork and `setsid` escapes it. Docker remains the choice for a hard cap. Processes are capped with `ulimit -u`. The containment eval runs on a macOS CI runner and records the result.
- Seatbelt has no network namespace, so servers in the sandbox listen on the Mac's own interfaces. Its `localhost` filter also admits a bind to `0.0.0.0`, verified on a macOS CI runner, so no rule keeps a server on loopback. Listening is therefore off by default, as in Anthropic's sandbox-runtime (`allowLocalBinding`). `published_ports` opens only those ports and relays a loopback host port to each; the user can allow local servers per session through `request_sandbox_permission`, which always asks (#500). Outbound stays limited to the egress proxy.
- `sandbox-exec` is marked deprecated by Apple but still ships, and Codex, Claude Code, Cursor and Gemini CLI depend on it. If Apple removes it, the preflight fails and `auto` falls back to Docker, so sessions stay sandboxed.

## Alternatives considered

- **Keep Docker as the default.** Rejected: one image per language does not scale and blocks first runs.
- **Fall back to unsandboxed execution when no sandbox works,** as Claude Code does by default. Rejected: it silently drops isolation.
