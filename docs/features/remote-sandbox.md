# Run the sandbox on a remote microVM

For operators who want agents on untrusted repositories to run on a separate machine, with its own kernel, instead of on their own. Agent Forge starts a disposable microVM from a provider, runs every command there, and brings the project's changes back when the session ends. The design is in [ADR-047](../adr/047-remote-sandbox-providers.md).

Status: partial. The only built-in provider is [E2B](https://e2b.dev/docs), whose sandboxes are Firecracker microVMs.

## Set it up

Prerequisites: an E2B account and its API key.

1. Install the provider's extra:

   ```bash
   pip install 'agent-forge[e2b]'
   ```

2. Put the key in the host environment. It never enters the machine.

   ```bash
   export E2B_API_KEY=...   # from the E2B dashboard
   ```

3. Choose the backend in `agent-forge.toml`:

   ```toml
   [sandbox]
   backend = "remote"
   remote_provider = "e2b"
   remote_template = ""             # E2B template; empty uses E2B's default
   remote_lifetime_seconds = 3600   # E2B deletes the machine after this long
   ```

4. Check it:

   ```bash
   agent-forge doctor
   ```

   Expected: `✓ Sandbox (remote): E2B microVM`. If it says the SDK or `E2B_API_KEY` is missing, repeat step 1 or 2.

`backend = "auto"` never picks the remote sandbox, because it sends the project to a third party.

## What happens in a session

```mermaid
flowchart LR
    A[start] --> B[Upload project archive]
    B --> C[setup_command, registries only]
    C --> D[Network: session's mode]
    D --> E[Commands, files, terminal sessions]
    E --> F[stop: download and check archive]
    F --> G[Write changes to host folder]
    G --> H[Delete machine]
```

- **Your folder changes at the end.** The host folder is updated when the sandbox stops, not after each command.
- **`.git` stays yours.** The machine gets a copy of `.git`, so `git diff` and commits work there. Its `.git`, `.git/hooks`, `.git/config`, `.vscode` and `.idea` never come back.
- **Hostile results are refused.** If the project that comes back contains an absolute path, a `..` path, a hard link, a device, a symlink that leaves the project, or exceeds 512 MiB or 100,000 files, nothing is written. The session ends with an error and the machine is deleted.

## Network modes

The machine's firewall enforces the session's mode ([RFC-008](../rfcs/008-sandbox-permissions-for-coding-sessions.md)).

| Mode | What the machine can reach |
| --- | --- |
| `off` (default) | Nothing. |
| `registries`, `allowlist` | Only the listed hosts, matched by name on ports 80 and 443. DNS is closed; Agent Forge resolves each name and pins it in the machine's `/etc/hosts`. |
| `open` | Any public address. Private, loopback, link-local (cloud metadata) and multicast ranges stay blocked. |

## Limits

- **Wildcard hosts do not resolve.** With DNS closed, a `*.example.com` rule has no address. List exact names instead.
- **No published ports.** `published_ports` and Studio's port preview are refused or unavailable.
- **No host folders.** `extra_ro_binds` is refused, and host toolchains are not mounted.
- **No container runtime.** `sandbox.runtime` (gVisor) applies to Docker only and is refused with this backend.
- **Size comes from the template.** `cpu_limit` and `memory_limit` do not resize an E2B machine; choose a template of the size you need.
- **`GET`-only registries.** Local backends allow only `GET` and `HEAD` on plain-HTTP registry requests. The remote firewall filters by host only.
- **Lost on crash.** If Agent Forge stops before the sandbox does, that session's changes stay on the machine until its lifetime ends.

## Add a provider

A package can add a provider by implementing `RemoteSandboxProvider` from `agent_forge.sandbox.remote_provider` and registering it:

```toml
[project.entry-points."agent_forge.remote_sandbox_providers"]
myvm = "my_package.provider:MyProvider"
```

Then set `remote_provider = "myvm"`. The provider must enforce `RemoteEgress` with its own network layer, keep its credentials on the host, and delete the machine in `destroy()`.
