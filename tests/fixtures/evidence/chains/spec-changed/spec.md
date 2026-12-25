---
record: spec
title: Health check
status: decided
frozen_sha256: 5397436cbba7ae77f36265c04639dcc92b707a82aa8e2480aae324812cd9d022
---
## Goal
`/health` answers 200 when the service is up.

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

