# Run the sandbox on a remote microVM

For operators who want agents on untrusted repositories to run on a separate machine, with its own kernel, instead of on their own. Agent Forge starts a disposable microVM from a provider, runs every command there, and brings the project's changes back when the session ends. The design is in [ADR-047](../adr/047-remote-sandbox-providers.md).

Status: available. The containment suite passes on E2B (see the [report](../eval/containment-2026-12.md#remote-microvm-e2b)). The only built-in provider is [E2B](https://e2b.dev/docs), whose sandboxes are Firecracker microVMs.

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
   # remote_options = { domain = "e2b.example.internal" }  # self-hosted E2B only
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

Any infrastructure that starts isolated Linux machines can run this backend. A provider is a Python package with one class; the sandbox does the upload, the checked sync back, the environment scrubbing and the network-mode logic.

1. Implement `RemoteSandboxProvider` and `RemoteMachine` from `agent_forge.sandbox.remote_provider`. The machine needs a shell, `tar`, `install` and `stat`, and a root-capable `run(..., as_root=True)`.
2. Declare what you enforce. Anything left `False` is refused, never skipped:

   ```python
   class MyProvider(RemoteSandboxProvider):
       name = "myvm"
       label = "MyCloud microVM"
       capabilities = ProviderCapabilities(
           domain_allowlist=True,      # registries / allowlist modes, DNS closed
           public_egress=True,         # open mode with BLOCKED_CIDRS denied
           live_egress=True,           # set_egress on a running machine
           background_processes=True,  # spawn(), for terminal sessions
           sizing=False,               # True if cpu/memory in the spec are applied
       )
       option_names = frozenset({"region"})  # keys of sandbox.remote_options
   ```

3. Read credentials from the host environment, never from `remote_options` or the machine's `env`, and delete the machine in `destroy()`.
4. Register the entry point and select it:

   ```toml
   [project.entry-points."agent_forge.remote_sandbox_providers"]
   myvm = "my_package.provider:MyProvider"
   ```

   ```toml
   [sandbox]
   backend = "remote"
   remote_provider = "myvm"
   remote_options = { region = "eu-west" }
   ```

5. Prove it. Run the containment eval against the provider; any isolation escape fails:

   ```bash
   python -m agent_forge.eval.containment --backend remote --remote-provider myvm
   ```

Infrastructure the provider needs, such as machine templates or a self-hosted fleet, belongs in the infrastructure-as-code repository, not here.
