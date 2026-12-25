# ADR-073: One change-policy file, enforced as a completion-contract clause

- **Status:** Accepted
- **Date:** 2026-12-24
- **Deciders:** `@akoita`
- **Issues:** [#853](https://github.com/akoita/agent-forge/issues/853), Epic [#849](https://github.com/akoita/agent-forge/issues/849)

## Context

Limits on what a run may change lived in several places: `--protect-path`, `[verify] protected_paths`, and nothing for the size of a change. #853 asks for one policy file evaluated in the core, where a violation blocks the run with the rule that failed. Lane rules depend on the intake lanes of Milestone 39.

## Decision

1. **Files:** `~/.agent-forge/policy.toml` and the repository's `.agent-forge/policy.toml`, `version = 1`, with `protected_paths` and `[budget]` (`max_files`, `max_added_lines`, `max_deleted_lines`, `max_changed_lines`). Unknown keys are errors. `[lanes]` in the repository's file holds the risk lanes and their rules, in the lanes file's format; the user's file may not set it, and setting lanes in both the policy and `.agent-forge/lanes.toml` is an error.
2. **Merge:** protected paths add up with every other source; for each budget rule the smaller limit wins. A repository can tighten the user's policy, never loosen it.
3. **Protected paths reuse check integrity (#827):** a change to one ends `check_tampered`. No second mechanism.
4. **The budget is a completion-contract clause, `change_budget`,** added to a verified run's contract. A violation fails the contract with the rule, its measured value and its limit; with retries allowed, the agent gets the same message first. Verification itself is unchanged.

```mermaid
flowchart LR
  U[user policy] --> M[merge: paths add up, stricter limit]
  P[repo policy] --> M
  M --> PP[protected paths -> check_tampered]
  M --> B[change_budget clause -> contract]
```

## Alternatives considered

| Alternative | Why not |
| --- | --- |
| A `[policy]` section in `agent-forge.toml` | Project files are already filtered key by key for trust; a separate file with a stricter-wins merge is simpler to reason about. |
| Enforce the budget inside verification | Mixes "did the check pass" with "is the change acceptable"; the contract already reports unmet requirements by name. |
| Count lines with `git diff --stat` in the sandbox | Needs the sandbox; the verified patch is already in memory. |

## Consequences

- Only `agent-forge run` reads the policy for now; the SDK, MCP server, Studio and hosted service follow.
- Line counts come from the unified diff, so a rename with no edits counts as one file and no lines.
