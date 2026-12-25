# Incident to verified fix

Turn an incident report into a test that fails because of it, then a fix that is checked against that test (`available`, part of the opt-in, experimental Super-Agent).

## How to use it

1. Set the folder's check, for example `verify_command = "pytest -q"` under `[super_agent]`.
2. On GitHub, give the incident's issue two labels: `agent-forge` and `incident`.
3. Bring it in and run it:

```bash
agent-forge super intake --repo .
agent-forge super run --repo .
```

```text
Issue #12 (incident): 2 ticket(s), 2 admitted, 0 waiting on you.
```

The two tickets are **Failing test: ...** and **Fix: ...**. The fix starts when the test has landed. `agent-forge super report` shows both on the issue.

Change the second label with `incident_label` under `[super_agent]`. Set it to `""` to take every issue as an ordinary one.

## What each step must prove

```mermaid
flowchart TD
  I[Issue with the incident label] --> T[Ticket 1: add a test]
  T --> A{Only new test files?}
  A -->|no| R1[Sent back]
  A -->|yes| B{Check passes without them?}
  B -->|no| R2[Fails: the check was already red]
  B -->|yes| C{Check fails with them?}
  C -->|no| R1
  C -->|yes| L[Test lands]
  L --> F[Ticket 2: fix the code]
  F --> D{Edits or deletes an existing test?}
  D -->|yes| R3[Sent back]
  D -->|no| E{Check passes?}
  E -->|no| R3
  E -->|yes| V[Verified fix]
```

| Step | Passes when | Why |
| --- | --- | --- |
| Failing test | The change only adds test files, the check passes without them, and it fails with them. | A test that passes today shows nothing. A red check before the test proves nothing either. |
| Fix | The check passes, and the change edits or deletes no existing test. It may add tests. | The fix cannot pass by loosening the test that shows the incident. |
| Both merged | The folder's check runs once more on the main branch. | The two steps were checked apart. |

The independent check enforces these rules on a clean checkout. The worker's instructions repeat them, but do not decide.

## What counts as a test file

Paths named like tests: `test`, `tests`, `__tests__`, `test_*`, `*_test.*`, `*.test.*`, `*_spec.*` and similar. Add your own with `test_paths` under `[verify]`.

## When it stops

| It says | What to do |
| --- | --- |
| `Issue #12 is an incident and was left alone` | Set `super_agent.verify_command`, then run the intake again. |
| `The check already fails without the new test` | Fix the project's check first. The incident stays in **Needs you**. |
| `The check still passes with the new test` | The worker retries. After its retries, the ticket waits for you: the report may not be reproducible from the issue text. |
| `This fix changes existing tests` | The worker retries. To accept such a fix yourself, set `allow_check_changes = true` under `[verify]` in your own `config.toml` and check again. |

## Where the code is

- Tickets and their instructions: [`incident_intake.py`](../../agent_forge/orchestration/incident_intake.py), called from the issue intake.
- The two check rules: `must_fail_first` and `edited_existing_tests` in [`super_agent_guards.py`](../../agent_forge/orchestration/super_agent_guards.py), applied by `verify_patch_independently`. A ticket asks for one with `metadata.check_mode`.

## How to test it

```bash
python -m pytest tests/unit/test_incident_intake.py
```

The last test runs a fixture incident end to end with real Git: a failing test lands, a first fix that loosens the test is sent back, and the second fix is verified.

## Limits

- **A test that cannot load also fails first.** A typo in the new test passes step one. Step two then cannot pass, and the ticket comes to you.
- **The fix may not edit any existing test**, not only the new one. A fix that must update another test needs your `allow_check_changes`.
- **Incidents come from labelled GitHub issues only.** Alerts from a monitoring service are not read.
- **Not measured on real incidents yet.** The step is dropped if no incident reaches it during the dogfood month ([#860](https://github.com/akoita/agent-forge/issues/860)).
