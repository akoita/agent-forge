# Swarm eval, 2026-12-07

Model `claude-haiku-5-5`, 5 tasks, total cap $2.00, spent $0.0586. Verified means the hidden tests pass in the sandbox.

| Config | Runs | Verified | 95% CI | Mean cost | Mean time | Decisions | Judge right when members differ |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `single` | 5 | 5 (100%) | 57% to 100% | $0.0010 | 7 s | 1 | - |
| `single_matched` | 5 | 5 (100%) | 57% to 100% | $0.0008 | 7 s | 1 | - |
| `best_of_n_2` | 5 | 5 (100%) | 57% to 100% | $0.0024 | 13 s | 2 | - |
| `best_of_n_3` | 5 | 5 (100%) | 57% to 100% | $0.0034 | 16 s | 2 | - |
| `split` | 1 | 0 (0%) | 0% to 79% | $0.0037 | 18 s | 1 | - |
| `critic` | 5 | 5 (100%) | 57% to 100% | $0.0033 | 25 s | 1.8 | - |

## Runs

| Task | Config | Verified | Cost | Time | Detail |
| --- | --- | --- | --- | --- | --- |
| fix-health-status | `single` | yes | $0.0009 | 8 s | ready |
| fix-health-status | `best_of_n_2` | yes | $0.0016 | 9 s | 2 of 2 members ready. |
| fix-health-status | `best_of_n_3` | yes | $0.0023 | 14 s | 3 of 3 members ready. |
| fix-health-status | `critic` | yes | $0.0011 | 11 s | review: The reviewers found nothing to report. |
| fix-health-status | `single_matched` | yes | $0.0006 | 6 s | 1 attempts, target $0.0023 |
| fix-pagination-offset | `single` | yes | $0.0008 | 6 s | ready |
| fix-pagination-offset | `best_of_n_2` | yes | $0.0024 | 13 s | 2 of 2 members ready. |
| fix-pagination-offset | `best_of_n_3` | yes | $0.0033 | 16 s | 3 of 3 members ready. |
| fix-pagination-offset | `critic` | yes | $0.0013 | 12 s | review: The reviewers found nothing to report. |
| fix-pagination-offset | `single_matched` | yes | $0.0007 | 6 s | 1 attempts, target $0.0033 |
| fix-multi-file-summary | `single` | yes | $0.0010 | 7 s | ready |
| fix-multi-file-summary | `best_of_n_2` | yes | $0.0027 | 16 s | 2 of 2 members ready. |
| fix-multi-file-summary | `best_of_n_3` | yes | $0.0034 | 15 s | 3 of 3 members ready. |
| fix-multi-file-summary | `critic` | yes | $0.0016 | 15 s | review: The reviewers found nothing to report. |
| fix-multi-file-summary | `single_matched` | yes | $0.0008 | 7 s | 1 attempts, target $0.0034 |
| fix-retry-backoff | `single` | yes | $0.0008 | 6 s | ready |
| fix-retry-backoff | `best_of_n_2` | yes | $0.0021 | 11 s | 2 of 2 members ready. |
| fix-retry-backoff | `best_of_n_3` | yes | $0.0032 | 15 s | 3 of 3 members ready. |
| fix-retry-backoff | `critic` | yes | $0.0049 | 41 s | review: 1 of 1 claims hold. |
| fix-retry-backoff | `single_matched` | yes | $0.0007 | 6 s | 1 attempts, target $0.0049 |
| split-text-and-money | `single` | yes | $0.0014 | 10 s | ready |
| split-text-and-money | `best_of_n_2` | yes | $0.0034 | 16 s | 2 of 2 members ready. |
| split-text-and-money | `best_of_n_3` | yes | $0.0048 | 21 s | 3 of 3 members ready. |
| split-text-and-money | `split` | no | $0.0038 | 18 s | Fix cents ended blocked_on_human: Verification failed after 2 attempt(s): Independent check failed (exit 1): `python3 -m |
| split-text-and-money | `critic` | yes | $0.0076 | 48 s | review: 1 of 1 claims hold. |
| split-text-and-money | `single_matched` | yes | $0.0013 | 10 s | 1 attempts, target $0.0076 |
