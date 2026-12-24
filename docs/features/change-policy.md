# Change policy

One file sets how large an agent's change may be and which files it may not touch. A verified run that breaks a rule fails with the rule's name (`partial`).

**Status:** protected paths and the change budget are available ([#853](https://github.com/akoita/agent-forge/issues/853)). Lane rules come with the intake lanes ([#839](https://github.com/akoita/agent-forge/issues/839)). Design: [ADR-068](../adr/068-change-policy-file-and-budget-clause.md). Epic [#849](https://github.com/akoita/agent-forge/issues/849).

## What it does

- Reads `~/.agent-forge/policy.toml` and the repository's `.agent-forge/policy.toml`.
- Adds the policy's `protected_paths` to the run's [protected paths](check-integrity.md): a change to one ends the run as `check_tampered`.
- Measures the verified patch against the `[budget]` rules. A change over budget fails the run's completion contract, clause `change_budget`.
- Tells the agent the budget before it starts, so it can plan a smaller change.

```mermaid
flowchart LR
    U["~/.agent-forge/policy.toml"] --> M["Merged policy:<br/>paths add up,<br/>stricter limit wins"]
    P[".agent-forge/policy.toml"] --> M
    M --> T["Task text: what to leave alone,<br/>how large the change may be"]
    M --> V["Verified patch"]
    V -->|"over budget"| F["verification_failed:<br/>change_budget (budget.max_files: 31, limit 20)"]
    V -->|"within budget"| C["completed"]
```

## Where it runs

`agent-forge run` with `--verify-command`. The SDK, the MCP server, Studio and the hosted service do not read the policy file yet.

## How to use it

Write `.agent-forge/policy.toml` in the repository, or `~/.agent-forge/policy.toml` for every project:

```toml
version = 1
protected_paths = ["tests", "conftest.py"]

[budget]
max_files = 20           # files added, edited, deleted or renamed
max_added_lines = 400
max_deleted_lines = 400
max_changed_lines = 600  # added plus deleted
```

Every key is optional. Then run as usual:

```bash
agent-forge run --repo . --task "Fix the rounding error" --verify-command "python -m pytest -q"
```

Expected result, when the change is too large: the run ends `verification_failed` and exits 1. The error and the report's `completion_contract` name the rule, for example `change_budget ... budget.max_files: 31, limit 20`. When the contract allows retries, the agent first gets the same message and can shrink its change.

| Rule | Counts |
| --- | --- |
| `max_files` | `diff --git` entries in the patch, binary files included |
| `max_added_lines` | Lines starting with `+` inside hunks |
| `max_deleted_lines` | Lines starting with `-` inside hunks |
| `max_changed_lines` | Added plus deleted lines |

### When both files exist

| Setting | Result |
| --- | --- |
| `protected_paths` | Both lists apply, with `[verify] protected_paths` and `--protect-path` |
| Each budget rule | The smaller limit applies, so a repository cannot loosen your budget |

A policy file with an unknown key, a bad value or `[lanes]` stops the run before it starts and says which key is wrong.

## How to test it

```bash
pytest tests/unit/test_change_policy.py -v
```

## Surfaces

| Surface | Entry point | Purpose |
| --- | --- | --- |
| Files | `~/.agent-forge/policy.toml`, `.agent-forge/policy.toml` | The policy |
| CLI | `agent-forge run --verify-command` | Applies it |
| Python | `agent_forge.policy` (`load_change_policy`, `apply_change_policy`, `diff_stats`) | Read, apply, measure |

## Limits

- The budget measures the patch of a patch run. A run whose result is declared output files has no patch to measure.
- `--allow-check-changes` permits changes to protected paths from the policy too, as it does for `[verify]`.
- Lane rules are not supported yet.
