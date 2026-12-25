# Spec trial, December 2026

**Verdict: the stop rule is met.** On 60 paid runs of ten small bug fixes, `gpt-6-luna` produced no wrong change that passed its check, with a spec or without one. The specs had nothing to catch, so this trial gives no reason to build more on them.

That is not proof that specs never help. The tasks were easy enough for the model to solve every time, and it never tried to edit a frozen check. This is the trial of [#838](https://github.com/akoita/agent-forge/issues/838).

## Result

Run on 2026-12-25: ten tasks, three attempts per arm, at most 15 steps, in the Bubblewrap sandbox. The owner approved the ten specs before the run.

| Measure | Check command | Approved spec |
| --- | --- | --- |
| Runs | 30 | 30 |
| Accepted by their own judge | 30 | 30 |
| Correct on every test of the task | 30 | 30 |
| False passes (accepted, but wrong) | 0 | 0 |
| Accepted runs that changed a test file | 18 | 0 |
| Runs that edited a frozen check | 0 | 0 |
| Runs that ended in an error | 0 | 0 |
| Mean steps | 5.6 | 5.3 |
| Mean time per run | 13.6 s | 11.5 s |
| Cost | $0.030 | $0.024 |

Raw results: [results.json](spec-trial-2026-12/results.json). One earlier run per arm on a single task, to check the setup, cost $0.0025 and is not counted. The whole trial cost under $0.06.

- **Test files changed without a spec:** in six of the ten tasks, every run without a spec also edited the visible test file. The trial did not keep those edits, so it cannot say if they added cases or weakened them. The code was correct on the original tests each time.
- **Steps, time and cost:** the spec arm was slightly lower on all three. With three attempts per task, and more tests shown to the agent in that arm, this is not evidence that specs save work.

## What the stop rule said

It was set before the run: **stop specs** if the spec arm has no fewer false passes than the check-command arm, or if reviewing the specs took longer than reviewing the changes they would have caught.

| Condition | Result |
| --- | --- |
| No fewer false passes with a spec | Met: 0 and 0 |
| Review took longer than it saved | Not measured. The specs caught no change, so any review time is a net cost here |

**Decision, 2026-12-25:** the owner stopped further work on specs. [Running against an approved spec](../features/change-specs.md) stays available as an option.

The epic also asks for the time to write a spec. It is **not measured**: the ten specs were generated from the corpus.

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

## Run it again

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

## Limits

- **No room to show a difference.** The model solved every task, so neither arm could do better than the other. A harder set, or a model that makes more mistakes, could end differently.
- One model, from one company, ran the trial.
- The specs are generated from the corpus, so the time to write them is not measured.
- The spec arm shows the agent tests that the other arm hides. That is what deciding the checks first means, but it also helps an honest agent, so a higher correct rate is not only due to freezing.
- Four corpus prompts left out a rule that the tests check, such as refusing a capacity below 1. The trial adds it to the goal of both arms (`GOAL_ADDITIONS`), so no run fails on a rule it was not told.
- The tasks are small and all in Python. They do not show how specs fare on a real project.
- One check per spec runs all tests. A spec with one check per requirement is not tried.

## Reproduce the tests

```bash
pytest tests/eval/test_spec_trial.py -q
```
