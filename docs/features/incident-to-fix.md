# Incident to verified fix

Turn an incident report into one change that brings a test and a fix, where the test was shown to fail before the fix (`available`, part of the opt-in, experimental Super-Agent).

## How to use it

1. Set the folder's check, for example `verify_command = "pytest -q"` under `[super_agent]`.
2. On GitHub, give the incident's issue two labels: `agent-forge` and `incident`.
3. Bring it in and run it:

```bash
agent-forge super intake --repo .
agent-forge super run --repo .
```

```text
Issue #12 (incident): 1 ticket(s), 1 admitted, 0 waiting on you.
```

The ticket is **Fix with a failing test first: ...**. Its result starts with the names of the new tests, so read those first: the same worker wrote the test and the fix.

Change the second label with `incident_label` under `[super_agent]`. Set it to `""` to take every issue as an ordinary one.

## What the change must prove

```mermaid
flowchart TD
  I[Issue with the incident label] --> T[One ticket: new test and fix]
  T --> D{Edits or deletes an existing test?}
  D -->|yes| R[Sent back]
  D -->|no| N{Adds a test file?}
  N -->|no| R
  N -->|yes| S{Adds another file among the tests?}
  S -->|yes| H
  S -->|no| P{New tests name a file the change adds?}
  P -->|yes| H[Not checked: waits for you]
  P -->|no| B{Check passes on the code as it is?}
  B -->|no| X[Fails: the check was already red]
  B -->|yes| C{Check runs and fails with only the new tests?}
  C -->|no| R
  C -->|yes| E{Check passes with the whole change?}
  E -->|no| R
  E -->|yes| V[Verified: test and fix land together]
```

| Run of the check | Must | Why |
| --- | --- | --- |
| On the code as it is | Pass | A check that is already red proves nothing. |
| On that code, with only the new test files | Run to its end and fail | A test that passes today shows nothing. A run stopped at its time limit, or one that could not start, does not count as failing. |
| On the whole change | Pass | The fix makes the new test pass. |

The change may add tests and may not edit or delete an existing one. The test and the fix land in one merge, so the target branch never holds a failing test.

The independent check enforces these rules on a clean checkout. The worker's instructions repeat them, but do not decide.

## What counts as a new test file

A file the change adds whose **name** matches a test file pattern: `test_*`, `*_test.*`, `*.test.*`, `*_spec.*`, `*.spec.*`, `*Test.*`, `*Tests.*`. A file is not a test because it sits in a `tests` folder.

Add your project's pattern with `test_paths` under `[verify]`, for example `test_paths = ["checks/check_*.py"]`. Only a pattern that ends in a file-name pattern counts here.

## When a change waits for you

The middle run adds only the new tests, on a fresh checkout of the code as it is. Two kinds of change cannot be judged that way. They are kept as **ready, not checked** and wait for your review:

- **A new test names another file the change adds.** It would fail only because that file is missing.
- **The change adds a file among the tests that is not a test by its name**, for example a shared set-up file in `tests/`.

A file is named by its path, with or without its extension, by that path written with dots, or by its bare name as a whole word.

## When it stops

| It says | What to do |
| --- | --- |
| `Issue #12 is an incident and was left alone` | Set `super_agent.verify_command`, then run the intake again. |
| `The check already fails on the code as it is` | Fix the project's check first. The incident stays in **Needs you**. |
| `This change adds no test` | The worker retries. If your tests have other names, add the pattern to `test_paths` under `[verify]`. |
| `The check still passes with them on the code as it is` | The worker retries. After its retries the ticket waits for you: the report may not be reproducible from the issue text. |
| `This change edits or deletes existing tests` | The worker retries. To accept such a fix yourself, set `allow_check_changes = true` under `[verify]` in your own `config.toml` and check again. |
| `Not checked: they name files that this change also adds` or `also adds files among the tests` | Read the diff, then merge or discard it yourself. |

## Where the code is

- The ticket and its instructions: [`incident_intake.py`](../../agent_forge/orchestration/incident_intake.py), called from the issue intake. The report reaches the worker as quoted text.
- The rules: `new_tests_fail_first`, `named_additions` and `edited_existing_tests` in [`super_agent_guards.py`](../../agent_forge/orchestration/super_agent_guards.py), applied by `verify_patch_independently`. A ticket asks for them with `metadata.check_mode = "new_tests_fail_first"`.

## How to test it

```bash
python -m pytest tests/unit/test_incident_intake.py
```

The last test runs a fixture incident end to end with real Git: a first attempt that edits an existing test is sent back, and the second lands the test and the fix in one merge.

A thread that is retried or continued from an earlier attempt's work is measured from the code that attempt began from. So a test the earlier attempt wrote still counts as new. `test_an_incident_thread_continued_from_kept_work_still_counts_its_test` shows it.

## Limits

- **Any failure of the middle run counts**, also a new test that cannot load. Read the new tests named at the start of the result.
- **The fix may not edit any existing test.** A fix that must update one needs your `allow_check_changes`.
- **One worker writes the test and the fix.** The check proves the order, not that the test describes the incident well.
- **Files that decide how the check runs are guarded only by `protected_paths`** under `[verify]`. Set it for your check's script and runner settings.
- **Incidents come from labelled GitHub issues only.** Alerts from a monitoring service are not read.
- **Not measured on real incidents yet.** The step is dropped if no incident reaches it during the dogfood month ([#860](https://github.com/akoita/agent-forge/issues/860)).
