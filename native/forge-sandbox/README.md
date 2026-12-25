# forge-sandbox

**Reader:** a contributor building or changing the Rust launcher for Agent Forge's Linux OS sandbox.

`forge-sandbox` runs one command in the sandbox from a JSON launch spec, in place of `nsenter` plus `bwrap`, and owns the namespace that a sandbox's commands share. The design and the launch contract are in RFC-016 ([#907](https://github.com/akoita/agent-forge/pull/907)). Until the Python core is wired to it ([#880](https://github.com/akoita/agent-forge/issues/880)), nothing in Agent Forge calls it, and bubblewrap remains the sandbox.

## Build and test

```bash
cd native/forge-sandbox
cargo build --release --locked
./target/release/forge-sandbox check        # expect "ok":true
cargo test --release --locked
cargo fmt --check && cargo clippy --release --all-targets -- -D warnings
```

- **Needs:** Linux with unprivileged user namespaces, Rust 1.80 or newer.
- **`check` fails with `user_namespaces: false`:** on Ubuntu 23.10 and later, AppArmor restricts user namespaces. Give the binary a profile, as CI does in `.github/workflows/ci.yml` (job `forge-sandbox`), or set `kernel.apparmor_restrict_unprivileged_userns=0`.
- **The end-to-end tests skip themselves** when `check` fails. CI runs `check` first, so a skipped run fails there instead of passing silently.

## Commands

| Command | What it does |
| --- | --- |
| `exec --spec-fd N --seccomp-fd M [--status-fd S]` | Runs the spec's command. Exits with its code, `128 + N` for a signal, `125` when setup failed. |
| `holder --control-fd N` | Owns the user and network namespace; same protocol as `agent_forge/sandbox/bwrap_netns.py`. |
| `check` | Prints one JSON line: user namespaces, the handle-based mount calls (`mount_setattr`), Landlock ABI. Exits 1 when the sandbox cannot run. |
| `version` | Prints the binary and launch-spec versions. |

## Code map

| File | Role |
| --- | --- |
| `src/spec.rs` | Parses and validates the launch spec; refuses unknown fields. |
| `src/exec.rs` | Process tree and setup order. |
| `src/root.rs` | Builds the root file system, the same mounts as bwrap, from handles. |
| `src/caps.rs`, `src/seccomp.rs`, `src/landlock.rs` | Privilege drop, the core's seccomp program, the write rules. |
| `src/holder.rs`, `src/net.rs` | The namespace holder and loopback. |
| `src/check.rs` | The self-test. |

Keep the setup order in `src/exec.rs` as RFC-016 states it: the order is the security argument.

Mount from handles only. `src/root.rs` opens each host object once, reads its type from that handle, and mounts from it; it looks up each mount point with the new root as the root directory. Inside a writable bind, neither a source nor a mount point is reached through a symbolic link: the launch fails instead. A path of a writable bind mounted onto itself is attached only when source and mount point have the same device and inode. A source outside every writable bind is opened by path, so its parent folders must be ones no sandboxed command can change: the caller checks that, and passes `source_id` (device and inode) for a source it can identify, which the launcher compares. Never add a mount that passes a path the command could have changed to `mount(2)`. The launcher needs Linux 5.12 or later for these calls, and `check` says when they are missing.
