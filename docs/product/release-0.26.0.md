---
record: release
title: Release 0.26.0
owner: akoita
audience: People who install Agent Forge from the GitHub release
limits: Judges whether the published package installs and carries its headline feature. Does not judge the quality of each merged change. Stops being valid when 0.27.0 is released.
status: superseded
decided_on:
review_by:
released_on: 2026-12-25
frozen_sha256: dafa9a2c63f6689e9c11e35c69b1fb39c0f1c19cfff6857a076e26d5ac326dff
aligned_with: ISO/IEC/IEEE 12207 validation and transition processes
---

# Release 0.26.0

## Goal

A person who installs 0.26.0 from the GitHub release gets a package that starts, and can invite someone to a chat.

## Evidence needed

| # | Signal | Where it comes from | Expected value or range | Command |
| --- | --- | --- | --- | --- |
| E1 | The wheel installs in a new environment and names its version | The wheel attached to the GitHub release | `{version}` | `python3 -m venv v && v/bin/pip -q install "agent-forge @ https://github.com/akoita/agent-forge/releases/download/v{version}/agent_forge-{version}-py3-none-any.whl" && v/bin/agent-forge --version` |
| E2 | The installed package has the command that invites someone to a chat | The same wheel | `--role` | `python3 -m venv v && v/bin/pip -q install "agent-forge @ https://github.com/akoita/agent-forge/releases/download/v{version}/agent_forge-{version}-py3-none-any.whl" && v/bin/agent-forge share --help` |
| E3 | The release run's "First verified fix" job passed | The release workflow run of the tag | passed | By hand: the owner opens the run of the tag |
| E4 | No open bug report says 0.26.0 cannot be installed or started | Issues labelled `bug` on GitHub | 0 | By hand: the owner reads the open bug reports |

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
| E1 | | | Pending | |
| E2 | | | Pending | |
| E3 | | | Pending | |
| E4 | | | Pending | |

## Decision

Not decided. The owner writes keep, adjust or roll back here, with the trigger that fired.

## Evidence

- `agent-forge release-review docs/product/release-0.26.0.md --gather --allow-host github.com --allow-host release-assets.githubusercontent.com --write` reads E1 and E2 and fills in Results.
- Frozen on 2026-12-25, after the owner approved the goal, the signals and the triggers. `released_on` is the planned date: correct it if the tag is made on another day.
- If the release ships under another number, write a new record for that number. Do not edit this one.
- C2 is 2027-01-02, about one week after the planned release.
- The chat invitation (`agent-forge share`) is in the Unreleased section of `CHANGELOG.md` on 2026-12-25. E2 holds for 0.26.0 even if a patch release ships that command first.
- Superseded on 2026-12-25: 0.26.0 was tagged and never published. See `release-0.26.1.md`.
