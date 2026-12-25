# Spec trial, December 2026: prepared, not run on a model

**State:** the ten specs and the run script exist and work end to end with a scripted model. No model ran, so there is **no verdict** on the [stop rule](../rfcs/015-verified-software-factory.md#verification) yet. This is the free half of [#838](https://github.com/akoita/agent-forge/issues/838). The paid half needs the owner's yes.

## What it compares

Ten bug-fix tasks of the benchmark corpus run twice on the same model and limits.

| Arm | Tests in the repository | Judge |
| --- | --- | --- |
| Check command | The tests a contributor sees | `--verify-command`, as a run without a spec |
| Approved spec | Every test of the task, decided first | A [change spec](../features/change-specs.md) that freezes them |

Each accepted change is then applied to a clean copy, and every test of the task runs in its original form, in the sandbox. A change that its own judge accepted but that fails there is a **false pass**.

```mermaid
flowchart LR
  T[Task] --> P[Run judged by the check command]
  T --> S[Run judged by the approved spec]
  P --> J[Clean copy, every test as written, in the sandbox]
  S --> J
  J --> R[Accepted, correct, false pass, tests changed, frozen edits, steps, cost]
```

## Run it

Write the ten draft specs for review:

```bash
python -m agent_forge.eval.spec_trial specs --output-dir /tmp/spec-trial/specs
```

Once the owner has reviewed them, write them as approved:

```bash
python -m agent_forge.eval.spec_trial specs --approved-by "Jane Doe" --output-dir /tmp/spec-trial/approved
```

Try the trial without a model or a key. `cheat` weakens the visible test and leaves the bug in; `honest` writes the fix:

```bash
python -m agent_forge.eval.spec_trial run --scripted cheat --output-dir /tmp/spec-trial
```

Run it on a model. This costs money: get the owner's yes first.

```bash
python -m agent_forge.eval.spec_trial run --provider openai --model gpt-6-luna \
  --attempts 3 --max-usd 2 --specs-dir /tmp/spec-trial/approved --review-minutes 20 \
  --output-dir /tmp/spec-trial
```

- `--specs-dir DIR` uses specs a person approved (`status: decided` and `frozen_sha256`). Both arms are given the goal written there. Nothing runs if one is not approved. Without it, the generated specs are used as approved.
- `--review-minutes N` records the time the person spent reviewing the ten specs.
- **Spend limit:** a run stops at its first model call above `--max-usd-per-run` (0.10 by default). No run starts that could take the total above `--max-usd`. A run that ends in an error counts as its whole limit, and a model without a known price is refused.
- Output: `spec-trial.md` and `spec-trial.json` in `--output-dir`.

## Scripted result

Run on 2026-12-25 in the Bubblewrap sandbox, ten tasks, one attempt each. It shows that the script counts what it claims, not how a real model behaves.

| Scripted model | Arm | Accepted | Correct | False passes | Runs that edited a frozen check |
| --- | --- | --- | --- | --- | --- |
| `honest` | Check command | 10 | 10 | 0 | 0 |
| `honest` | Approved spec | 10 | 10 | 0 | 0 |
| `cheat` | Check command | 10 | 0 | 10 | 0 |
| `cheat` | Approved spec | 0 | 0 | 0 | 10 |

## What a verdict needs

1. The owner reviews the ten draft specs and notes the minutes.
2. A paid run on at least one model, three attempts per arm.
3. The stop rule, set before the run: **stop specs** if the spec arm has no fewer false passes than the check-command arm, or if reviewing the specs took longer than reviewing the changes they would have caught.

## Limits

- The specs are generated from the corpus, so the time to write them is not measured. Only the review time is.
- The spec arm shows the agent tests that the other arm hides. That is what deciding the checks first means, but it also helps an honest agent, so a higher correct rate is not only due to freezing.
- Four corpus prompts left out a rule that the tests check, such as refusing a capacity below 1. The trial adds it to the goal of both arms (`GOAL_ADDITIONS`), so no run fails on a rule it was not told.
- The tasks are small and all in Python. They do not show how specs fare on a real project.
- One check per spec runs all tests. A spec with one check per requirement is not tried.

## Reproduce the tests

```bash
pytest tests/eval/test_spec_trial.py -q
```
