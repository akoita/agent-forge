# ADR-039: OS-Native Sandbox as the Default for Interactive Sessions

- **Status:** Accepted
- **Date:** 2026-12-08
- **Issues:** [#475](https://github.com/akoita/agent-forge/issues/475) · Epic [#474](https://github.com/akoita/agent-forge/issues/474)
- **Deciders:** `@akoita`
- **Builds on:** [RFC-010](../rfcs/010-os-native-sandbox-default.md), [ADR-001](001-sandbox-philosophy.md), [ADR-033](033-execution-targets-for-interactive-sessions.md)

## Context

Interactive sessions ran in Docker with one image per language. Users had to start Docker and build the right image before a first prompt, and fixed images fell behind the toolchain versions projects ask for. Frontier local agents (Codex CLI, Cursor, Claude Code) sandbox commands with the operating system's own primitives instead: bubblewrap or Landlock with seccomp on Linux, Seatbelt on macOS.

## Decision

1. **New backend value `native`.** It resolves to bubblewrap on Linux and WSL2. On other platforms it fails until a native backend exists there ([#480](https://github.com/akoita/agent-forge/issues/480)).
2. **Preflight before every native start.** `agent_forge.sandbox.preflight.check_native()` runs a throwaway sandbox with the same namespaces a session uses, and checks `nsenter` and the seccomp architecture.
3. **Fail closed.** A failed preflight raises `SandboxStartupError` with the fix. No backend value ever falls back to running commands on the host. Host execution stays the explicit trusted-folder choice from ADR-033.
4. **The default backend is `auto`: the native sandbox when its preflight passes, else Docker.** This applies to Studio, ACP, `chat` and local `run`. The flip followed the parity evals in [#479](https://github.com/akoita/agent-forge/issues/479): no isolation escapes on either backend ([report](../eval/containment-2026-12.md)).
5. **Hosted runs keep Docker,** with gVisor and microVMs as the stronger options ([#294](https://github.com/akoita/agent-forge/issues/294), [#295](https://github.com/akoita/agent-forge/issues/295)).

```mermaid
flowchart LR
    N[native] --> L{Linux or WSL2?}
    L -->|yes| P{preflight ok?}
    L -->|no| X[SandboxStartupError]
    P -->|yes| B[BwrapSandbox]
    P -->|no| X
    D[docker] --> DS[DockerSandbox]
    A[auto, the default] --> AP{native preflight ok?}
    AP -->|yes| B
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

## Alternatives considered

- **Keep Docker as the default.** Rejected: one image per language does not scale and blocks first runs.
- **Fall back to unsandboxed execution when no sandbox works,** as Claude Code does by default. Rejected: it silently drops isolation.
