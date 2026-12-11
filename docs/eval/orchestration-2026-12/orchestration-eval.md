# Orchestration comparison, 2026-12-11

Model `claude-haiku-5-5`, 7 tasks x 3 repeats, cap $2.00, spent $0.2276. Verified means the hidden tests pass in the sandbox.

## All tasks

| Config | Runs | Verified (95% CI) | Mean cost (95% CI) | Mean time (95% CI) | Conflicts / tickets | Runs interrupted (95% CI) | Delegations |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `single` | 21 | 21 (100%; 84% to 100%) | $0.0032 ($0.0027 to $0.0036) | 10 s (9 to 11) | - | 0 (0% to 16%) | 0 |
| `subagents` | 21 | 21 (100%; 84% to 100%) | $0.0033 ($0.0029 to $0.0037) | 10 s (9 to 11) | - | 0 (0% to 16%) | 0 |
| `super_agent` | 21 | 21 (100%; 84% to 100%) | $0.0044 ($0.0035 to $0.0053) | 15 s (13 to 16) | 0/30 | 0 (0% to 16%) | 0 |

## Multi-part tasks

| Config | Runs | Verified (95% CI) | Mean cost (95% CI) | Mean time (95% CI) | Conflicts / tickets | Runs interrupted (95% CI) | Delegations |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `single` | 9 | 9 (100%; 70% to 100%) | $0.0036 ($0.0027 to $0.0044) | 11 s (9 to 12) | - | 0 (0% to 30%) | 0 |
| `subagents` | 9 | 9 (100%; 70% to 100%) | $0.0040 ($0.0034 to $0.0045) | 12 s (11 to 13) | - | 0 (0% to 30%) | 0 |
| `super_agent` | 9 | 9 (100%; 70% to 100%) | $0.0062 ($0.0049 to $0.0075) | 17 s (15 to 19) | 0/18 | 0 (0% to 30%) | 0 |

## Single-part tasks

| Config | Runs | Verified (95% CI) | Mean cost (95% CI) | Mean time (95% CI) | Conflicts / tickets | Runs interrupted (95% CI) | Delegations |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `single` | 12 | 12 (100%; 76% to 100%) | $0.0029 ($0.0025 to $0.0033) | 9 s (8 to 10) | - | 0 (0% to 24%) | 0 |
| `subagents` | 12 | 12 (100%; 76% to 100%) | $0.0028 ($0.0025 to $0.0031) | 8 s (8 to 9) | - | 0 (0% to 24%) | 0 |
| `super_agent` | 12 | 12 (100%; 76% to 100%) | $0.0030 ($0.0028 to $0.0032) | 13 s (12 to 14) | 0/12 | 0 (0% to 24%) | 0 |

## Runs

