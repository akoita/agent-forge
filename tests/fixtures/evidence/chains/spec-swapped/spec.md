---
record: spec
title: Health check
status: decided
frozen_sha256: 853ac12b6acfb93d8a3922434dd99b0d8f343e911b551b94834546bc46cdfc76
---
## Goal
`/health` answers 204 when the service is up.

## Non-goals
No new dependency.

## Acceptance checks
| # | What must be true | Command |
| --- | --- | --- |
| 1 | The health test passes | `python -m pytest -q tests/test_health.py` |
| 2 | The page reads well | By hand: the owner reads the status page |

## Check files
None: the test is written by the change.

## Notes
Not frozen: this section may change after approval.
