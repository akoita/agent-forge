# Orchestration comparison, 2026-12-10

Model `claude-haiku-5-5`, 7 tasks x 3 repeats, cap $2.00, spent $0.2532. Verified means the hidden tests pass in the sandbox.

## All tasks

| Config | Runs | Verified (95% CI) | Mean cost (95% CI) | Mean time (95% CI) | Conflicts / tickets | Runs interrupted (95% CI) | Delegations |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `single` | 21 | 21 (100%; 84% to 100%) | $0.0026 ($0.0023 to $0.0028) | 8 s (7 to 9) | - | 0 (0% to 16%) | 0 |
| `subagents` | 21 | 21 (100%; 84% to 100%) | $0.0032 ($0.0027 to $0.0037) | 9 s (8 to 10) | - | 0 (0% to 16%) | 0 |
| `super_agent` | 21 | 17 (81%; 60% to 92%) | $0.0063 ($0.0035 to $0.0092) | 16 s (12 to 19) | 0/33 | 4 (8% to 40%) | 0 |

## Multi-part tasks

| Config | Runs | Verified (95% CI) | Mean cost (95% CI) | Mean time (95% CI) | Conflicts / tickets | Runs interrupted (95% CI) | Delegations |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `single` | 9 | 9 (100%; 70% to 100%) | $0.0030 ($0.0026 to $0.0033) | 10 s (9 to 10) | - | 0 (0% to 30%) | 0 |
| `subagents` | 9 | 9 (100%; 70% to 100%) | $0.0040 ($0.0031 to $0.0049) | 12 s (10 to 13) | - | 0 (0% to 30%) | 0 |
| `super_agent` | 9 | 5 (56%; 27% to 81%) | $0.0117 ($0.0068 to $0.0165) | 24 s (20 to 27) | 0/21 | 4 (19% to 73%) | 0 |

## Single-part tasks

| Config | Runs | Verified (95% CI) | Mean cost (95% CI) | Mean time (95% CI) | Conflicts / tickets | Runs interrupted (95% CI) | Delegations |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `single` | 12 | 12 (100%; 76% to 100%) | $0.0022 ($0.0020 to $0.0025) | 7 s (6 to 8) | - | 0 (0% to 24%) | 0 |
| `subagents` | 12 | 12 (100%; 76% to 100%) | $0.0026 ($0.0023 to $0.0028) | 7 s (7 to 8) | - | 0 (0% to 24%) | 0 |
| `super_agent` | 12 | 12 (100%; 76% to 100%) | $0.0024 ($0.0021 to $0.0026) | 10 s (9 to 11) | 0/12 | 0 (0% to 24%) | 0 |

## Runs

