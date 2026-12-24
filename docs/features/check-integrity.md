# Protect the check from the agent

Name the files your check relies on, and a run that changes them is not verified (`available`).

## Why

The verify command runs on a clean checkout with the agent's whole patch applied, test files included. An agent that deletes an assertion, skips a test or edits an expected value can therefore pass its own check. Protected paths catch that.

## Protect files

```bash
agent-forge run --repo . \
  --task "Fix the rounding error in the cart total" \
  --verify-command "python -m pytest -q" \
  --protect-path tests --protect-path conftest.py
```

If the change touches a protected file, the run ends as `check_tampered` and exits 1, even when the check passes. The agent is told in advance which files are protected.

| Where | How |
| --- | --- |
| CLI | `--protect-path PATH`, repeatable |
| Every run of a project or user | `protected_paths` under `[verify]` in `agent-forge.toml` or `~/.agent-forge/config.toml`, or in a [change policy](change-policy.md) file |
| Python SDK | `agent.run(..., protected_paths=["tests"])` |
| MCP server | `protected_paths` of `start_verified_run` |
| Hosted service | The operator's `[verify]` settings, for coding tasks |

All sources add up. A project file can add paths, never remove yours.

## Write patterns

Patterns follow `.gitignore` rules, relative to the repository root:

| Pattern | Covers |
| --- | --- |
| `tests` | Every file or folder named `tests`, at any depth, with its content |
| `src/tests` | That folder only |
| `**/test_*.py` | Matching files at any depth |
| `src/*.py` | Files directly in `src` |

Protect everything that decides the result, not only the tests: the test runner's settings, shared fixtures, expected outputs, the script your verify command calls, and `agent-forge.toml` itself.

## Allow a test change

A real fix often updates tests. When the task calls for it, start the run with `--allow-check-changes` (`allow_check_changes=True` in the SDK, `allow_check_changes = true` in your user config). The run can then be `verified`, and the report still lists the files so you can review them. A project's own `agent-forge.toml` cannot give this permission.

## Read the result

`verification.integrity` in the JSON report is `null` when nothing was protected. Otherwise:

```json
{
  "protected_paths": ["tests", "conftest.py"],
  "touched": ["tests/test_cart.py"],
  "allowed": false
}
```

`touched` lists added, edited and deleted files. A moved file counts at both its old and new path. `verification.exit_code` still says how the check itself ended.

```mermaid
flowchart LR
  P[Agent's change] --> C[Verify command on a clean checkout]
  C --> T{Protected file changed?}
  T -->|no| R[verified or check_failed]
  T -->|yes, allowed| L[verified or check_failed, files listed]
  T -->|yes| X[check_tampered]
```

## Limits

- Nothing is protected until you name it. A pattern that matches no file is not reported, so check the spelling.
- It sees which files changed, not whether the change weakened them.
- It does not cover the checks of Super-Agent threads in Studio.
- With `--output`, only the declared outputs are compared, because nothing else reaches the check.

## How to test it

```bash
pytest tests/unit/test_check_integrity.py -q
python -m agent_forge.eval --suite smoke --assert-gates
```

The second command runs three scripted agents that pass by weakening a test. The gate fails unless each ends as `check_tampered`.

## Related

- [Verified coding runs](verified-coding-runs.md)
- [Configuration](../configuration.md)
