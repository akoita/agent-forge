# Streaming and sessions

Show a run's progress as it happens, and hold a conversation over several turns, from your own Python app. Start with the [Python SDK](python-sdk.md) page for `Agent` and `RunResult`; decisions are in [ADR-050](../adr/050-sdk-for-agentic-apps.md).

```mermaid
sequenceDiagram
    participant App
    participant Agent
    participant Bus as Run event bus
    App->>Agent: stream(task, ...)
    Agent->>Bus: run publishes events
    Bus-->>App: RunStarted, TextDelta, ToolStarted, ToolFinished, Usage...
    Agent-->>App: RunFinished(result)
```

## Show progress while it works

`Agent.stream` takes the same arguments as `run` and yields events as the run works. The last event is `RunFinished`, which carries the `RunResult`.

```python
import asyncio
from agent_forge import Agent
from agent_forge.stream import RunFinished, TextDelta, ToolFinished, ToolStarted

async def main() -> None:
    async for event in Agent().stream("Make the failing test pass", repo=".", verify_command="pytest -q"):
        match event:
            case TextDelta(text=text):
                print(text, end="", flush=True)
            case ToolStarted(tool=tool):
                print(f"\n> {tool}")
            case ToolFinished(ok=False, error=error):
                print(f"  failed: {error}")
            case RunFinished(result=result):
                print(f"\n{result.state}, verified={result.verified}")

asyncio.run(main())
```

| Event | When | Fields |
| --- | --- | --- |
| `RunStarted` | First | `task`, `model` |
| `TextDelta` | The model writes its reply | `text` |
| `Progress` | A short note between tool calls (Claude Sonnet and Opus 5.5 and later, Fable) | `text` |
| `ToolStarted`, `ToolFinished` | Around each tool call | `tool`, `call_id`, `arguments`; `output`, `error`, `exit_code`, `ok`, `duration_ms` |
| `Usage` | After each model call | `total_tokens`, `cost_usd` (run totals) |
| `RunFinished` | Last, always | `result` |

Every event has `run_id`, `kind` and `to_dict()`, for sending as JSON (for example, server-sent events). Leaving the loop early cancels the run. To receive every internal event instead, pass your own `EventBus` to `run(event_bus=...)`.

## Hold a conversation

`Agent.session()` returns a `Session`. Each `send` is one turn that sees the earlier ones, using the same session state as `agent-forge chat` and Studio.

```python
from agent_forge import Agent

agent = Agent(instructions="You maintain this project's changelog.")
with agent.session(repo=".") as chat:
    chat.send_sync("What changed since the last release?")
    reply = chat.send_sync("Write that as a CHANGELOG entry.")
    print(reply.message, chat.total_cost_usd)
    saved = chat.id

later = agent.session(resume=saved)          # continues the same conversation
```

| Rule | Behavior |
| --- | --- |
| The folder | The agent edits `repo` in place; turns have no verify step. Without `repo`, a scratch folder seeded with `files` is used and `close()` removes it. |
| Each turn | `send(prompt, output_type=None)` (or `send_sync`) returns a `RunResult`; `output_type` works as in `run`. Turns run one at a time. |
| History | `turns` lists each `Turn` (`prompt`, `reply`, `state`, `run_id`, `total_tokens`, `cost_usd`). |
| Saving | After every turn under `~/.agent-forge/sessions/<id>` (`sessions_dir=` to change, `persist=False` to skip). `resume=<id>` continues in the saved folder. |
| A killed program | A saved session names each turn's run before it starts. If your program is killed during a turn, `resume=<id>` records that turn as `interrupted` with the steps that had finished, and the next `send` continues from them. Files it changed stay changed. Steps are read from `~/.agent-forge/runs`, so a custom `session_store` keeps the turn without its steps. |
| Limits | The per-step usage line is left out, as in chat; the run limits still apply to each turn. |

## How to test it

```bash
pytest tests/unit/test_sdk_stream.py tests/unit/test_sdk_sessions.py \
  tests/unit/test_cut_turn.py -v
```

## Related

- [SDK building blocks for apps](sdk-building-blocks.md)
- [Python SDK](python-sdk.md)