| Task | Config | Repeat | Verified | Cost | Time | Tickets | Detail |
| --- | --- | --- | --- | --- | --- | --- | --- |
| fix-health-status | `single` | 1 | yes | $0.0018 | 6 s | - | completed |
| fix-health-status | `subagents` | 1 | yes | $0.0028 | 8 s | - | completed |
| fix-health-status | `super_agent` | 1 | yes | $0.0018 | 7 s | 1 | integrated x1 |
| fix-pagination-offset | `single` | 1 | yes | $0.0027 | 8 s | - | completed |
| fix-pagination-offset | `subagents` | 1 | yes | $0.0028 | 8 s | - | completed |
| fix-pagination-offset | `super_agent` | 1 | yes | $0.0022 | 10 s | 1 | integrated x1 |
| fix-multi-file-summary | `single` | 1 | yes | $0.0021 | 6 s | - | completed |
| fix-multi-file-summary | `subagents` | 1 | yes | $0.0022 | 6 s | - | completed |
| fix-multi-file-summary | `super_agent` | 1 | yes | $0.0030 | 12 s | 1 | integrated x1 |
| fix-retry-backoff | `single` | 1 | yes | $0.0021 | 7 s | - | completed |
| fix-retry-backoff | `subagents` | 1 | yes | $0.0021 | 6 s | - | completed |
| fix-retry-backoff | `super_agent` | 1 | yes | $0.0027 | 12 s | 1 | integrated x1 |
| split-text-and-money | `single` | 1 | yes | $0.0032 | 10 s | - | completed |
| split-text-and-money | `subagents` | 1 | yes | $0.0026 | 9 s | - | completed |
| split-text-and-money | `super_agent` | 1 | no | $0.0099 | 24 s | 2 | blocked_on_human x1, integrated x1 |
| multi-three-modules | `single` | 1 | yes | $0.0032 | 9 s | - | completed |
| multi-three-modules | `subagents` | 1 | yes | $0.0049 | 14 s | - | completed |
| multi-three-modules | `super_agent` | 1 | no | $0.0220 | 31 s | 3 | blocked_on_human x3 |
| multi-dependent-median | `single` | 1 | yes | $0.0024 | 9 s | - | completed |
| multi-dependent-median | `subagents` | 1 | yes | $0.0048 | 12 s | - | completed |
| multi-dependent-median | `super_agent` | 1 | yes | $0.0042 | 16 s | 2 | integrated x2 |
| fix-health-status | `single` | 2 | yes | $0.0018 | 5 s | - | completed |
| fix-health-status | `subagents` | 2 | yes | $0.0027 | 7 s | - | completed |
| fix-health-status | `super_agent` | 2 | yes | $0.0018 | 7 s | 1 | integrated x1 |
| fix-pagination-offset | `single` | 2 | yes | $0.0027 | 8 s | - | completed |
| fix-pagination-offset | `subagents` | 2 | yes | $0.0030 | 9 s | - | completed |
| fix-pagination-offset | `super_agent` | 2 | yes | $0.0022 | 10 s | 1 | integrated x1 |
| fix-multi-file-summary | `single` | 2 | yes | $0.0021 | 6 s | - | completed |
| fix-multi-file-summary | `subagents` | 2 | yes | $0.0032 | 9 s | - | completed |
| fix-multi-file-summary | `super_agent` | 2 | yes | $0.0023 | 10 s | 1 | integrated x1 |
| fix-retry-backoff | `single` | 2 | yes | $0.0021 | 7 s | - | completed |
| fix-retry-backoff | `subagents` | 2 | yes | $0.0020 | 5 s | - | completed |
| fix-retry-backoff | `super_agent` | 2 | yes | $0.0028 | 12 s | 1 | integrated x1 |
| split-text-and-money | `single` | 2 | yes | $0.0023 | 8 s | - | completed |
| split-text-and-money | `subagents` | 2 | yes | $0.0025 | 10 s | - | completed |
| split-text-and-money | `super_agent` | 2 | yes | $0.0110 | 27 s | 2 | integrated x2 |
| multi-three-modules | `single` | 2 | yes | $0.0035 | 11 s | - | completed |
| multi-three-modules | `subagents` | 2 | yes | $0.0066 | 16 s | - | completed |
| multi-three-modules | `super_agent` | 2 | no | $0.0229 | 31 s | 3 | blocked_on_human x3 |
| multi-dependent-median | `single` | 2 | yes | $0.0039 | 11 s | - | completed |
| multi-dependent-median | `subagents` | 2 | yes | $0.0042 | 12 s | - | completed |
| multi-dependent-median | `super_agent` | 2 | yes | $0.0044 | 18 s | 2 | integrated x2 |
| fix-health-status | `single` | 3 | yes | $0.0018 | 5 s | - | completed |
| fix-health-status | `subagents` | 3 | yes | $0.0020 | 6 s | - | completed |
| fix-health-status | `super_agent` | 3 | yes | $0.0019 | 9 s | 1 | integrated x1 |
| fix-pagination-offset | `single` | 3 | yes | $0.0019 | 6 s | - | completed |
| fix-pagination-offset | `subagents` | 3 | yes | $0.0029 | 8 s | - | completed |
| fix-pagination-offset | `super_agent` | 3 | yes | $0.0022 | 9 s | 1 | integrated x1 |
| fix-multi-file-summary | `single` | 3 | yes | $0.0030 | 10 s | - | completed |
| fix-multi-file-summary | `subagents` | 3 | yes | $0.0030 | 8 s | - | completed |
| fix-multi-file-summary | `super_agent` | 3 | yes | $0.0029 | 11 s | 1 | integrated x1 |
| fix-retry-backoff | `single` | 3 | yes | $0.0028 | 8 s | - | completed |
| fix-retry-backoff | `subagents` | 3 | yes | $0.0021 | 6 s | - | completed |
| fix-retry-backoff | `super_agent` | 3 | yes | $0.0026 | 11 s | 1 | integrated x1 |
| split-text-and-money | `single` | 3 | yes | $0.0025 | 10 s | - | completed |
| split-text-and-money | `subagents` | 3 | yes | $0.0026 | 10 s | - | completed |
| split-text-and-money | `super_agent` | 3 | yes | $0.0080 | 23 s | 2 | integrated x2 |
| multi-three-modules | `single` | 3 | yes | $0.0032 | 9 s | - | completed |
| multi-three-modules | `subagents` | 3 | yes | $0.0034 | 10 s | - | completed |
| multi-three-modules | `super_agent` | 3 | no | $0.0180 | 25 s | 3 | blocked_on_human x3 |
| multi-dependent-median | `single` | 3 | yes | $0.0025 | 10 s | - | completed |
| multi-dependent-median | `subagents` | 3 | yes | $0.0041 | 12 s | - | completed |
| multi-dependent-median | `super_agent` | 3 | yes | $0.0045 | 18 s | 2 | integrated x2 |
