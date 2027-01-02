# Release review

Compare a published release with the plan its owner froze before it, and get a proposal: keep, adjust or roll back (`available`).

## How to use it

Prerequisite: a [Release record](software-factory.md) for the release, frozen before the tag. New to them? [This example](https://github.com/akoita/agent-toolkit/blob/main/docs/examples/splitfair/README.md) takes a small product through one release that is adjusted and one that is kept.

```bash
agent-forge release-review docs/product/release-0.26.1.md \
  --gather --allow-host github.com --allow-host release-assets.githubusercontent.com --write
```

```text
Release 0.26.1 (version 0.26.1). Plan: frozen, unchanged.
  E1   Meets                command   agent-forge, version 0.26.1
  E2   Meets                command   Usage: agent-forge share [OPTIONS] ...
  E3   Meets                by hand   passed
  E4   Pending              by hand   check due 2027-01-02
Proposal: wait. No signal missed, but E4 still has no verdict.
akoita decides, in the record's Decision section.
Results written to docs/product/release-0.26.1.md.
```

| Option | What it does |
| --- | --- |
| none | Reads the record and proposes from the results already written in it. Nothing runs. |
| `--gather` | Runs each signal's command in a sandbox and judges its output. |
| `--allow-host HOST` | With `--gather`: lets the commands reach this host. Repeat it. |
| `--write` | Replaces the record's `Results` table. The frozen plan is not touched. |
| `--version X` | The released version, when the record's title does not name it. |
| `--output-format json` | The same review for a script. |

The command exits 0 for keep, 1 for adjust or roll back, and 2 when no decision is possible yet.

## Write signals a command can read

Add a `Command` column to the record's `Evidence needed` table. A row without a command, or with `By hand: who looks at what`, stays yours to fill in.

```markdown
| # | Signal | Where it comes from | Expected value or range | Command |
| --- | --- | --- | --- | --- |
| E1 | The wheel installs and names its version | The wheel of the GitHub release | `{version}` | `python3 -m venv v && v/bin/pip -q install "app=={version}" && v/bin/app --version` |
| E2 | No open crash report | Issue tracker | 0 | By hand: the owner reads the tracker |
```

- `{version}` becomes the released version, in the command and in the expected value.
- **The command must name the version.** One that does not could read any version, so its verdict is `Not enough evidence`.
- **A signal meets** when its command exits 0 and its output holds every `code span` of the expected value.
- A command cannot hold a `|`. Put a longer check in a script that the command downloads or the package ships.

## How it decides

```mermaid
flowchart TD
  P{Plan edited after freezing?} -->|yes| W[wait: no longer a test]
  P -->|no| M{A signal misses?}
  M -->|one the roll back trigger names| R[roll back]
  M -->|another one| A[adjust]
  M -->|none| O{Every signal has a verdict?}
  O -->|no| W2[wait: says which are open]
  O -->|yes| F{Plan frozen?}
  F -->|no| W3[wait: never frozen]
  F -->|yes| K[keep]
```

| Verdict | When |
| --- | --- |
| Meets | The command passed on the released version with the expected output, or you wrote it. |
| Misses | The command failed, or its output lacks the expected text. |
| Not enough evidence | The command names no version, could not run, or was stopped at its time limit. Never a pass. |
| Pending | The signal's check date has not come, or nobody has gathered it. |

A trigger names the signals it is about, such as `E1 misses`. The proposal is advice. The record's owner writes the decision.

## Where the commands run

Each command runs in a sandbox, in an empty folder, not in the checkout: a signal must come from what users install. The sandbox reaches the package registries read-only and the hosts you allow. API keys are not passed in. When no sandbox can start, every command signal is `Not enough evidence`.

## Where the code is

`agent_forge/release_review.py` reads the record, gathers and proposes. The record's format belongs to the `product-file` skill of [agent-toolkit](https://github.com/akoita/agent-toolkit); its checker accepts the extra `Command` column.

## How to test it

```bash
python -m pytest tests/unit/test_release_review.py
```

## Limits

- **It reads what a command can read.** Usage numbers, user reports and anything that needs a signed-in account stay by hand.
- **Check dates must be written as `YYYY-MM-DD`** to hold a signal back. Any other text counts as due.
- **It does not roll anything back.** It proposes, and the owner acts.
