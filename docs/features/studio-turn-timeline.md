# Following the agent's turn

How the Studio agent panel shows each step of a turn, streams a command's output while it runs, and asks for approvals inline (`available`).

## What it does

- Folds the tool steps between two agent messages into one line, such as **Read 4 files, ran 2 commands, edited app.py +12 −3**.
- Shows each step by what it did: the command it ran, the file it read or edited, the pattern it searched.
- Streams a running command's output into its card, then shows its exit code and run time.
- Asks for approval inline, says which policy rule asked, and answers by keyboard.
- Keeps long turns cheap to scroll: off-screen rows skip layout and paint.

## Where it runs

Agent Forge Studio (`agent-forge studio`) with the Docker or bwrap sandbox backend. Any ACP client receives the live output; see [ACP IDE interop and Studio](acp-and-studio.md).

## How to use it

Click a folded line to see its steps.

| Step | Card heading | Opened card shows |
| --- | --- | --- |
| Command (`run_shell`) | **Ran** `command`, with run time and a non-zero exit code | The terminal output. It streams in while the command runs. |
| Edit | **Edited** path **+added −removed** | A diff with two lines of context and its hunk count; **Review Diff** opens the diff editor |
| Read, search, list, fetch | **Read** path, **Searched** `pattern`, **Listed** folder, **Fetched** URL | The tool's output |
| Any other tool | The tool name | Its raw JSON input and output |

- The run the agent is working on stays open. It folds when the agent writes its next message.
- A command card opens by itself while it runs and shows the elapsed time. A failed step stays open, and the folded line counts failures.
- A reasoning note is one dim line. Click it for the full text.
- A single step between messages shows as a plain card.

```mermaid
sequenceDiagram
    participant Sandbox
    participant Loop as Agent loop
    participant Bridge as ACP bridge
    participant Studio
    Loop->>Bridge: tool.called
    Bridge->>Studio: tool_call (in_progress)
    Sandbox-->>Loop: output chunk (every 100 ms)
    Loop->>Bridge: tool.output
    Bridge->>Studio: tool_call_update, _meta.agentForge.outputDelta
    Loop->>Bridge: tool.completed
    Bridge->>Studio: tool_call_update (completed, full output, exit code, duration)
```

Live output stops after 64,000 characters per command. The finished card shows the result the model read, which `run_shell` caps at 50 KB.

### Answering an approval

With `--approval-mode prompt`, a gated step (for example `rm`, `git reset --hard`, a patch that deletes files, or `git push`) stops the turn. The request appears at the end of the timeline and takes focus. It shows the command or file operations, the reason, and the rule the approval gate matched, such as `run_shell command matches /\brm\s+/`. A counter shows how many requests wait.

| Key | Answer |
| --- | --- |
| `Y` or `Enter` | Allow once |
| `A` | Always allow this category for the conversation |
| `P` | Allow commands like this: edit the suggested glob (`rm -f build/a.o` suggests `rm -f *`), then `Enter` |
| `N` or `Esc` | Reject |

- A command pattern approves later commands of this conversation that match it, and is kept when you reopen the conversation.
- A pattern never approves a command with `;`, `&`, `|`, a backtick, `$(`, a redirect or a newline. Those always ask.
- Other ACP clients get the same rule in `_meta.agentForge.policy` of `session/request_permission`, and answer a pattern with `optionId: "allow_pattern"` plus `_meta.agentForge.pattern`.

## How to test it

```bash
pytest tests/unit/test_live_tool_output.py tests/unit/test_acp_conformance.py tests/unit/test_acp_inline_approvals.py -v
pytest tests/integration/test_tools_integration.py -k Streaming -v   # needs Docker
(cd apps/studio && npx vitest run src/__tests__/TurnTimeline.test.tsx src/__tests__/ApprovalDialog.test.tsx)
```

The ACP test holds a command open until Studio has received its first line, so it fails if output only arrives at the end.

## Limits

- Only `run_shell` streams its output. Commands started with `shell_start` show theirs in the **Processes** tray; see [Working with the agent in Studio](studio-agent-workflow.md#seeing-and-stopping-what-the-agent-left-running).
- The run journal (`stream.jsonl`) does not store live output. A reloaded conversation shows each command's final output.

## Related

- [Working with the agent in Studio](studio-agent-workflow.md)
- [ACP IDE interop and Studio](acp-and-studio.md)
- [Studio README](../../apps/studio/README.md)
