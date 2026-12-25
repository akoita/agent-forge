# Start sandboxed commands with forge-sandbox

For a developer on Linux or WSL 2 who wants to try the Rust launcher of the OS sandbox. One setting makes `forge-sandbox` start each sandboxed command in place of `bwrap` and `nsenter`. It is experimental: bubblewrap stays the default.

```toml
[sandbox]
launcher = "forge"
```

Or for one shell: `export AGENT_FORGE_SANDBOX_LAUNCHER=forge`.

## What it changes

The launcher is the program that builds the sandbox around one command. Agent Forge decides the mounts, the network mode, the limits and the system call filter; the launcher applies them. Both launchers get the same decisions ([RFC-016](../rfcs/016-sandbox-as-a-rust-binary.md)).

```mermaid
flowchart LR
    A[sandbox.launcher = forge] --> B{backend is the Linux OS sandbox?}
    B -- no --> C[setting ignored: Docker, Seatbelt, remote]
    B -- yes --> D{forge-sandbox check passes?}
    D -- yes --> E[forge-sandbox starts each command]
    D -- no --> F[bubblewrap starts each command, with a warning]
```

| Setting | What starts a command | When forge-sandbox cannot run |
| --- | --- | --- |
| `launcher = "bwrap"` (default) | bubblewrap | n/a |
| `launcher = "forge"` | `forge-sandbox` | Bubblewrap is used. The log has `sandbox_launcher_fallback` with the reason, and `agent-forge doctor` shows it. |

The launcher is chosen once, when a sandbox is created. A command that `forge-sandbox` refuses is not run again with bubblewrap. A project's own `agent-forge.toml` cannot set `launcher` unless you trust the project, as for `backend`. On a fallback, the sandbox's label reads `OS sandbox (bubblewrap; forge-sandbox not used)`.

The setting applies only when the backend is the Linux OS sandbox (`auto`, `native` or `bwrap` on Linux). Bubblewrap must still be installed, because it is the fallback.

## Get the binary

Prerequisites: Linux 5.12 or later on x86-64 or ARM64, with unprivileged user namespaces.

- **From a release:** install the Linux wheel for your CPU, named `agent_forge-<version>-py3-none-manylinux_2_17_<cpu>.musllinux_1_1_<cpu>.whl`. It holds the binary. The `py3-none-any` wheel does not.
- **From a checkout:** build it, copy it outside the project and point Agent Forge at the copy.

  ```bash
  cargo build --release --locked --manifest-path native/forge-sandbox/Cargo.toml
  install -D -m 0755 native/forge-sandbox/target/release/forge-sandbox "$HOME/.local/lib/agent-forge/forge-sandbox"
  export AGENT_FORGE_FORGE_SANDBOX="$HOME/.local/lib/agent-forge/forge-sandbox"
  ```

Agent Forge uses the binary named by `AGENT_FORGE_FORGE_SANDBOX`, or else the copy in the installed package. It never searches `PATH`: the launcher runs outside the sandbox, so only a binary you named or the package shipped is used. The variable must hold a full path. Either binary is refused when it lies in a folder a sandbox can write, or is reached through a link in one, as for other host programs. So keep it, and a virtual environment that holds it, outside your projects.

## Check that it is used

```bash
AGENT_FORGE_SANDBOX_LAUNCHER=forge agent-forge doctor
```

Expected, when it works:

```text
✓ Sandbox (auto: native): bwrap works (/usr/bin/bwrap), launched by forge-sandbox
```

When it falls back, the same line ends with the reason, for example `sandbox.launcher = 'forge' is not used: forge-sandbox is not installed`.

## When it fails

| Message | Cause | What to do |
| --- | --- | --- |
| `forge-sandbox is not installed` | No binary in the two places above | Install the Linux wheel, or set `AGENT_FORGE_FORGE_SANDBOX`. |
| `forge-sandbox was found only inside the project` | The binary, or a link to it, is in a folder a sandbox can write | Copy it outside your projects and set `AGENT_FORGE_FORGE_SANDBOX` to the copy. |
| `forge-sandbox is installed but cannot create a sandbox` on Ubuntu 23.10 or later | AppArmor blocks user namespaces for programs without a profile | Add the profile below. |
| `Another sandbox is running on a folder that contains this one` | A project that contains this project is open in another sandbox | Close that sandbox, or set `launcher = "bwrap"`. Commands are refused until then. |

### Allow forge-sandbox under AppArmor (Ubuntu 23.10 and later)

A profile for `bwrap` does not cover this binary. The profile below lets one path create user namespaces, so that path must be a file only root can change. Never name the copy inside a virtual environment or your home folder: any program that can replace that file would get the same permission.

1. Copy the binary to a folder that root owns. Use the Python that Agent Forge is installed in. `-P` keeps Python from loading code out of the current folder. If you built from a checkout, set `SRC` to `native/forge-sandbox/target/release/forge-sandbox` instead.

   ```bash
   SRC="$(python3 -P -c 'from agent_forge.sandbox.forge import BUNDLED_BINARY; print(BUNDLED_BINARY)')"
   sudo install -D -o root -g root -m 0755 "$SRC" /usr/local/lib/agent-forge/forge-sandbox
   ```

2. Allow that copy, and only it:

   ```bash
   sudo tee /etc/apparmor.d/forge-sandbox > /dev/null <<'PROFILE'
   abi <abi/4.0>,
   include <tunables/global>
   profile forge-sandbox /usr/local/lib/agent-forge/forge-sandbox flags=(unconfined) {
     userns,
   }
   PROFILE
   sudo apparmor_parser -r /etc/apparmor.d/forge-sandbox
   ```

3. Point Agent Forge at the copy, in your shell profile:

   ```bash
   export AGENT_FORGE_FORGE_SANDBOX=/usr/local/lib/agent-forge/forge-sandbox
   ```

4. Check it:

   ```bash
   /usr/local/lib/agent-forge/forge-sandbox check
   ```

   Expected: a JSON line with `"ok":true`.

Repeat step 1 after each Agent Forge upgrade. An old copy whose launch format differs is refused, and bubblewrap is used; an old copy with the same format keeps running, without the upgrade's fixes.

## Limits

- [Measured results](../eval/sandbox-rust-2026-12.md): containment, timings and what is untested.
- Linux x86-64 and ARM64 only. macOS keeps Seatbelt.
- The desktop installers hold the `py3-none-any` wheel, so the desktop app always uses bubblewrap unless `AGENT_FORGE_FORGE_SANDBOX` names a binary.
- The ARM64 binary is built and tested in the release workflow only.
