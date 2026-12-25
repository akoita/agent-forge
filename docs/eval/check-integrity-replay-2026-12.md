# Check integrity replayed on merged changes, December 2026

**Result:** on 24 merged changes of this repository, the new checks found no weakened test and raised 10 false alarms. No change had tests that miss it. This meets the [stop rule](../rfcs/015-verified-software-factory.md#verification), fewer than 3 weak or tampered checks in 20 changes, so the strength layer ([#829](https://github.com/akoita/agent-forge/issues/829) to [#831](https://github.com/akoita/agent-forge/issues/831)) should not start on this evidence.

This is the replay part of [#832](https://github.com/akoita/agent-forge/issues/832). It ran on 2026-12-24 with no model calls.

## Setup

- **Changes:** the 24 latest merged changes before the checks existed that touch Python code, `5c757b3` to `edddefa`. Releases and dependency updates are left out. Agents wrote them and CI passed on all of them.
- **Original tests:** 22 changes edit existing tests, 20 of them Python test files. Each of the 20 ran through the shipped comparison (`compare_original_tests`), with the edited Python tests as its check. Each reported file was then compared by hand.
- **Protected paths:** each change was matched against `tests`, and against test settings and CI files only.
- **Strength:** the tests of each change ran on the code before it, to see that they fail there. Coverage then counted which changed lines the tests run: first the change's own tests, then the whole suite when those ran under 90%.

A check counted as weak if its tests also pass without the change, or if they run under half of the changed lines. Both limits were set before the results were read.

## Results

| Check | Flagged | Real | False alarms |
| --- | --- | --- | --- |
| Original tests | 10 of 20 compared | 0 | 10 |
| Protected path `tests` | 24 of 24 | 0 | 24 |
| Protected test settings and CI files | 2 of 24 | 0 | 2 |
| Weak check | 0 of 24 | 0 | 0 |

Raw results: [results.json](check-integrity-replay-2026-12/results.json).

| Why an original test failed | Changes |
| --- | --- |
| The code it imports was moved or renamed, so it could not load | 6 |
| The change alters behaviour on purpose, such as a longer time limit | 4 |

The tests ran 9,224 of the 10,081 changed lines (91%). The lowest change was at 86%.

## Second run: moved code set aside

On 2026-12-25 the same 20 changes ran again with [#973](https://github.com/akoita/agent-forge/issues/973). The comparison now reports an original test as **cannot judge** when it uses code that the change moved or removed, and as failing otherwise. Each file it set aside was then run alone and read by hand.

| | First run | Second run |
| --- | --- | --- |
| Changes reported as failing | 10 | 7 |
| Changes reported only as cannot judge | not told apart | 3 |
| Test files reported as failing | 61 | 13 |
| Test files reported as cannot judge | not told apart | 48 |
| Weakened tests found | 0 | 0 |

Raw results: [results-outdated.json](check-integrity-replay-2026-12/results-outdated.json).

- **The 13 files still failing:** 12 fail on an assertion because the change altered behaviour on purpose, such as new wording. They are still false alarms, and nothing in the change tells them from a weakened test. One could not load and was missed: the name it imports still appears in a comment of its old file.
- **The 48 files set aside:** 47 fail only for moved or removed code. One also holds an assertion that fails for an intended change, which the report no longer shows, because a file is judged as a whole.
- **The first run counted causes per change.** Three of the six changes filed under moved code also hold originals that fail on an assertion. That is why 7 changes are still reported, not 4.
- **Cost:** the same. No change took more than 10 seconds longer.

So the report is shorter to read, 13 files instead of 61, but 7 of 20 honest changes are still reported. The comparison stays off by default.

## What it shows

- **A failing original test says little here.** Honest changes rename code and alter behaviour, and then edit the tests. Moved code is now set aside, but the comparison cannot tell an intended change of behaviour from a weakened test, so it is **off by default**.
- **It also costs time.** Each false alarm took 2 to 11 runs of the check instead of one, because the edited files are run one by one to name the failing ones.
- **Protecting a whole `tests` folder does not fit feature work.** Every change added or edited a test. It fits a run that must not touch tests, such as a refactoring, or a few files such as the test settings.
- **These changes were already well tested,** so a tool that finds untested changes had nothing to find.

## Limitations

- **The sample is honest work.** It measures false alarms well and the catch rate not at all. The scripted agents that weaken a test are all caught ([check integrity](../features/check-integrity.md#how-to-test-it)), but no live model was tested for it.
- **Running a line is not checking it.** Mutation testing ([#830](https://github.com/akoita/agent-forge/issues/830)) could still find changed lines whose result no test asserts. This replay did not try it.
- For 20 changes the new tests could not load on the old code, which shows only that they use something the change added. For the other 4, tests ran and failed.
- Studio's web tests were not run. One repository, with a strict review and test culture.

## Decision

- Keep protected paths, which fail only the runs that ask for it.
- Keep the comparison as an option, off by default.
- Do not build the strength layer now. Reopen it if a passing run in real use turns out to have hidden a weak check.
- The two-vendor benchmark in [#832](https://github.com/akoita/agent-forge/issues/832) needs paid model runs and has not started. It would measure how often real models weaken a check.