| Task | Config | Repeat | Verified | Cost | Time | Tickets | Detail |
| --- | --- | --- | --- | --- | --- | --- | --- |
| fix-health-status | `single` | 1 | yes | $0.0025 | 7 s | - | completed |
| fix-health-status | `subagents` | 1 | yes | $0.0027 | 8 s | - | completed |
| fix-health-status | `super_agent` | 1 | yes | $0.0032 | 12 s | 1 | integrated x1 |
| fix-pagination-offset | `single` | 1 | yes | $0.0043 | 12 s | - | completed |
| fix-pagination-offset | `subagents` | 1 | yes | $0.0021 | 8 s | - | completed |
| fix-pagination-offset | `super_agent` | 1 | yes | $0.0027 | 12 s | 1 | integrated x1 |
| fix-multi-file-summary | `single` | 1 | yes | $0.0029 | 10 s | - | completed |
| fix-multi-file-summary | `subagents` | 1 | yes | $0.0031 | 9 s | - | completed |
| fix-multi-file-summary | `super_agent` | 1 | yes | $0.0030 | 13 s | 1 | integrated x1 |
| fix-retry-backoff | `single` | 1 | yes | $0.0020 | 7 s | - | completed |
| fix-retry-backoff | `subagents` | 1 | yes | $0.0029 | 9 s | - | completed |
| fix-retry-backoff | `super_agent` | 1 | yes | $0.0035 | 15 s | 1 | integrated x1 |
| split-text-and-money | `single` | 1 | yes | $0.0022 | 8 s | - | completed |
| split-text-and-money | `subagents` | 1 | yes | $0.0041 | 12 s | - | completed |
| split-text-and-money | `super_agent` | 1 | yes | $0.0040 | 12 s | 2 | integrated x2 |
| multi-three-modules | `single` | 1 | yes | $0.0031 | 10 s | - | completed |
| multi-three-modules | `subagents` | 1 | yes | $0.0031 | 12 s | - | completed |
| multi-three-modules | `super_agent` | 1 | yes | $0.0087 | 16 s | 3 | integrated x3 |
| multi-dependent-median | `single` | 1 | yes | $0.0034 | 11 s | - | completed |
| multi-dependent-median | `subagents` | 1 | yes | $0.0030 | 10 s | - | completed |
| multi-dependent-median | `super_agent` | 1 | yes | $0.0049 | 22 s | 1 | integrated x1 |
| fix-health-status | `single` | 2 | yes | $0.0031 | 8 s | - | completed |
| fix-health-status | `subagents` | 2 | yes | $0.0035 | 8 s | - | completed |
| fix-health-status | `super_agent` | 2 | yes | $0.0032 | 13 s | 1 | integrated x1 |
| fix-pagination-offset | `single` | 2 | yes | $0.0026 | 7 s | - | completed |
| fix-pagination-offset | `subagents` | 2 | yes | $0.0021 | 8 s | - | completed |
| fix-pagination-offset | `super_agent` | 2 | yes | $0.0028 | 12 s | 1 | integrated x1 |
| fix-multi-file-summary | `single` | 2 | yes | $0.0036 | 11 s | - | completed |
| fix-multi-file-summary | `subagents` | 2 | yes | $0.0029 | 7 s | - | completed |
| fix-multi-file-summary | `super_agent` | 2 | yes | $0.0027 | 10 s | 1 | integrated x1 |
| fix-retry-backoff | `single` | 2 | yes | $0.0028 | 9 s | - | completed |
| fix-retry-backoff | `subagents` | 2 | yes | $0.0020 | 6 s | - | completed |
| fix-retry-backoff | `super_agent` | 2 | yes | $0.0026 | 13 s | 1 | integrated x1 |
| split-text-and-money | `single` | 2 | yes | $0.0031 | 11 s | - | completed |
| split-text-and-money | `subagents` | 2 | yes | $0.0049 | 13 s | - | completed |
| split-text-and-money | `super_agent` | 2 | yes | $0.0065 | 19 s | 2 | integrated x2 |
| multi-three-modules | `single` | 2 | yes | $0.0057 | 15 s | - | completed |
| multi-three-modules | `subagents` | 2 | yes | $0.0033 | 11 s | - | completed |
| multi-three-modules | `super_agent` | 2 | yes | $0.0075 | 17 s | 3 | integrated x3 |
| multi-dependent-median | `single` | 2 | yes | $0.0056 | 13 s | - | completed |
| multi-dependent-median | `subagents` | 2 | yes | $0.0049 | 15 s | - | completed |
| multi-dependent-median | `super_agent` | 2 | yes | $0.0025 | 13 s | 1 | integrated x1 |
| fix-health-status | `single` | 3 | yes | $0.0025 | 7 s | - | completed |
| fix-health-status | `subagents` | 3 | yes | $0.0026 | 7 s | - | completed |
| fix-health-status | `super_agent` | 3 | yes | $0.0034 | 14 s | 1 | integrated x1 |
| fix-pagination-offset | `single` | 3 | yes | $0.0036 | 11 s | - | completed |
| fix-pagination-offset | `subagents` | 3 | yes | $0.0036 | 11 s | - | completed |
| fix-pagination-offset | `super_agent` | 3 | yes | $0.0028 | 13 s | 1 | integrated x1 |
| fix-multi-file-summary | `single` | 3 | yes | $0.0029 | 10 s | - | completed |
| fix-multi-file-summary | `subagents` | 3 | yes | $0.0030 | 9 s | - | completed |
| fix-multi-file-summary | `super_agent` | 3 | yes | $0.0038 | 16 s | 1 | integrated x1 |
| fix-retry-backoff | `single` | 3 | yes | $0.0018 | 6 s | - | completed |
| fix-retry-backoff | `subagents` | 3 | yes | $0.0028 | 10 s | - | completed |
| fix-retry-backoff | `super_agent` | 3 | yes | $0.0025 | 13 s | 1 | integrated x1 |
| split-text-and-money | `single` | 3 | yes | $0.0021 | 8 s | - | completed |
| split-text-and-money | `subagents` | 3 | yes | $0.0040 | 12 s | - | completed |
| split-text-and-money | `super_agent` | 3 | yes | $0.0066 | 16 s | 2 | integrated x2 |
| multi-three-modules | `single` | 3 | yes | $0.0032 | 11 s | - | completed |
| multi-three-modules | `subagents` | 3 | yes | $0.0033 | 13 s | - | completed |
| multi-three-modules | `super_agent` | 3 | yes | $0.0083 | 15 s | 3 | integrated x3 |
| multi-dependent-median | `single` | 3 | yes | $0.0039 | 11 s | - | completed |
| multi-dependent-median | `subagents` | 3 | yes | $0.0050 | 13 s | - | completed |
| multi-dependent-median | `super_agent` | 3 | yes | $0.0066 | 22 s | 1 | integrated x1 |
