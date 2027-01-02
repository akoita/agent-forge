# Score your own agent

**Status:** available. **For:** a Python developer who changes an agent's
instructions, tools or model and wants to know whether it got better.

Write cases in a file, run your agent on all of them, and compare two reports.

## Try the example

From a checkout with Agent Forge [installed](python-sdk.md#first-run):

```bash
agent-forge score run examples/scoring/triage.py:scripted examples/scoring/cases.yaml
```

Expected result, without a key:

```text
pass  charged-twice  $0.0000  0.3 s
pass  cannot-sign-in  $0.0000  0.0 s
pass  french-question  $0.0000  0.0 s
3 of 3 passed (100%), $0.0000, 0.3 s
```

`scripted` replays fixed answers, which tests the cases and not a model. To score
a real model, set a key and use `triage.py:triage`.

## Compare before and after a change

```bash
agent-forge score run app.py:agent cases.yaml --repeat 3 --report before.json
# change the instructions, a tool or the model, then:
agent-forge score run app.py:agent cases.yaml --repeat 3 --report after.json
agent-forge score compare before.json after.json
```

`compare` lists the cases that got better or worse, and the change in pass rate
and cost. It leaves out cases that you edited in between. Models vary, so a
difference of one try out of three can be chance.

```mermaid
flowchart LR
    Cases[cases.yaml] --> Run[score run]
    Target[Your agent or function] --> Run
    Run -->|each case| Answer[Answer]
    Answer --> Checks{Checks}
    Checks --> Report[Report: pass rate, cost, time]
    Report --> Compare[score compare]
```

## Write cases

```yaml
cases:
  - id: refund
    input: "I was charged twice. Can I get my money back?"
    checks:
      - contains: refund
      - function: is_polite
  - id: fix-total
    input: "The total is wrong when there is a discount."
    repo: ../shop
    verify_command: "make test"
```

A case needs an `id`, an `input`, and `checks` or a `verify_command`. The file can
be YAML, JSON or JSON Lines.

| Check | Passes when |
| --- | --- |
| `contains`, `not_contains` | The answer has, or does not have, the text. Upper and lower case count as the same. |
| `output` | The typed result has these values. For an object, other keys are ignored. |
| `function` | The function of that name, in the target's file, returns `True`. It gets an `Answer` with `text`, `output`, `result` and `case`. Return a text to say why it fails. |
| `command` | The command exits 0. It runs in the sandbox, in a folder with `answer.txt`, `output.json`, `change.patch` and the run's output files. |

| Option of a case | What it does |
| --- | --- |
| `repo` | A Git repository, relative to the case file. The agent works on a copy of its last commit. |
| `files` | Files for a scratch folder, instead of a repository. |
| `verify_command`, `outputs`, `protected_paths` | As in [`Agent.run`](python-sdk.md#how-to-use-it). The case fails unless the run is verified. |

## Choose what to score

The target is `path/to/app.py:name` or `package.module:name`:

| `name` is | What happens |
| --- | --- |
| An `Agent` | It runs on each case. |
| A function without arguments | It returns a new `Agent` for each case. |
| A function that takes the case | It returns an agent, a `RunResult`, or the answer itself. Use this for typed results and for programs with several agents. `case.repo_path` and `case.files` hold the case's material. |

## Use it in CI

The command exits 1 when fewer tries pass than `--min-pass-rate`, which is 1
unless you set it. `compare` exits 1 when a case got worse.

| Option | What it does |
| --- | --- |
| `--repeat N`, `--jobs N` | Tries per case, and tries at the same time. |
| `--only ID` | Run one case. Repeat it for more. |
| `--max-cost-usd` | Start no more tries once this is spent. The rest count as not passed. |

From Python, use `agent_forge.scoring`: `load_cases`, `score` and `compare`.

## When something goes wrong

| You see | Do this |
| --- | --- |
| `No API key for provider ...` on every case | Set a key, or score a [scripted model](python-sdk.md#test-your-app-without-a-key). |
| `No sandbox can run on this machine` | [Set up a sandbox](../getting-started.md#set-up-a-sandbox). |
| `not beside the target` | Define the check function in the target's file. |

## Limits

- The cost is known for runs of an `Agent` and returned `RunResult`s, not for other answers.
- No check asks a model to judge. Call one in a `function` check if you need it; its cost is not counted.

## How to test it

```bash
pytest tests/unit/test_scoring.py -v
```
