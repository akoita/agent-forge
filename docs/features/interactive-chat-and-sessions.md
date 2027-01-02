# Interactive chat and sessions

Persistent multi-turn development sessions with a warm sandbox, live token streaming, workspace rollback, and deterministic repository memory (`available`).

## What it does

- Keeps one warm `Sandbox` container (and active PTY sessions) alive across consecutive turns until `/exit` or `--idle-timeout` expiry.
- Streams assistant deltas (`--stream/--no-stream`), handles multiline `\` and `"""..."""` input, and stores readline history (`~/.agent-forge/chat_history`).
- Provides slash commands for diff inspection (`/diff`), going back (`/undo`, `/rewind`), subagent status (`/subagents`), branch integration (`/apply`), session switching (`/resume`), and manual context compaction (`/compact`, `/context`).
- Tracks spend: each turn ends with a dim `turn $… · session $…` line, `/cost` lists the cost per turn, and `--max-cost <usd>` stops new turns once the session has spent that much. Costs are estimates from token counts and the model price table, saved with the session.
- Shows proof: `/receipt` lists what the last turn changed, ran, verified and cost, as Markdown for a pull request. `/receipt 3` shows turn 3, and `agent-forge status <run-id> --receipt` does the same for any run.
- Checks the work so far against an [approved spec](change-specs.md) with `/check <spec>`, on a clean copy of the folder.
- Runs a skill you call by name (`/<skill> <request>`), and applies the same hooks, limits and tracing settings as `run` and Studio.
- Starts with the model you last picked, here with `/model` or in Studio. `--model`, `--provider` or `--model-profile` override it for one conversation, and `--message` runs use the config's model.
- Explains a failed turn: what happened, what to do, and the original message. The conversation stays open.
- Names each session from its content, as [Studio does](studio-sessions.md#session-names), so `/sessions` and `agent-forge session list` show the task. The naming request is not counted in `--max-cost`.
- Reads the project's notes (`.agent-forge/memory.md`) at every turn. The agent suggests new ones, and only those you keep are saved ([ADR-082](../adr/082-agents-suggest-notes-the-user-keeps.md)).

## Where it runs

Local interactive terminal (`agent-forge chat`) and offline CLI management (`agent-forge session`, `agent-forge memory`), using Docker or Bubblewrap sandboxes.

## How to use it

```bash
# Start or resume an interactive session
agent-forge chat --repo . --subagents
agent-forge chat --repo . --resume latest
agent-forge chat --repo . --max-cost 0.50   # stop new turns after about $0.50

# Run one turn from a script, then continue the same session
agent-forge chat --repo . --message "Add a --dry-run flag" --output-format json
agent-forge chat --repo . --resume latest --message "Now add a test for it"

# Inspect or compact saved sessions offline
agent-forge session list --repo .          # add --all to include sessions with no turns
agent-forge session compact <session-id> --keep-recent 2

# Manage deterministic repo memory
agent-forge memory add "Run make test-unit before pushing" --category testing --repo .
agent-forge memory list --repo .

