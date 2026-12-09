# Agent Skills live check, December 2026

**Result:** an unmodified skill from [`akoita/agent-toolkit`](https://github.com/akoita/agent-toolkit) (`document-software`, commit `10e2c65`) was discovered, loaded and used by a live run on Claude Haiku 5.5. The run cost $0.008. This is the evidence for issue [#285](https://github.com/akoita/agent-forge/issues/285).

## Setup

- Repository: a two-function Python package with no README.
- Task: "Write the documentation this repository needs for a first-time user: a README with what it is, how to install it and how to use it." The task does not name a skill.
- Config: `[skills] user = false`, `extra_dirs = ["<agent-toolkit>/skills"]`, so the catalog held the toolkit's ten skills.
- Command: `agent-forge run --provider anthropic --model claude-haiku-5-5 --max-iterations 15 --max-cost 0.15 --sandbox-backend docker`.

## What the run did

| Step | Tool call | Effect |
| --- | --- | --- |
| 1 | `activate_skill(name="document-software")` | Loaded the skill body. Its `scripts/` folder was copied to `/tmp/agent-forge-skills/document-software` in the sandbox. |
| 2 | `run_shell` | Read the repository. |
| 3–4 | `run_shell python3 /tmp/agent-forge-skills/document-software/scripts/install_policy.py` | Ran the skill's own script inside the sandbox. |
| 5 | `write_file README.md` | Wrote the README. |
| 6 | `run_shell` | Checked the README's commands and ran the skill's `docs_check` script: 0 errors. |

The run completed in 7 steps with 121,749 tokens, estimated at $0.0078.

## First attempt

The first run had the same catalog in the `activate_skill` description but no prompt rule pointing at it. Haiku did not load the skill and wrote the README unaided. The prompt now adds one rule, only when skills exist: check the listed skills and load a matching one first. The second run loaded the skill at step 1.

## Limits

One task, one model, one run each. This shows the loader works end to end; it does not measure whether skills improve results.
