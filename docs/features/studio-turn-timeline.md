# Following the agent's turn

How the Studio agent panel shows each step of a turn, and streams a command's output while it runs (`available`).

## What it does

- Folds the tool steps between two agent messages into one line, such as **Read 4 files, ran 2 commands, edited app.py +12 −3**.
- Shows each step by what it did: the command it ran, the file it read or edited, the pattern it searched.
- Streams a running command's output into its card, then shows its exit code and run time.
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

## How to test it

```bash
pytest tests/unit/test_live_tool_output.py tests/unit/test_acp_conformance.py -v
pytest tests/integration/test_tools_integration.py -k Streaming -v   # needs Docker
(cd apps/studio && npx vitest run src/__tests__/TurnTimeline.test.tsx)
```

The ACP test holds a command open until Studio has received its first line, so it fails if output only arrives at the end.

## Limits

- Only `run_shell` streams its output. Commands started with `shell_start` show theirs in the **Processes** tray; see [Working with the agent in Studio](studio-agent-workflow.md#seeing-and-stopping-what-the-agent-left-running).
- The run journal (`stream.jsonl`) does not store live output. A reloaded conversation shows each command's final output.

## Related

- [Working with the agent in Studio](studio-agent-workflow.md)
- [ACP IDE interop and Studio](acp-and-studio.md)
- [Studio README](../../apps/studio/README.md)
