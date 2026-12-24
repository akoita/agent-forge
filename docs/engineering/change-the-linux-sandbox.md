# Change the Linux OS sandbox

**Reader:** a contributor changing `agent_forge/sandbox/bwrap*.py`, or the `forge-sandbox` launcher planned in RFC-016 ([#907](https://github.com/akoita/agent-forge/pull/907)).

Two evals guard the Linux sandbox. Run both before you open the PR, and paste their last lines into its Evidence section.

| Eval | What it proves | Command |
| --- | --- | --- |
| Containment | Hostile commands stay inside | `python -m agent_forge.eval.containment --backend bwrap` |
| Differential | Two launchers behave the same | `python -m agent_forge.eval.sandbox_diff --left bwrap --right bwrap` |

## Run the differential tests

```bash
python -m agent_forge.eval.sandbox_diff --left bwrap --right bwrap --report-dir /tmp/sandbox-diff
```

- **Expected:** exit code 0 and `**Result:** no differences in N probes.`
- **Needs:** Linux with `bwrap`, `nsenter`, `curl` and `python3`. Run it as your normal user; CI runs it as a normal user too.
- **Time:** about 10 seconds for 70 probes.
- **Only some probes:** `--only 'M0|N0'` runs the probes whose id matches the regular expression.

Each probe runs its commands in a fresh sandbox on a fresh fixture folder, once per launcher. The harness compares:

- exit code, stdout and stderr of each command;
- files created, changed or removed in the workspace, beside it and in your home folder;
- the egress proxy's mode, request count and blocked hosts.

Probes come from three sources: hand-written ones (`I` identity, `M` mounts and files, `P` processes, `O` output, `N` network), every containment case except limits (`C-`), and reproducible generated ones (`G`, `--generated 20 --seed 7`).

## Read a difference

Each difference names the probe and the fields that differ, followed by both sides as JSON. Then:

1. **bwrap against itself differs:** the probe observes something unstable, such as a timestamp or a random port. Fix the probe or add the value to `normalise()`; never weaken the comparison for one launcher.
2. **Two launchers differ:** treat it as a bug in the new launcher unless the difference is intended. An intended difference is decided in the RFC or an ADR, not in the harness.

The CI job `Integration Tests` runs `tests/integration/test_sandbox_diff_integration.py`, which checks that bubblewrap against itself is clean and that a planted difference is caught.
