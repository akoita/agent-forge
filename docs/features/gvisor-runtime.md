# Run the Docker sandbox under gVisor

For operators who run agents on untrusted repositories with the Docker backend. Set one option and every sandbox container runs under [gVisor](https://gvisor.dev/docs/), a user-space kernel, instead of sharing the host kernel.

```toml
[sandbox]
runtime = "runsc"
```

Or for one shell: `export AGENT_FORGE_SANDBOX_RUNTIME=runsc`.

## What it changes

A plain container shares the host kernel, so a kernel bug reachable through a system call can break out of it. Under gVisor, the sandbox's system calls go to gVisor's own kernel (the Sentry), which does not pass them through to the host kernel. File access outside the sandbox goes through a separate process, the Gofer ([gVisor docs](https://gvisor.dev/docs/)).

Everything else stays as it is. The container keeps `--network none` or the allowlist proxy, a read-only root, no capabilities, `no-new-privileges`, and its CPU, memory and process limits.

| Setting | Backend used | When the runtime is missing |
| --- | --- | --- |
| `runtime = ""` (default) | `auto`: native sandbox first, then Docker | n/a |
| `runtime = "runsc"`, `backend = "auto"` or `"docker"` | Docker, under gVisor | The sandbox refuses to start and says how to install gVisor. It never falls back to the default runtime. |
| `runtime = "runsc"`, `backend = "bwrap"`, `"native"` or `"seatbelt"` | none | Refused: the runtime is a Docker option. |

`runc` names Docker's default runtime. A `runsc-<variant>` name, such as `runsc-kvm` registered with other gVisor flags, also works.

## Install gVisor

Prerequisites: Linux 5.6 or later on x86_64 or ARM64, and Docker Engine on that host. Docker Desktop for macOS and Windows is not covered here.

1. Install `runsc` from gVisor's apt repository ([install guide](https://gvisor.dev/docs/user_guide/install)):

   ```bash
   curl -fsSL https://gvisor.dev/archive.key | sudo gpg --dearmor -o /usr/share/keyrings/gvisor-archive-keyring.gpg
   echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/gvisor-archive-keyring.gpg] https://storage.googleapis.com/gvisor/releases release main" | sudo tee /etc/apt/sources.list.d/gvisor.list
   sudo apt-get update && sudo apt-get install -y runsc
   ```

2. Register it with Docker and reload the daemon. The apt package does this when Docker is already installed; running it again is harmless.

   ```bash
   sudo runsc install
   sudo systemctl reload docker
   ```

3. Check it:

   ```bash
   agent-forge doctor
   ```

   Expected: `✓ Sandbox (docker, runsc): Docker works and runs it under runsc, and agent-forge-sandbox:latest is built`.

If `doctor` says Docker has no `'runsc'` container runtime, step 2 did not take effect. Run `docker info --format '{{json .Runtimes}}'` and check that `runsc` is listed.

## Limits

- **Network changes need a new session.** gVisor sets up its network when the sandbox starts and does not take a network attached later. A session that starts with the network off cannot switch to `registries` or `allowlist` while it runs: the request fails with a message and the sandbox stays offline. Set `sandbox.network_mode` before the session starts instead. A session started with a proxied mode can still change its allowlist live.
- **Process limit.** gVisor's own threads count against the container's process limit (256), so fewer processes are left for the agent. Builds that start hundreds of processes at once can hit it sooner than under the default runtime.
- **Compatibility.** gVisor implements most, not all, of the Linux system call interface. Its releases are tested against Python, Java, Node.js, PHP and Go suites. `io_uring` is off by default, KVM and most device files are unavailable, and `iptables` support is partial ([compatibility](https://gvisor.dev/docs/user_guide/compatibility/)). Devcontainers that need Docker-in-Docker or privileged features do not run.
- **Performance.** CPU and memory work run at native speed. System calls, small file operations and networking cost more, so `pip install`, large test suites and tools that touch many small files run slower ([performance guide](https://gvisor.dev/docs/architecture_guide/performance/)).

## Verify it in CI

The `Integration Tests (gVisor)` CI job installs gVisor on the runner and runs the Docker integration tests with `AGENT_FORGE_SANDBOX_RUNTIME=runsc`. To run them locally on a host with gVisor installed:

```bash
make build-sandbox
AGENT_FORGE_SANDBOX_RUNTIME=runsc pytest tests/integration -m integration -k "not bwrap and not seatbelt"
```

Expected: every selected test passes. The `-k` filter leaves out the bubblewrap and Seatbelt tests, because the runtime applies only to Docker and those backends refuse it.

## Related

- [Configuration](../configuration.md): every `[sandbox]` setting.
- [Threat model](../security/threat-model.md): TM-02, prompt injection in the workspace.
- [ADR-039](../adr/039-os-native-sandbox-default.md): how the sandbox backend is chosen.
