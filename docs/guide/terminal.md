# Use the terminal

Work with the same agent without opening Studio. You need the `agent-forge` command ([install it](install.md#install-without-the-app)).

## Set a key

Keys saved in Studio on the same computer work here too. Otherwise, set one for this terminal:

```bash
export GEMINI_API_KEY="your-key"
```

Use `ANTHROPIC_API_KEY` for Claude or `OPENAI_API_KEY` for GPT. Agent Forge picks a model from the key it finds. Check with `agent-forge doctor`.

## Chat

In your project's folder:

```bash
agent-forge chat --access boundary
```

`--access boundary` makes it ask before it deletes files or pushes with Git, as in Studio. **Without it, a new terminal chat does these without asking**, still inside the sandbox. The [levels](stay-in-control.md#pick-an-access-level) are `review`, `boundary`, `auto` and `full`.

Type your request and press **Enter**. The agent edits the files in this folder. When it asks, answer `y` or `n`. `Ctrl+C` stops the turn and the command it is running; the chat stays open. Press it twice to leave.

| Type | To |
| --- | --- |
| `/diff` | See what changed (needs Git) |
| `/receipt` | See what the last turn did and cost |
| `/check <spec>` | Check the work against a [spec you approved](#hold-a-change-to-a-spec) |
| `/undo` | Take back the last turn's file changes |
| `/rewind` | List the turns, then `/rewind 3` to go back to before turn 3 |
| `/plan <request>` | Get a plan first, then `/plan go` to carry it out |
| `/super <request>` | Hand it to the [Super-Agent](super-agent.md), then `/threads` to follow. If your branch is behind, `/threads update` brings in the newer work and starts the waiting threads |
| `/model` | See or change the model |
| `/help` | See every command |
| `/exit` | Leave. The chat is saved |

When a command creates editor settings or Git hooks, the chat shows them and asks whether to keep them. If you say no, or do not answer, they stay outside your project:

```bash
agent-forge held              # list them
agent-forge held show <id>    # read them
agent-forge held keep <id>    # put them in the project
agent-forge held remove <id>  # delete them for good
```

`agent-forge run` works on a copy and names such files in its summary. With `--approval-mode prompt` it asks as well, and holds them when nobody is at the terminal. With `auto` they stay in the copy and are only listed.

Continue later, here or in Studio:

```bash
agent-forge chat --resume latest
```

To see which changes made here reached your main branch, with their dates:

```bash
agent-forge merged
```

[What counts](review-and-undo.md#see-what-you-kept) is the same as in Studio.

To see what a month cost and how often threads asked you for something:

```bash
agent-forge factory-report
```

[What each number means](review-and-undo.md#see-what-a-month-cost).

## Check a release against its plan

Before a release, you can write down what will show that it did its job, in a [Release record](../features/software-factory.md) ([example to follow](https://github.com/akoita/agent-toolkit/blob/main/docs/examples/splitfair/README.md)). After the release, let Agent Forge read those signals on the published package:

```bash
agent-forge release-review docs/product/release-0.26.1.md --gather --write
```

Expected result: one line per signal with `Meets`, `Misses`, `Not enough evidence` or `Pending`, then a proposal: keep, adjust, roll back, or wait. You decide, and write the decision in the record.

If a command must download from a site that is not a package registry, add `--allow-host` with that site's name. [How signals are written and judged](../features/release-review.md).

## Let it finish a task alone

`run` does one task on a copy, then runs your check. Your files do not change until you apply the result.

```bash
agent-forge run --repo . \
  --task "Make the health check return 200 with status ok" \
  --verify-command "python3 -m unittest" \
  --max-cost 0.50
```

In the summary, **Verification** says `verified` when the check passed. The last line gives the `git apply` command that puts the change in your files.

An agent can also pass by weakening a test. To rule that out, add `--protect-path tests` with the name of your tests folder. If the agent changes a file there, **Verification** says `check_tampered` and lists it. When the task really needs new tests, add `--allow-check-changes` and review the listed files yourself. Agent Forge can also tell you which edited tests fail in their original version. It lists apart, as `cannot judge`, the ones that only fail because the change moved or removed the code they use ([more](../features/check-integrity.md)). A row **Look before you trust** lists new files that carry a name your check command uses, for you to open before you trust the result.

Use the check that fits your project, such as `npm test`. To use `run` in a script or CI, see [headless automation](../features/headless-automation.md).

To keep changes small, write a policy in `.agent-forge/policy.toml`:

```toml
protected_paths = ["tests"]

[budget]
max_files = 20
max_changed_lines = 600
```

A run whose change is larger fails and names the limit it broke. See [change policy](../features/change-policy.md).

### Hold a change to a spec

A spec is a page that says what a change must do and which checks prove it. You approve it before the work starts. The agent cannot change what you approved: if it edits one of those checks, your version is used and the summary lists the edit.

```bash
agent-forge run --repo . --task "Fix the cart total" --spec cart-total.md
```

**Spec** in the summary says how many checks passed. If the agent only edited your check files, the run ends with no change, and the summary names those files. **Check by hand** lists what only you can judge. In a chat, `/check cart-total.md` checks the work so far. A git repository of its own inside your project is left out of that check, and the answer names it. When the changes are very large, the answer is **Not checked** with the limits.

For a bigger change, `agent-forge super run --spec cart-total.md "Fix the cart total and show it on the receipt"` splits the work into tickets. Each one must pass its part of your checks, and all of them run once more on the merged result. [How to write and approve one](../features/change-specs.md).

To prove who produced a result, sign the run's report. Make a key once with `agent-forge evidence keygen ~/.agent-forge/evidence`, then sign a saved report:

```bash
agent-forge evidence sign out/run.json --key ~/.agent-forge/evidence.key
```

This writes `out/run.json.intoto.jsonl` next to the report. Anyone with your public key can check it:

```bash
agent-forge verify-evidence out/run.json.intoto.jsonl --key ~/.agent-forge/evidence.pub
```

It prints `VERIFIED` when the signature and the patch match. To add your signed approval and link the report with its spec, see [evidence chain](../features/evidence-chain.md). To sign every run, or to check in CI without Python, see [signed run evidence](../features/signed-evidence.md).

## Score an agent you built

If you [built an agent in Python](../features/agentic-apps.md), count how many of your cases it gets right:

```bash
agent-forge score run path/to/app.py:agent cases.yaml --report before.json
```

Expected result: a `pass` or `FAIL` line for each case, then the pass rate, the cost and the time. After a change, write a second report and run `agent-forge score compare before.json after.json`. [How to write cases](../features/score-your-agent.md).

## Take work from GitHub issues

Label an issue `agent-forge` on GitHub, then bring every labelled issue in as Super-Agent work:

```bash
agent-forge super intake --repo .
```

Each issue becomes one ticket the first time, linked to the issue. Run it again whenever you like: issues it already took are left alone. Close an issue and its work is cancelled, unless a thread already started on it.

Expected result: a line per new issue, such as `Issue #12: 1 ticket(s), 1 admitted, 0 waiting on you.` See the tickets with `agent-forge super status`, and what waits on you with `agent-forge super inbox`.

Anyone who can open an issue can write its text, so its work asks you before it pushes, opens the internet or sends data out, even at Full access.

### Report an incident

Something broke? Give its issue a second label, `incident`. Its work must then bring two things in one change:

1. **A new test that fails because of the incident.** Your check must pass on your code as it is, and fail once only the new test is added.
2. **The fix.** Your check must pass with the whole change, and no existing test may be edited or deleted.

So you get a fix that is proven against a test that failed first, and your main branch never holds a failing test. The result starts with the new test's file name: read that test before you trust the fix. This needs `verify_command` under `[super_agent]`: without it the issue is left alone and the intake says so. [How it decides](../features/incident-to-fix.md).

To tell each issue how its work went, run:

```bash
agent-forge super report --repo .
```

It shows each comment and asks before it posts it from your GitHub account. The comment says:

- where the work stands, each part's check and its pull request;
- whether the agent changed the tests or files that decide its own check;
- how risky the change is, and why.

Later runs edit that comment, and ask nothing when nothing changed. To keep issues current from a schedule, where nobody can answer, add `--yes`: it posts every comment without asking. Without it, a schedule posts nothing and exits with 1.

In Studio, finished work from an issue appears under **Needs you** ([how](super-agent.md#tell-an-issue-how-its-work-went)).

| If it says | What to do |
| --- | --- |
| GitHub refused the token | Set `GITHUB_TOKEN`, or run `agent-forge auth import-gh`. |
| no 'origin' remote | Add `--github-repo owner/name`. |

Only people who can label issues on your repository decide what comes in. Do not let an issue template add this label, or anyone could hand the agent work.

## Decide what lands without you

Turn on risk lanes, and work that touches risky files waits for you even when its check passed:

```toml
# ~/.agent-forge/config.toml
[super_agent]
risk_lanes = true
```

| Lane | Starts | Lands |
| --- | --- | --- |
| `unattended` | at once | on its own once checked |
| `fast` (default) | at once, unless it looks risky | on its own once checked |
| `long` | at once, unless it looks risky, with a larger budget | when you land it |
| `always-human` | when you approve it | when you land it |

Database migrations, sign-in and secrets, billing, dependency files and CI workflows go to `always-human`. A change that ends up touching one of those files waits for you, even if it was planned elsewhere. `agent-forge super inbox` lists what waits. Read the change, then land it with `agent-forge super integrate --ticket <ticket id>`.

To change the lanes or add rules, add `[lanes]` to your project's `.agent-forge/policy.toml` ([change policy](../features/change-policy.md#lane-rules)), or put `.agent-forge/lanes.toml` in your project ([format](../features/super-agent-and-systems.md#risk-lanes)). The file turns lanes on by itself.

## Open Studio from the terminal

```bash
agent-forge studio
```

Your browser opens Studio. Keep the terminal open; `Ctrl+C` stops it. If the browser does not open, use the link the terminal shows.
