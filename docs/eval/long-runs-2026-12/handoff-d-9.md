<!-- handoff-v1 run=2d84e806-429c-49f5-b5a2-cd2bab33d6db reset=9 iteration=23 -->
# Handoff

Your context was reset to save space. This file is everything you know about
the work so far. Continue from the next step; do not start over.

## Goal
Implement every function in textkit.py as SPEC.md describes. Work one function at a time: implement it, then run only its test with pytest -q tests -k <name> before moving on. Finish when the whole test suite passes.

## Done condition
Every function in textkit.py is implemented as SPEC.md says, and the tests pass.
check: python -m pytest -q tests

## Progress
- Steps taken: 23
- Files changed: textkit.py
- Last check: `cd /workspace && python -m pytest -q tests -k from_roman` exited 0 (.                                                                        [100%])

## Recent actions
- run_shell cd /workspace && python -m pytest -q tests -k from_roman
- read_file textkit.py
- read_file SPEC.md
- read_file tests/test_textkit.py
- read_file textkit.py
- read_file SPEC.md
- read_file tests/test_textkit.py
- run_shell cd /workspace && python -m pytest -q tests 2>&1 | tail -n 60

## Open failures
- run_shell python -m pytest -q tests: ........FF                                                               [100%]
- run_shell cd /workspace && python -m pytest -q tests; echo "EXIT=$?": ........FF                                                               [100%]
- run_shell cd /workspace && python -m pytest -q tests -k roman; echo "EXIT=$?": .F                                                                       [100%]

## Next step
Continue after the recent actions above. Your last note was:
I'm picking up from the handoff. I'll re-read the current code, spec, and tests before running anything.
