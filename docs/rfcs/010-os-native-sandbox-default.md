# RFC 010 — OS-Native Sandbox as Studio's Default

**Status:** Accepted · 2026-12-08 (approved by the maintainer). Recorded in [ADR-039](../adr/039-os-native-sandbox-default.md).
**Related:** [ADR-001](../adr/001-sandbox-philosophy.md), [ADR-033](../adr/033-execution-targets-for-interactive-sessions.md), [RFC-008](008-sandbox-permissions-for-coding-sessions.md), epic [#474](https://github.com/akoita/agent-forge/issues/474)

**Reader:** the maintainer deciding which sandbox an interactive session gets when nobody picks one.

**Recommendation:** interactive sessions (Studio, ACP, `agent-forge chat`) default to the operating system's own sandbox: bubblewrap on Linux and WSL2, Seatbelt on macOS once it ships. Docker becomes an opt-in. Hosted runs keep Docker. Selection fails closed: with no working sandbox, a session refuses to start. The default flips only after the native backend matches Docker on the permission and containment evals.

## Contents

- [Problem](#problem)
- [What frontier agents do](#what-frontier-agents-do)
- [Options](#options)
- [Proposal](#proposal)
- [Security requirements](#security-requirements)
- [Delivery plan](#delivery-plan)

## Problem

A first Studio session needs Docker running and the right image built. Each language has its own image, so a Node folder needs `agent-forge-sandbox:node` and a Go folder needs `agent-forge-sandbox:go`. That does not scale to the dozens of languages people use. Fixed images also go stale: the Go image ships Go 1.23, and a project whose `go.mod` asks for 1.26 fails to build even after the image is built.

The user already has the toolchains the project needs on their machine. An OS sandbox runs those toolchains read-only, starts in milliseconds and needs no image.

## What frontier agents do

| Agent | Linux and WSL2 | macOS | Default | Network |
| --- | --- | --- | --- | --- |
| [Codex CLI](https://learn.chatgpt.com/docs/sandboxing) | bubblewrap plus seccomp | Seatbelt, `(deny default)` | On, network off | Off; optional host proxy |
| [Cursor](https://cursor.com/blog/agent-sandboxing) | Landlock plus seccomp | Seatbelt | On where supported | Agent asks to leave the sandbox |
| [Claude Code](https://code.claude.com/docs/en/sandboxing) | bubblewrap, seccomp | Seatbelt | Opt-in | Separate network namespace; host proxy over a Unix socket |
| [Gemini CLI](https://geminicli.com/docs/cli/sandbox/) | Docker, Podman, gVisor | Seatbelt | Opt-in | Proxied profiles |

All of them keep `.git` and agent config read-only, and send network traffic only through a proxy on the host. Cloud agents (Codex Cloud, Claude Code on the web) run each task in a managed container or VM, which is what Agent Forge's hosted service does with Docker.

The [NVIDIA AI Red Team](https://developer.nvidia.com/blog/practical-security-guidance-for-sandboxing-agentic-workflows-and-managing-execution-risk) lists the required controls: block network egress except through approval, block writes outside the workspace, and block writes to config files. OS sandboxes and Docker both share the host kernel, so stronger isolation needs a VM or gVisor ([#294](https://github.com/akoita/agent-forge/issues/294), [#295](https://github.com/akoita/agent-forge/issues/295)).

## Options

| Option | First run | Isolation | Verdict |
| --- | --- | --- | --- |
| A. Docker default, bwrap fallback (today) | Needs Docker and a per-language image | Container | Rejected: image per language does not scale |
| B. Native default, Docker opt-in | Nothing to install on most Linux machines | Namespaces plus seccomp, same kernel as Docker | **Chosen** |
| C. Ask per folder | A question before the first prompt | Either | Rejected: a choice most users cannot judge |

## Proposal

```mermaid
flowchart TD
    S[Interactive session starts] --> C{Backend configured?}
    C -->|docker| D[Docker sandbox]
    C -->|bwrap| B[bubblewrap sandbox]
    C -->|native or unset| P{Native preflight passes?}
    P -->|yes| B
    P -->|no| F[Refuse to start and show the fix]
    H[Hosted run] --> D
```

1. **A `native` backend value** resolves to the OS sandbox for the platform: bubblewrap on Linux and WSL2, Seatbelt on macOS ([#480](https://github.com/akoita/agent-forge/issues/480)).
2. **A preflight** checks that the sandbox can actually start: `bwrap` and `nsenter` present, unprivileged user namespaces allowed (Ubuntu's AppArmor restriction included), and a seccomp filter for this CPU.
3. **Fail closed.** If the preflight fails, the session does not start. The error names the fix: install bubblewrap, allow it in AppArmor, or switch to Docker. Agent Forge never runs agent commands unsandboxed unless the user picked host mode for a trusted folder ([ADR-033](../adr/033-execution-targets-for-interactive-sessions.md)).
4. **Studio shows the active backend** next to the access level, so the user always knows where commands run.
5. **Hosted runs and the Super-Agent's hosted workers keep Docker.** Worker sessions started from Studio use the backend of the session that starts them.

## Security requirements

The native backend becomes the default only when it holds every guarantee the Docker backend holds:

| Guarantee | How the native backend meets it | Issue |
| --- | --- | --- |
| Read-only root, writable workspace, home not mounted | bubblewrap mounts | today |
| Protected paths read-only | bubblewrap read-only binds | today |
| No nested namespaces, no mounts, no kernel keyring or BPF | seccomp filter, `--disable-userns`, all capabilities dropped | [#476](https://github.com/akoita/agent-forge/issues/476) |
| CPU, memory and process limits | cgroup v2 scope, with process limits as the fallback | [#476](https://github.com/akoita/agent-forge/issues/476) |
| Network only through the egress proxy, in every mode | a network namespace per sandbox; the proxy listens inside it | [#477](https://github.com/akoita/agent-forge/issues/477) |
| Same results on the permission and containment evals | evals run on both backends | [#479](https://github.com/akoita/agent-forge/issues/479) |

## Delivery plan

1. `native` value, preflight and fail-closed selection (this RFC, [#475](https://github.com/akoita/agent-forge/issues/475)).
2. bubblewrap hardening and network parity ([#476](https://github.com/akoita/agent-forge/issues/476), [#477](https://github.com/akoita/agent-forge/issues/477)).
3. Evals on both backends, then the default flips for interactive sessions ([#479](https://github.com/akoita/agent-forge/issues/479)).
4. Docker opt-in with one base image and toolchains that follow the project ([#478](https://github.com/akoita/agent-forge/issues/478)).
5. macOS Seatbelt backend ([#480](https://github.com/akoita/agent-forge/issues/480)).