# Answer the notes an agent suggested (in the chat: /memory keep <id>)
agent-forge memory suggestions --repo .
agent-forge memory keep <id> --repo .
agent-forge memory dismiss <id> --repo .
```

### Plan first

| Command | What it does |
| --- | --- |
| `/plan <request>` | The agent reads the code and writes a plan. File edits and shell commands are refused. |
| `/plan` | Shows the steps, their checks and results, and comments the agent has not read. |
| `/plan comment 2 <text>` | Leaves a note that the agent reads before it starts step 2. |
| `/plan go` | Carries out the plan. The result shows which checks passed and any step marked done without proof. |
| `/plan clear` | Removes the plan. |

The plan is saved with the session, so Studio shows it too. See [how checks count](studio-plans.md#how-it-works).

### Hand work to the Super-Agent

The [Super-Agent](studio-super-agent.md) splits a request into threads. Each runs in its own copy of the folder while you keep chatting, and your files change only when you land one.

| Command | What it does |
| --- | --- |
| `/super <request>` | The Super-Agent takes this message, in the same conversation. |
| `/threads` | Lists the threads. A line is also printed when one finishes or needs you. |
| `/threads <id>` | Shows its result, check, files and last messages. The first characters of an id are enough. |
| `/threads <id> diff` | Shows its change. |
| `/threads <id> apply` | Puts the change in your files, not committed. `merge` merges its branch; `pr` shows what a pull request would say, then opens it if you agree. |
| `/threads <id> say <text>` | Sends a follow-up, and the thread runs again. |
| `/threads <id> unsay` | Removes messages that still wait for its current run to end. Add the text to remove only one. |
| `/threads <id> run` or `stop` | Lets a waiting thread run, or stops one and discards its work. |
| `/threads <id> check` | After a failed check, runs only the check again on the kept change. No model runs. |
| `/threads <id> earlier` | After a failed rerun, goes back to the work an earlier run finished. |
| `/threads update` | Updates your branch from its remote, and starts the threads that wait for it. |
| `/threads <id> allow` or `decline` | Answers its request to reach a host, for that run only. |

- **Landing asks:** once the Agent has taken a turn, the Super-Agent needs your yes each time it lands work, at every access level. Your own `/threads` commands do not ask again.
- **Stopping a turn:** `Ctrl+C` ends the turn and its running command, and keeps the chat open. A second `Ctrl+C` leaves the chat ([ADR-070](../adr/070-stop-ends-the-running-command.md)).
- **After a crash:** `--resume` and `/resume` list the steps that a cut-off turn had finished, and your next message continues from them ([ADR-071](../adr/071-a-killed-turn-keeps-its-finished-steps.md)).
- **Leaving:** with threads still running, `/exit` asks whether to wait or stop them. With nobody at the terminal it waits, and declines host requests.
- **Shared with Studio:** both list the same threads. While one program runs them, the other can only read them.
- **Cost:** threads have [their own token budget](studio-super-agent.md#what-it-does), outside `--max-cost`.

### Choose what runs without asking

| Command | What it does |
| --- | --- |
| `/access` | Shows the levels, the one in use, and what you always allow in this session. |
| `/access boundary` | Picks a level: `review`, `boundary`, `auto` or `full`. |
| `agent-forge chat --access auto` | Starts the chat at a level. |

They are [Studio's access levels](../configuration-recipes.md#network-modes), saved with the session, so both interfaces follow the same choice. Every level stays in the sandbox.

When the agent needs you, answer `y` or `n`. `a` always allows that kind of action in this session, and `p` allows commands like the one shown. A change in a [connected service](connections.md) asks every time. What a level allowed without asking is printed as `[allowed]`.

- **No level picked:** `--approval-mode` or the config file decides, as before.
- **`--approval-mode` given:** it wins over a level saved in the session. It cannot be combined with `--access`.
- **Nobody at the terminal:** a call that would ask is refused.

### Go back

The folder is checkpointed before each turn and after each tool call that changed files.

| Command | What it does |
| --- | --- |
| `/undo` | Takes back the files of the last turn that changed any. The conversation stays. |
| `/rewind` | Lists the turns with their numbers. |
| `/rewind 3` | Goes back to before turn 3: files and conversation. Prints the prompt so you can edit it. |
| `/rewind 3 --code` or `--conversation` | Goes back for the files only, or the conversation only. |
| `/rewind undo` | Brings back the files that the last `/undo` or `/rewind` replaced. Cut turns do not return. |

`/undo` touches only that turn's files, and stops if you changed one of them since; `/undo --force` overwrites it. `/rewind` restores every captured file, your own later edits included. Your Git branches and index are never touched.

Studio uses the same history, so a turn made in one can be taken back in the other. See [checkpoints in Studio](studio-rewind.md) for what is captured.

With `--message`, `chat` runs one turn and exits; see [Headless automation](headless-automation.md#hold-a-conversation-from-a-script).

## How to test it

```bash
pytest tests/unit/test_cli_chat_and_session.py tests/unit/test_chat_workspace_controls.py tests/unit/test_workspace_history.py tests/unit/test_chat_plan.py tests/unit/test_chat_access.py tests/unit/test_chat_super.py tests/unit/test_chat_cost.py tests/unit/test_chat_session_title.py tests/unit/test_repo_memory.py -v
```

## Surfaces

| Surface | Entry point | Purpose |
| --- | --- | --- |
| Interactive REPL | `agent-forge chat` | Multi-turn warm-sandbox coding session |
| Offline session CLI | `agent-forge session list \| show \| compact \| delete` | Inspect and prune `~/.agent-forge/sessions/` |
| Repo memory CLI | `agent-forge memory list \| add \| remove \| clear \| suggestions \| keep \| dismiss` | Manage `.agent-forge/memory.md` and the notes agents suggest |

## Limits

- `/undo` and `/rewind` need `git` on the machine, though the folder need not be a repository. Ignored files and files over 10 MB are not captured, and checkpoints last 14 days.
- `--max-cost` checks the cap before each turn and caps the turn at what is left, so one turn can end slightly over it.
- [Swarms](super-agent-swarms.md) need Studio, where you approve them. A Super-Agent turn has no checkpoint, so `/rewind` cannot go back to just before it.
- Switching repositories during `/resume` starts a new sandbox for the target repository.

## Related

- [Architecture](../architecture.md)
- [Configuration: Interactive Chat & Session Management](../configuration.md#interactive-chat--session-management-agent-forge-chat--session)
- [ADR-022: Interactive CLI Chat](../adr/022-interactive-cli-chat-and-warm-session-sandbox.md)
- [ADR-029: Deterministic Repo Memory](../adr/029-deterministic-repo-memory.md)
- [ADR-082: Agents suggest notes, and the user keeps them](../adr/082-agents-suggest-notes-the-user-keeps.md)
