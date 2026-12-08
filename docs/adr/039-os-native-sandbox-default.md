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
4. **Interactive sessions default to `native` once the parity evals pass** ([#479](https://github.com/akoita/agent-forge/issues/479)). Until then `docker` stays the default and `native` is opt-in.
5. **Hosted runs keep Docker,** with gVisor and microVMs as the stronger options ([#294](https://github.com/akoita/agent-forge/issues/294), [#295](https://github.com/akoita/agent-forge/issues/295)).

```mermaid
flowchart LR
    N[native] --> L{Linux or WSL2?}
    L -->|yes| P{preflight ok?}
    L -->|no| X[SandboxStartupError]
    P -->|yes| B[BwrapSandbox]
    P -->|no| X
    D[docker] --> DS[DockerSandbox]
    A[auto] --> AD{Docker reachable?}
    AD -->|yes| DS
    AD -->|no| P
```

## Consequences

- A user on Linux or WSL2 with bubblewrap installed can run Studio without Docker or image builds once the default flips.
- The native backend uses the host's toolchains read-only, so the project's own versions apply.
- OS sandboxes share the host kernel, as Docker does. A kernel exploit escapes both; VM-backed isolation is the answer for untrusted code at scale.
- `auto` keeps its meaning (Docker first, then bubblewrap) for unattended runs, now through the same preflight.

## Alternatives considered

- **Keep Docker as the default.** Rejected: one image per language does not scale and blocks first runs.
- **Fall back to unsandboxed execution when no sandbox works,** as Claude Code does by default. Rejected: it silently drops isolation.
