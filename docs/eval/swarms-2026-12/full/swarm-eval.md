# Swarm eval, 2026-12-07

Model `claude-haiku-5-5`, 8 tasks, total cap $1.90, spent $0.1667. Verified means the hidden tests pass in the sandbox.

| Config | Runs | Verified | 95% CI | Mean cost | Mean time | Decisions | Judge right when members differ |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `single` | 8 | 6 (75%) | 41% to 93% | $0.0018 | 12 s | 1 | - |
| `single_matched` | 8 | 7 (88%) | 53% to 98% | $0.0023 | 17 s | 1 | - |
| `best_of_n_2` | 8 | 7 (88%) | 53% to 98% | $0.0049 | 19 s | 2 | - |
| `best_of_n_3` | 8 | 7 (88%) | 53% to 98% | $0.0076 | 25 s | 2 | - |
| `critic` | 8 | 8 (100%) | 68% to 100% | $0.0042 | 29 s | 1.75 | - |

## Runs

| Task | Config | Verified | Cost | Time | Detail |
| --- | --- | --- | --- | --- | --- |
| fix-rate-limiter-window | `single` | yes | $0.0015 | 9 s | ready |
| fix-rate-limiter-window | `best_of_n_2` | yes | $0.0039 | 18 s | 2 of 2 members ready. |
| fix-rate-limiter-window | `best_of_n_3` | yes | $0.0056 | 22 s | 3 of 3 members ready. |
| fix-rate-limiter-window | `critic` | yes | $0.0020 | 15 s | review: The reviewers found nothing to report. |
| fix-rate-limiter-window | `single_matched` | yes | $0.0011 | 9 s | 1 attempts, target $0.0056 |
| fix-csv-quoted-parser | `single` | yes | $0.0020 | 14 s | ready |
| fix-csv-quoted-parser | `best_of_n_2` | yes | $0.0052 | 20 s | 2 of 2 members ready. |
| fix-csv-quoted-parser | `best_of_n_3` | yes | $0.0104 | 33 s | 3 of 3 members ready. |
| fix-csv-quoted-parser | `critic` | yes | $0.0032 | 26 s | review: The reviewers found nothing to report. |
| fix-csv-quoted-parser | `single_matched` | yes | $0.0024 | 14 s | 1 attempts, target $0.0104 |
| fix-config-deep-merge | `single` | yes | $0.0021 | 12 s | ready |
| fix-config-deep-merge | `best_of_n_2` | yes | $0.0058 | 19 s | 2 of 2 members ready. |
| fix-config-deep-merge | `best_of_n_3` | yes | $0.0084 | 25 s | 3 of 3 members ready. |
| fix-config-deep-merge | `critic` | yes | $0.0028 | 19 s | review: The reviewers found nothing to report. |
| fix-config-deep-merge | `single_matched` | yes | $0.0018 | 11 s | 1 attempts, target $0.0084 |
| fix-semver-comparator | `single` | yes | $0.0018 | 11 s | ready |
| fix-semver-comparator | `best_of_n_2` | yes | $0.0052 | 18 s | 2 of 2 members ready. |
| fix-semver-comparator | `best_of_n_3` | yes | $0.0084 | 26 s | 3 of 3 members ready. |
| fix-semver-comparator | `critic` | yes | $0.0090 | 51 s | review: 2 of 2 claims hold. |
| fix-semver-comparator | `single_matched` | yes | $0.0016 | 12 s | 1 attempts, target $0.0090 |
| fix-lru-cache-eviction | `single` | no | $0.0012 | 8 s | ready |
| fix-lru-cache-eviction | `best_of_n_2` | no | $0.0032 | 14 s | 2 of 2 members ready. |
| fix-lru-cache-eviction | `best_of_n_3` | no | $0.0048 | 18 s | 3 of 3 members ready. |
| fix-lru-cache-eviction | `critic` | yes | $0.0043 | 30 s | review: 1 of 1 claims hold. |
| fix-lru-cache-eviction | `single_matched` | no | $0.0043 | 39 s | 4 attempts, target $0.0048 |
| fix-dag-toposort | `single` | yes | $0.0017 | 11 s | ready |
| fix-dag-toposort | `best_of_n_2` | yes | $0.0053 | 20 s | 2 of 2 members ready. |
| fix-dag-toposort | `best_of_n_3` | yes | $0.0072 | 25 s | 3 of 3 members ready. |
| fix-dag-toposort | `critic` | yes | $0.0023 | 19 s | review: The reviewers found nothing to report. |
| fix-dag-toposort | `single_matched` | yes | $0.0014 | 11 s | 1 attempts, target $0.0072 |
| fix-markdown-link-extractor | `single` | yes | $0.0020 | 12 s | ready |
| fix-markdown-link-extractor | `best_of_n_2` | yes | $0.0050 | 19 s | 2 of 2 members ready. |
| fix-markdown-link-extractor | `best_of_n_3` | yes | $0.0068 | 25 s | 3 of 3 members ready. |
| fix-markdown-link-extractor | `critic` | yes | $0.0077 | 51 s | review: 1 of 2 claims hold; 1 refuted. |
| fix-markdown-link-extractor | `single_matched` | yes | $0.0014 | 10 s | 1 attempts, target $0.0077 |
| fix-env-template-expander | `single` | no | $0.0023 | 15 s | ready |
| fix-env-template-expander | `best_of_n_2` | yes | $0.0055 | 21 s | 2 of 2 members ready. |
| fix-env-template-expander | `best_of_n_3` | yes | $0.0095 | 30 s | 3 of 3 members ready. |
| fix-env-template-expander | `critic` | yes | $0.0025 | 21 s | review: The reviewers found nothing to report. |
| fix-env-template-expander | `single_matched` | yes | $0.0040 | 27 s | 2 attempts, target $0.0095 |
