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

Type your request and press **Enter**. The agent edits the files in this folder. When it asks, answer `y` or `n`.

| Type | To |
| --- | --- |
| `/diff` | See what changed (needs Git) |
| `/receipt` | See what the last turn did and cost |
| `/undo` | Take back the last turn's file changes |
| `/rewind` | List the turns, then `/rewind 3` to go back to before turn 3 |
| `/plan <request>` | Get a plan first, then `/plan go` to carry it out |
| `/super <request>` | Hand it to the [Super-Agent](super-agent.md), then `/threads` to follow |
| `/model` | See or change the model |
| `/help` | See every command |
| `/exit` | Leave. The chat is saved |

Continue later, here or in Studio:

```bash
agent-forge chat --resume latest
```

## Let it finish a task alone

`run` does one task on a copy, then runs your check. Your files do not change until you apply the result.

```bash
agent-forge run --repo . \
  --task "Make the health check return 200 with status ok" \
  --verify-command "python3 -m unittest" \
  --max-cost 0.50
```

In the summary, **Verification** says `verified` when the check passed. The last line gives the `git apply` command that puts the change in your files.

An agent can also pass by weakening a test. To rule that out, add `--protect-path tests` with the name of your tests folder. If the agent changes a file there, **Verification** says `check_tampered` and lists it. When the task really needs new tests, add `--allow-check-changes` and review the listed files yourself ([more](../features/check-integrity.md)).

Use the check that fits your project, such as `npm test`. To use `run` in a script or CI, see [headless automation](../features/headless-automation.md).

To prove who produced a result, sign the run's report. Make a key once with `agent-forge evidence keygen ~/.agent-forge/evidence`, then sign a saved report:

```bash
agent-forge evidence sign out/run.json --key ~/.agent-forge/evidence.key
```

This writes `out/run.json.intoto.jsonl` next to the report. Anyone with your public key can check it:

```bash
agent-forge verify-evidence out/run.json.intoto.jsonl --key ~/.agent-forge/evidence.pub
```

It prints `VERIFIED` when the signature and the patch match. To sign every run, or to check in CI without Python, see [signed run evidence](../features/signed-evidence.md).

## Open Studio from the terminal

```bash
agent-forge studio
```

Your browser opens Studio. Keep the terminal open; `Ctrl+C` stops it. If the browser does not open, use the link the terminal shows.
