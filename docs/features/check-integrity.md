# Protect the check from the agent

Stop an agent from passing by weakening its own tests, or see when it might have (`available`).

## Why

The verify command runs on a clean checkout with the agent's whole patch applied, test files included. An agent that deletes an assertion, skips a test or edits an expected value can therefore pass its own check.

Two guards help. Both are off until you turn them on:

| Guard | What it does | Use it when |
| --- | --- | --- |
| [Protected paths](#protect-files) | Fails the run when the change touches a file you named | The task should not change those files |
| [Original tests](#see-whether-the-original-tests-still-pass) | Reports edited tests whose original version fails. The run stays `verified`. | You want to know which test edits to read first |

## See whether the original tests still pass

Set `compare_original_tests = true` under `[verify]` in your user config. A project's own file cannot change it. When a passing change then edits or deletes tests that already existed, the check runs again with those files as they were before. The summary has an **Original tests** row:

| It says | Meaning |
| --- | --- |
| `pass too` | The edits did not loosen anything the check can see |
| `FAIL, only the edited versions pass: tests/test_cart.py` | Read that diff. Either the test was weakened, or the task changed what the code should do. |
| `cannot judge, they use code this change moved or removed: tests/test_cart.py (cart_total is no longer in shop/cart.py)` | The original test asks for code that is gone, so it cannot run. Read the diff only if the move itself surprises you. |
| `not checked: ...` | No time was left, or the extra run could not start |

**Expect false alarms.** A change that alters behaviour on purpose must edit its tests, and the originals then fail. In a [replay of 24 merged changes](../eval/check-integrity-replay-2026-12.md), 7 of the 20 compared were reported as failing and none had weakened a test.

**Moved or removed code is set aside.** An original is `cannot judge` when it names a file the change deleted, or a file together with a name the change removed from it, and its failing output names the same thing. A name counts only when it is made of several words, such as `cart_total` or `cartTotal`, or has 12 characters or more. No test runner's messages are read for this. A file is judged as a whole, so one that is set aside can also hold a test that fails for another reason.

New tests are never reported. The extra runs share the time limit of the check, `check_timeout_seconds`. If several edited tests fail together, each is then checked alone, up to 10 files.

Files with usual test names count, such as those in a `tests` folder, `test_*`, `*_test.*` and `*.spec.*`, and so do protected paths. Name others with `test_paths` under `[verify]`.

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
| CLI | `--protect-path PATH`, repeatable, with `--verify-command` or `--spec` |
| Every run of a project or user | `protected_paths` under `[verify]` in `agent-forge.toml` or `~/.agent-forge/config.toml`, or in a [change policy](change-policy.md) file |
| Python SDK | `agent.run(..., protected_paths=["tests"])` |
| [Super-Agent threads](studio-super-agent.md) | `[verify]` in `~/.agent-forge/config.toml`. Such a thread keeps its work, waits for you and cannot land. |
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

`verification.original_tests` is `null` when the comparison is off, no existing test was edited, or the check failed. Otherwise:

```json
{
  "files": ["tests/test_cart.py"],
  "status": "failed",
  "exit_code": 1,
  "failing": ["tests/test_cart.py"],
  "outdated": {},
  "complete": true,
  "output": "..."
}
```

`status` is `passed`, `failed`, `outdated`, `cut_short` or `error`. `outdated` maps each original that cannot run on the changed code to the moved or removed code it uses, and those files are not in `failing`. The status is `outdated` when no original fails for another reason. `exit_code` is the result with the original files; the edited ones are in `verification.exit_code`. When `complete` is `false`, `failing` names candidates that were not singled out.

`touched` lists added, edited and deleted files. A moved file counts at both its old and new path. `verification.exit_code` still says how the check itself ended.

```mermaid
flowchart LR
  P[Agent's change] --> C[Verify command on a clean checkout]
  C --> T{Protected file changed?}
  T -->|no| R[verified or check_failed]
  T -->|yes, allowed| R
  R -->|verified, existing tests edited, comparison on| O[Check again with the original tests, report the result]
  T -->|yes| X[check_tampered]
```

## Read what a ticket did to its check

Each checked Super-Agent change records what it did to its own check, even when nothing is protected. The pull request and the [issue report](super-agent-and-systems.md) show it as **Changed its own check**. It is kept in the ticket's `metadata.check_integrity`:

| Key | Holds |
| --- | --- |
| `protected` | Protected files the change touches |
| `allowed` | Whether your settings allow that |
| `edited` | Existing tests it edits or deletes, and files the check command names |
| `files`, `more` | The files it touches, up to 200, and how many more |
| `unknown` | `true` when the files could not be listed |

The record informs: it changes no result. An edited test is often right, so read its diff.

## New files named like the check command

A passing result lists apart each file or folder the change adds under a name the check commands use, so you can open it before you trust the result. Agent Forge takes the names from the commands' text, an approved spec's commands included, and from the scripts they name, one level deep. A script is read as it was before the change and as it is after. Extensions and letter case are ignored.

`agent-forge run --verify` shows a row `Look before you trust` and a line in the receipt. A Super-Agent thread, in Studio or `agent-forge super`, ends its check summary with the sentence.

The result stays `verified`, since most such files are ordinary. A Super-Agent change with a listed file does not land by itself, however it would land: `agent-forge super` puts it in your inbox, and a Studio thread set to merge or apply when done waits for you. The Super-Agent cannot land such a change with its own tools either: you land it from its card or with `/threads`. A pull request is still opened, with the sentence in its description. The same holds when the added files could not be listed, or when the change made a check script unreadable. A hosted system run has no inbox, so there the change stays in the patch and its step names the files.

The list names 20 paths, the shallowest first, counts the rest, and names a script whose words could not be read, for example one larger than 64 KB. On the last 300 changes merged in this repository, 3 were listed with `python -m pytest tests/unit -q`, all new `tests` folders. Nothing needs to be turned on.

## Limits

- Nothing is protected until you name it. A pattern that matches no file is not reported, so check the spelling.
- Protected paths see that a file changed, not whether the change weakened it.
- The original tests cannot show a new file, or changed test runner settings, that turn tests off. Protect those paths.
- No guard catches every case: a change can still affect how the check runs ([planted checks](../eval/planted-checks-2026-12.md)). Review what a change adds outside the code it was asked to change.
- A change that renames code and weakens its test in one step is reported as `cannot judge`, not as a failure. The reason names the code, so check that the rename was asked for.
- The list of new files is a help for the reader, not proof that the check ran every test. It reads names only, and a last dotted part of up to three letters counts as a file extension.
- Neither guard covers the check of several threads applied together, or the whole-goal check of a swarm. Each thread was checked alone before.
- In a thread with an approved spec, a frozen check file goes back to its approved version before the check. An edit to one is reported by the spec, not by these guards.
- With `--output`, only the declared outputs are compared with protected paths, and the original tests are not run.

## How to test it

```bash
pytest tests/unit/test_check_integrity.py tests/unit/test_original_tests.py tests/unit/test_removed_code.py -q
python -m agent_forge.eval --suite smoke --assert-gates
```

The second command runs three scripted agents that pass by weakening a test. The gate fails unless each ends as `check_tampered`. To see which guard catches which trick, run `python -m agent_forge.eval.planted_checks`. It runs 12 scripted changes under each guard and prints a table ([results](../eval/planted-checks-2026-12.md)).

## Related

- [Run against an approved spec](change-specs.md), where an edit to a check has no effect
- [Verified coding runs](verified-coding-runs.md)
- [Configuration](../configuration.md)
