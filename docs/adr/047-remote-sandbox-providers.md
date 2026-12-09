# ADR-047: Remote Sandbox Providers

- **Status:** Accepted
- **Date:** 2026-12-09
- **Issues:** [#294](https://github.com/akoita/agent-forge/issues/294) · Epic [#276](https://github.com/akoita/agent-forge/issues/276)
- **Deciders:** `@akoita`
- **Builds on:** [ADR-039](039-os-native-sandbox-default.md) (backend selection, fail closed), [RFC-008](../rfcs/008-sandbox-permissions-for-coding-sessions.md) (network modes)

## Context

Every backend so far runs on the user's machine and shares its kernel: bubblewrap and Seatbelt directly, Docker through namespaces, and gVisor through a user-space kernel on the same host. Untrusted repositories and hosted deployments need a stronger boundary: a separate virtual machine with its own kernel, which the user does not have to operate. MicroVM services such as E2B (Firecracker) offer this as an API.

Agent Forge should not run a VM fleet. It needs one seam that any provider can implement, and the same guarantees every backend gives: no network unless a mode allows it, no host credentials in the sandbox, and nothing the sandbox writes reaching the host unchecked.

## Decision

1. **A provider interface, not a fleet.** `RemoteSandboxProvider.create(spec)` returns a `RemoteMachine` that runs commands, reads and writes files, spawns background processes, changes its network rules and deletes itself. `RemoteSandbox` turns any provider into a `Sandbox`. Third-party providers register under the `agent_forge.remote_sandbox_providers` entry-point group.
2. **One adapter: E2B.** `sandbox.remote_provider = "e2b"` with the optional `e2b` extra. Each sandbox is a Firecracker microVM ([E2B docs](https://e2b.dev/docs)).
3. **Opt-in only.** `backend = "remote"` must be set explicitly. `auto` never picks it, because it sends the project to a third party.
4. **Network modes map to the provider's firewall.** `off` denies `0.0.0.0/0`. `registries` and `allowlist` deny everything and allow the listed hosts, which E2B matches by TLS SNI or HTTP `Host`. `open` denies private, loopback, link-local (metadata), carrier-grade NAT and multicast ranges, following [OWASP's SSRF guidance](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html). Public sandbox URLs always need the provider's access token.
5. **No DNS channel in allowlist modes.** DNS servers are closed (`dns_servers = []`), because an open resolver lets data leave in queries. The host resolves each exact allowed name and pins it in the machine's `/etc/hosts`. Wildcard rules have nothing to pin, so they fail closed.
6. **Credentials stay on the host.** The provider reads its key (`E2B_API_KEY`) from the host environment. The machine's environment goes through `sanitize_sandbox_env`, like every backend.
7. **The project travels as an archive, and comes back checked.** `start` uploads a tar of the project, `.git` included, with symlinks stored as links. `stop` downloads the project and applies it only after every entry passes:
   - only regular files, folders and relative symlinks; no absolute paths, `..`, hard links or devices;
   - size and entry limits (512 MiB, 100,000 entries);
   - `.git` and the protected paths (`.git/hooks`, `.git/config`, `.vscode`, `.idea`) never come back, which keeps TM-09 closed;
   - files are written with `O_NOFOLLOW`, and a host symlink in the way is replaced, never written through;
   - after writing, any symlink whose real target leaves the project or enters `.git` is removed.

   A refused archive changes nothing on the host, and the machine is deleted anyway.
8. **Fail closed on what a remote machine cannot do.** Published ports, extra read-only host binds and a container `runtime` are refused at start.
9. **Providers declare what they can enforce (#539).** `RemoteSandboxProvider.capabilities` lists domain allowlists, public egress with private ranges blocked, live network changes, background processes and sizing. Anything undeclared is unsupported: `RemoteSandbox` refuses a network mode the provider cannot enforce before any machine starts, never asks it to ignore a rule, and runs `setup_command` offline when the provider cannot reopen and narrow the network. A new provider therefore starts offline-only and gains modes only by declaring them.
10. **Provider settings without core settings (#539).** `sandbox.remote_options` is a string table passed to the provider, which declares the keys it accepts in `option_names`; unknown keys are refused. Credentials never go there. E2B accepts `domain`, for a self-hosted or bring-your-own-cloud deployment.

```mermaid
sequenceDiagram
    participant Host as Agent Forge (host)
    participant P as Provider API
    participant VM as MicroVM
    Host->>P: create(template, lifetime, env, egress)
    P-->>Host: machine
    Host->>VM: upload project archive, unpack in /workspace
    Host->>VM: setup_command (registries only)
    Host->>P: set_egress(session mode)
    loop agent turns
        Host->>VM: commands, files, sessions
    end
    Host->>VM: pack /workspace without .git
    VM-->>Host: archive
    Host->>Host: validate every entry, then apply
    Host->>P: destroy
```

## Consequences

- A kernel exploit in the sandbox reaches a disposable VM, not the user's machine or Docker host.
- The host folder changes only when the sandbox stops. A crash or provider outage before `stop` loses that session's changes; the machine's lifetime (`sandbox.remote_lifetime_seconds`) bounds the cost.
- Domain allowlists on E2B are enforced by name on ports 80 and 443; the `GET`-only rule of `registries` mode applies to plain HTTP on local backends and is not enforced remotely.
- The template sets the machine's size. CPU and memory settings do not resize an E2B machine.
- Ports cannot be published to the user's machine yet; Studio's port preview does not work with this backend.
- Infrastructure for a provider (templates, self-hosted fleets) lives outside this repository, in the infrastructure-as-code project; this repository holds only the provider adapter.

## Alternatives considered

- **Run Firecracker ourselves.** Strongest control, but it needs KVM hosts and fleet operations that Agent Forge does not want to own (ADR-032).
- **Mount the project over the network.** Live edits on the host, but the machine could then write anywhere the mount reaches, with no point to check what comes back.
- **Bring changes back as a Git patch.** Smaller, but loses untracked files and binary changes, and a patch can still touch `.git` paths unless it is filtered the same way.
