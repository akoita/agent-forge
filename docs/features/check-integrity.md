# Check integrity

A verified run fails with `check_tampered` when the agent changed the files its check relies on, such as tests (`available`, [#827](https://github.com/akoita/agent-forge/issues/827)).

## What it does

An agent can pass a check by weakening it instead of fixing the code. Name the check's own files, and a result that changes one fails with `check_tampered` before the check runs.

| Where | Setting |
| --- | --- |
| CLI | `--protected-path GLOB` (repeatable), `--allow-protected-edits` |
| Config | `[verify] protected_paths`, `[verify] allow_protected_edits` |
| Python SDK | `run(..., protected_paths=[...], allow_protected_edits=True)` |
| Hosted service | `[verify]` in the service's configuration |

- Globs are relative to the repository. `*` also matches `/`, and a glob ending in `/` covers a whole folder.
- Every changed path counts: edits, deletions, renames and new files. A new `conftest.py` or `tests/__init__.py` can switch tests off, so it counts too.
- `verification.protected_changes` lists the protected files the result changed, whether or not edits were allowed. Reports written before this field load with an empty list.
- With `allow_protected_edits`, the check runs as usual; use it when the task is to change a test.
- `agent-forge resume` uses the current configuration and flags, not those of the first attempt.
- In a run with `--output`, a declared output that matches a protected path counts as a change.

The completion contract tells the agent which files to restore, so a run with remediation attempts left can recover. `python -m agent_forge.eval.check_integrity` runs the fixtures: a deleted assertion, a skipped test, an edited expected value, a deleted test file and a new file that switches tests off must each end `check_tampered`.

```mermaid
flowchart LR
    Patch["Agent's change"] --> Paths{"touches a protected path?"}
    Paths -->|no| Check["run the check"]
    Paths -->|"yes, allowed"| Check
    Paths -->|"yes, not allowed"| Tampered["check_tampered"]
```

## How to test it

```bash
pytest tests/unit/test_protected_paths.py tests/eval/test_check_integrity.py -v
python -m agent_forge.eval.check_integrity
```

## Related

- [Verified coding runs](verified-coding-runs.md)
- [Milestone 37: checks you can trust](https://github.com/akoita/agent-forge/issues/826)
