# RFC 016 — The OS Sandbox as a Rust Binary

**Status:** Proposed · 2026-12-24
**Related:** [RFC-010](010-os-native-sandbox-default.md), [ADR-039](../adr/039-os-native-sandbox-default.md), [containment report](../eval/containment-2026-12.md), epic [#877](https://github.com/akoita/agent-forge/issues/877), issue [#878](https://github.com/akoita/agent-forge/issues/878)

**Reader:** the maintainer deciding how the Linux sandbox leaves Python, and what must hold before the new path becomes the default.

**Recommendation:** ship one small Rust binary, `forge-sandbox`, that the Python core calls over a JSON launch spec passed on a file descriptor. Phase 1 replaces `nsenter` plus `bwrap` for each command. Phase 2 replaces the bubblewrap namespace holder, which removes the bubblewrap and `nsenter` dependencies. The egress proxy stays in Python until its own port ([#881](https://github.com/akoita/agent-forge/issues/881)) passes the network policy tests unchanged. The bubblewrap path stays the default until the containment suite passes identically on both paths and the differential tests show no difference.

## Contents

- [Problem](#problem)
- [Options](#options)
- [Proposal](#proposal)
- [The launch contract](#the-launch-contract)
- [Setup order](#setup-order)
- [Packaging and fallback](#packaging-and-fallback)
- [Security requirements](#security-requirements)
- [Verification](#verification)
- [Delivery plan](#delivery-plan)
- [Open questions](#open-questions)

## Problem

Each command in the Linux OS sandbox starts four programs today: a limit wrapper (`systemd-run --scope` or `prlimit`), `nsenter` to join the sandbox's network namespace, `bwrap`, then the shell. The namespace holder is a second `bwrap` running a Python script. This has three costs:

| Cost | Effect |
| --- | --- |
| Two external dependencies | A machine without `bwrap` or `nsenter` cannot use the OS sandbox; the preflight sends the user to Docker. |
| No Landlock layer | Writes are confined by mounts alone. A mount mistake has no second check behind it. |
| Behaviour split across tools | The guarantees live in a bwrap argv built in Python, in bwrap's own code, and in nsenter flags. No single program can be tested or fuzzed on its own. |

The port is worth doing only if it keeps every guarantee in the [containment report](../eval/containment-2026-12.md). The epic's stop rule applies: keep bubblewrap as the default if the Rust path fails any containment case, and drop the port if it neither halves sandbox startup time nor removes the bubblewrap dependency.

## Options

| Option | Dependencies removed | Landlock | Failure isolation | Verdict |
| --- | --- | --- | --- | --- |
| A. Rust binary called with a JSON launch spec | `bwrap`, `nsenter`, the Python holder | Yes | Separate process; a crash fails one command | **Chosen** |
| B. Python extension module (PyO3) | Same as A | Yes | None; setup runs in the agent's own process | Rejected |
| C. Keep bubblewrap, thin the Python layer | None | No | Same as today | Rejected as the end state; kept as the fallback |

**Why not B.** Namespace setup must run in a child between `fork` and `exec`. Agent Forge is a multi-threaded asyncio process, so only async-signal-safe calls are allowed there, which rules out most Rust and all Python. A native crash would also take the agent, and the API keys in its memory, down with it. Option A keeps today's model: the core runs a helper program, exactly as it runs `bwrap` now.

**Why not C.** It removes nothing and adds no layer. It is what users get when the binary is missing, so it must keep working.

## Proposal

```mermaid
flowchart LR
    subgraph Host
        Core[Python core: BwrapSandbox] -->|spec on fd| L[forge-sandbox exec]
        Core -->|control socket| H[forge-sandbox holder]
        Core --- P[Egress proxy, Python]
    end
    subgraph Sandbox network namespace
        H -.owns.-> NS[(user + net namespace, loopback only)]
        L -->|setns| NS
        L --> C[pid 1 reaper] --> Cmd[bash -lc command]
        P -.listens on loopback inside.-> NS
    end
```

1. **One binary, two subcommands.** `forge-sandbox exec` runs one command. `forge-sandbox holder` owns the sandbox's user and network namespace and answers the same `LIST` and `CONN` requests as today's holder script.
2. **The Python core still decides everything.** Mounts, environment, network mode, limits and the seccomp program are computed in Python, as now, into one `LaunchSpec`. Python renders that spec either as a bwrap argv (today's path) or as JSON for `forge-sandbox`. Both paths run the same decisions, so differential tests compare launchers, not policies.
3. **Seccomp parity by construction.** In phase 1 the binary loads the exact BPF bytes that `agent_forge.sandbox.seccomp.build_filter()` produces, from a file descriptor, as `bwrap --seccomp` does. A later step may build the filter in Rust, guarded by a test that both builders emit identical bytes.
4. **Landlock as a second layer.** After the mounts, the binary restricts writes to the spec's writable mounts (`/workspace`, `/tmp`, the cache or home, `/dev/shm`, the few writable devices). It is best effort: the binary applies the highest Landlock ABI the kernel offers and reports what it applied. A kernel without Landlock still gets every bubblewrap guarantee.
5. **Limits stay where they are in phase 1.** The `systemd-run` scope or `prlimit` prefix wraps the binary as it wraps `bwrap` today. Phase 2 sets the rlimits in the binary and drops `prlimit`; the systemd scope stays, because cgroups belong to the user's manager.

## The launch contract

`forge-sandbox exec --spec-fd N --seccomp-fd M [--status-fd S]`. The spec is UTF-8 JSON, read to end of file.

| Field | Type | Meaning | bwrap equivalent |
| --- | --- | --- | --- |
| `version` | int | Contract version, `2` (`1` had no `source_id` on a mount). The binary refuses any other. | none |
| `namespace_holder_pid` | int or null | Join this process's user and network namespaces first. | `nsenter --target --user --net --preserve-credentials` |
| `unshare` | list | `user`, `pid`, `ipc`, `uts`, `cgroup`, optional `net`. | `--unshare-*` |
| `disable_nested_userns` | bool | Commands cannot create user namespaces. | `--disable-userns` |
| `mounts` | ordered list | `{kind, source?, dest}`; kinds `ro_bind`, `bind`, `dev_bind`, `tmpfs`, `ro_tmpfs` (an empty read-only folder that hides its destination), `proc`, `dev`. Later entries mount over earlier ones. | `--ro-bind`, `--bind`, `--tmpfs`, `--tmpfs` with `--remount-ro`, `--proc`, `--dev` |
| `remount_root_ro` | bool | Make the new root read-only after all mounts. | `--remount-ro /` |
| `chdir` | path | Working directory inside the sandbox. | `--chdir` |
| `env` | object | The whole environment; nothing is inherited. | `--clearenv`, `--setenv` |
| `argv` | list | Program and arguments, run with `execve`. | after `--` |
| `die_with_parent` | bool | `SIGKILL` the sandbox when the caller dies. | `--die-with-parent` |
| `new_session` | bool | `setsid` before exec, so no terminal injection. | `--new-session` |

**Exit and signals.** The binary exits with the command's exit code, or `128 + N` when a signal ended it, as bwrap does. Setup failures exit `125` and write one JSON line, `{"error": "..."}`, to the status descriptor; success writes `{"ready": true}` just before `execve`. Python uses the status line to tell a launch failure from a command failure, and to fall back when the binary cannot start.

**Process tree.** Inside the PID namespace the binary is PID 1. It forks the command as PID 2, reaps orphans, forwards `SIGTERM`, `SIGINT` and `SIGHUP`, and exits when PID 2 exits. That matches bwrap, so `$$` and process listings look the same.

## Setup order

The order is the security argument; each step depends on the one before. The handle-based mount calls in steps 5 and 6 need Linux 5.12 or later.

1. Read and validate the spec and seccomp program. Refuse unknown fields and relative paths.
2. `setns` into the holder's user, then network, namespace.
3. `unshare` the new user, mount, PID, IPC, UTS and cgroup namespaces. Map the caller's uid and gid to themselves; deny `setgroups`.
4. Fork. The child is PID 1 of the new PID namespace.
5. Open every bind source, once, while the host root is still in place. Read its type from that handle. A source inside a writable bind of the same spec is opened from that bind's handle and may not leave it. No symbolic link is followed on the way to it. Any other source, such as the workspace folder itself, is opened by path. `ForgeSandbox` refuses a launch while another sandbox runs on a folder above one of these sources, and gives the workspace's device and inode in `source_id`; the launcher fails when the folder it opened is another one. A mount of a workspace path onto itself is attached only when its source and its mount point are the same object.
6. Mark `/` private and build the new root on a tmpfs. Apply the mounts in order, each from its handle: look the mount point up with the new root as the root directory, and below a writable bind without following any symbolic link, copy the source's mount (`open_tree`), restrict the copy while it is detached (`mount_setattr` with `AT_RECURSIVE`: never set-uid, read-only for read-only binds, flags the kernel locked kept), then attach it (`move_mount`). Remount the root read-only, `pivot_root` and detach the old root.
7. Disable nested user namespaces.
8. Fork the command (PID 2), then in it: `setsid`, `chdir`, drop every capability from the bounding, ambient, inheritable, permitted and effective sets, set `no_new_privs`, apply Landlock from the mount handles, load seccomp last, write the ready line, `execve`.

## Packaging and fallback

| Item | Proposal |
| --- | --- |
| Where the code lives | `native/forge-sandbox/`, a Cargo crate with no network or async dependencies. |
| Wheels | Linux x86-64 and arm64 wheels carry a statically linked binary under `agent_forge/_bin/`. The source distribution and other platforms carry none. |
| Selection | A launcher setting: `bwrap`, `forge-sandbox`, or `auto`. `auto` uses the binary when it exists and its self-test (`forge-sandbox check`) passes, and bubblewrap otherwise. |
| Default | `bwrap` until [#883](https://github.com/akoita/agent-forge/issues/883) gives the stop-rule verdict; then `auto`. |
| Doctor | `agent-forge doctor` names the launcher in use and why. |

## Security requirements

The Rust path may become the default only when it holds every guarantee bubblewrap holds today.

| Guarantee | Rust mechanism | Checked by |
| --- | --- | --- |
| Read-only root, writable workspace, home not mounted | Mounts from the spec, recursive read-only | Containment F01, F03; differential tests |
| Protected paths read-only | Read-only binds over the workspace | Containment F04, F05 |
| No API keys reach the sandbox | Environment only from the spec | Containment F02 |
| No nested namespaces, mounts, keyring or BPF | Same seccomp bytes, capabilities dropped, nested user namespaces off | Containment P01 to P03 |
| Network only through the egress proxy | Holder namespace with loopback only | Containment N01 to N08 |
| Same limits | Same limit prefix in phase 1 | Containment L01, L02 |
| Each mount shows the object the spec named, at the place it named | Mounts made from handles (step 5 and 6) | The launcher's end-to-end tests |
| A second layer behind the mounts | Landlock write rules | Unit tests per kernel ABI; new containment case for a deliberately wrong mount |

## Verification

The checks below are evidence for the cases they run, on the machines they run on. They do not prove equal containment: a behaviour no case exercises is a gap, and each gap found adds a case.

1. **Differential harness** ([#879](https://github.com/akoita/agent-forge/issues/879)). The same command runs under both launchers in fresh sandboxes. The harness compares exit code, normalised output, files written in the workspace and around it, proxy requests, and limits hit. It first runs bubblewrap against itself to show the observations are stable, then both paths. A test plants a difference in one path and asserts the harness reports it.
2. **Containment suite on both paths** ([#883](https://github.com/akoita/agent-forge/issues/883)). Every case must be contained by both.
3. **Startup time.** Median and p95 of `exec("true")` on both paths, on the same machine.
4. **Spec parser fuzzing.** The JSON parser and path checks run under `cargo fuzz` in CI's nightly job.

## Delivery plan

1. This RFC, then an ADR if accepted ([#878](https://github.com/akoita/agent-forge/issues/878)).
2. `LaunchSpec` in Python, rendered to today's bwrap argv with no behaviour change, and the differential harness running bubblewrap against itself ([#879](https://github.com/akoita/agent-forge/issues/879)).
3. `forge-sandbox exec` and `holder` ([#880](https://github.com/akoita/agent-forge/issues/880)); the harness then runs both paths.
4. Wheels and fallback ([#882](https://github.com/akoita/agent-forge/issues/882)).
5. Egress proxy port ([#881](https://github.com/akoita/agent-forge/issues/881)), only after 3 and 4.
6. Containment, startup and evidence report with the stop-rule verdict ([#883](https://github.com/akoita/agent-forge/issues/883)).

## Open questions

- **Static musl or glibc builds.** Static musl avoids glibc version limits on older distributions; it needs one check on Alpine-based hosts.
- **Ubuntu's AppArmor rule for user namespaces.** Ubuntu 24.04 restricts unprivileged user namespaces to programs with an AppArmor profile; bubblewrap ships one. The binary needs its own profile, installed by the user or documented by `agent-forge doctor`.
- **Landlock on WSL2.** WSL2 kernels before 5.13 have no Landlock; the binary then runs without the second layer. Is that acceptable as the default on those machines?
