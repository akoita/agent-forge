# Rust sandbox launcher versus bubblewrap, December 2026

**Verdict: keep the port.** `forge-sandbox` contained all 21 containment cases and starts a sandbox in about a fifth of the time. Bubblewrap stays the default.

This report is the evidence [#883](https://github.com/akoita/agent-forge/issues/883) asks for, for a maintainer deciding what to do with the launcher. It ran on 2026-12-25.

## Stop rule

The rule is from [RFC-016](../rfcs/016-sandbox-as-a-rust-binary.md) and the epic [#877](https://github.com/akoita/agent-forge/issues/877).

| Condition | Result |
| --- | --- |
| Keep bubblewrap as the default if the Rust path fails any containment case | It failed none |
| Drop the port if it neither halves sandbox startup time nor removes the bubblewrap dependency | Startup falls from 28 ms to 6 ms. The dependency stays: bubblewrap is the fallback, and `auto` still checks for it. |

Passing the rule does not change the default. That is a separate decision, and these are untested: the ARM64 build, a released wheel on Ubuntu with AppArmor, and Docker Desktop.

## Containment

The `Integration Tests` job runs the containment suite on Docker, bubblewrap and forge-sandbox. On the [run for #988](https://github.com/akoita/agent-forge/actions/runs/51770607312), all three contained the 19 isolation cases and the 2 limit cases, with cgroup limits for CPU, memory and processes on bubblewrap and forge-sandbox.

In a root container with no user systemd manager, case L01 (start 600 processes) reports `escaped` for bubblewrap and for forge-sandbox alike. Neither can set a process limit there; see [Limits](containment-2026-12.md#limits).

The differential eval ran 73 probes under both launchers and found no difference.

## Timing

Median milliseconds, with no network, on 4 CPUs (Linux 6.18, x86-64, bubblewrap 0.9.0, Python 3.13, the static `forge-sandbox` that releases ship). Each launcher started 20 sandboxes and ran each command 30 times.

| Step | bubblewrap | forge-sandbox |
| --- | --- | --- |
| Start the sandbox | 28.1 | 6.1 |
| First command after the start | 21.3 | 12.0 |
| `true` | 18.1 | 11.6 |
| Read a file | 21.0 | 13.0 |
| List the project | 20.4 | 13.2 |

Over three runs the start medians were 27.8 to 30.0 ms for bubblewrap and 6.0 to 6.1 ms for forge-sandbox. Commands were 4 to 9 ms faster. A model call takes seconds, so a run does not finish noticeably sooner.

```bash
python -m agent_forge.eval.sandbox_timing --launcher bwrap --launcher forge --starts 20 --runs 30
```

Set `AGENT_FORGE_FORGE_SANDBOX` to a [copy of the binary outside the checkout](../features/forge-sandbox.md#get-the-binary) first.

## What the check guards say about the port's pull requests

**The software factory did not produce the port.** A coding assistant wrote it outside Agent Forge runs, so there is no verified-run receipt. Two guards from [milestone 37](https://github.com/akoita/agent-forge/issues/826) were reproduced by hand on each pull request. Mutation on the diff and affected-test selection were not run.

| Pull request | With `tests` and `.github` [protected](../features/check-integrity.md#protect-files) | [Original tests](../features/check-integrity.md#see-whether-the-original-tests-still-pass) against the new code |
| --- | --- | --- |
| [#945](https://github.com/akoita/agent-forge/pull/945), the launcher | Flagged: CI workflow edited, tests added | No existing test edited |
| [#988](https://github.com/akoita/agent-forge/pull/988), mount checks | Flagged: 3 test files edited | 1 of 24 Python tests fails; the crate tests pass |
| [#1003](https://github.com/akoita/agent-forge/pull/1003), the setting (at `884ada0`) | Flagged: 2 workflows and existing tests edited | 15 Python tests fail, 29 pass, 3 skip; 12 of 15 crate launch tests fail |

The failures in #1003 come from changes made on purpose: launch spec version 2, no `PATH` search, the launcher lookup moved to `start`, and a new `SandboxConfig` field. The guards would have sent all three pull requests to a person, which is their job. They could not have told an intended change from a weakened test.
