---
record: release
title: Release 0.26.1
owner: akoita
audience: People who install Agent Forge from the GitHub release
limits: Judges whether the published package installs and carries its headline feature. Does not judge the quality of each merged change. Stops being valid when 0.27.0 is released.
status: decided
decided_on: 2027-01-02
review_by: 2027-02-01
released_on: 2026-12-25
frozen_sha256: fe10c850eba6a11b12470ff1ee81716923e210ef483e1255a1fa0166a1ae6430
aligned_with: ISO/IEC/IEEE 12207 validation and transition processes
---

# Release 0.26.1

## Goal

A person who installs 0.26.1 from the GitHub release gets a package that starts, and can invite someone to a chat.

## Evidence needed

| # | Signal | Where it comes from | Expected value or range | Command |
| --- | --- | --- | --- | --- |
| E1 | The wheel installs in a new environment and names its version | The wheel attached to the GitHub release | `{version}` | `python3 -m venv v && v/bin/pip -q install "agent-forge @ https://github.com/akoita/agent-forge/releases/download/v{version}/agent_forge-{version}-py3-none-any.whl" && v/bin/agent-forge --version` |
| E2 | The installed package has the command that invites someone to a chat | The same wheel | `--role` | `python3 -m venv v && v/bin/pip -q install "agent-forge @ https://github.com/akoita/agent-forge/releases/download/v{version}/agent_forge-{version}-py3-none-any.whl" && v/bin/agent-forge share --help` |
| E3 | The release run's "First verified fix" job passed | The release workflow run of the tag | passed | By hand: the owner opens the run of the tag |
| E4 | No open bug report says 0.26.1 cannot be installed or started | Issues labelled `bug` on GitHub | 0 | By hand: the owner reads the open bug reports |

## When to check

| Check | When | Signals |
| --- | --- | --- |
| C1 | When the release is published | E1, E2, E3 |
| C2 | 2027-01-02 | E4 |

## Triggers

- **Roll back if:** E1 misses.
- **Adjust if:** E2, E3 or E4 misses.
- **Keep if:** E1 to E4 meet at C2.

## Results

| Signal | Deployed version confirmed | Actual value | Verdict | Time to gather |
| --- | --- | --- | --- | --- |
| E1 | yes: the command names 0.26.1 | agent-forge, version 0.26.1 [notice] A new release of pip is available: 26.3 -> 26.3.1 [notice] To update, run: /workspace/v/bin/python3 -m pip install --upgrade pip | Meets | 7.5 s |
| E2 | yes: the command names 0.26.1 | ... Show this message and exit. Commands: list List the people you let in and the invites nobody used yet. remove Remove a person or an unused invite, by id or name. [notice] A new release of pip is available: 26.3 -> 26.3.1 [notice] To update, run: /workspace/v/bin/python3 -m pip install --upgrade pip | Meets | 7.7 s |
| E3 | yes: the run of tag v0.26.1 | passed on Linux, macOS and Windows with WSL ([run](https://github.com/akoita/agent-forge/actions/runs/51823781014)) | Meets |  |
| E4 | yes: 0.26.1 is still the latest published release | 0 open issues labelled `bug` on 2027-01-02 | Meets |  |

## Decision

**Keep.** Decided by the owner on 2027-01-02. Trigger: E1 to E4 meet at C2.

## Evidence

- `agent-forge release-review docs/product/release-0.26.1.md --gather --allow-host github.com --allow-host release-assets.githubusercontent.com --write` reads E1 and E2 and fills in Results.
- Carried over from the 0.26.0 record: 0.26.0 was tagged and never published, because its publishing job failed. The goal, signals, dates and triggers are the same; only the release number changed.
- C2 is 2027-01-02, about one week after the release.
- Frozen on 2026-12-26, after the owner approved judging 0.26.1 by the same rules. That is after 0.26.1 was published on 2026-12-25 and before any signal was read.
- E3 was read on 2026-12-26 by Claude Code for the owner, from the public release run of the tag.
- E4 was read on 2027-01-02 by Claude Code for the owner, from the open issues labelled `bug`. No issue of any label opened since the release says 0.26.1 cannot be installed or started.
