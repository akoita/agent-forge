# Build an agentic app

**Status:** available. **For:** a Python developer who wants an agent inside
their own program, from install to a tested app.

An agentic app is your program plus an `Agent` that calls your functions, returns
typed results, streams progress, or keeps a conversation. Every example below
runs without an API key (`--scripted`) and runs in CI on each pull request.

## Start in five minutes

```bash
git clone https://github.com/akoita/agent-forge && cd agent-forge
pip install -e .
export ANTHROPIC_API_KEY=...                              # any supported provider works
python examples/apps/extract_invoice.py --provider anthropic --model claude-haiku-5-5
```

Expected output: a validated `Invoice` object with its number, total and
currency. Without a key, add `--scripted` to see the same flow with a scripted
model.

If the run fails with a missing key, set the key for the provider you named, or
pick a provider with `--provider` (see [Configuration](../configuration.md)).

## Pick an example

| Example | What it shows | SDK feature |
| --- | --- | --- |
| [`function_tools.py`](../../examples/apps/function_tools.py) | A support agent that reads orders and asks you before a refund | `Agent(tools=[...])`, `on_approval` |
| [`approve_later.py`](../../examples/apps/approve_later.py) | A refund that waits for an answer from another program | `wait_for_approval`, `Agent.resume()` |
| [`extract_invoice.py`](../../examples/apps/extract_invoice.py) | A document turned into a Pydantic model | `output_type=`, `files=`, no repository |
| [`stream_console.py`](../../examples/apps/stream_console.py) | A live console view of a verified bug fix | `Agent.stream` |
| [`chat_session.py`](../../examples/apps/chat_session.py) | A conversation whose turns share one folder | `Agent.session()` |
| [`web_endpoint.py`](../../examples/apps/web_endpoint.py) | A JSON endpoint and a server-sent event stream | `output_type`, `Agent.stream`, FastAPI |
| [`agent_team.py`](../../examples/apps/agent_team.py) | A lead agent that calls a bug fixer and a policy checker | `Agent.as_tool` |
| [`report-writer.yaml`](../../examples/systems/report-writer.yaml) | Two agents (analyst, writer) run as a system | `agent-forge system run --live` |

Each Python example takes `--scripted`, `--provider` and `--model`.
`web_endpoint.py` needs `pip install -e ".[service]"`.

## How an app fits together

```mermaid
flowchart LR
    App[Your program] -->|task, files, output_type| Agent
    Agent -->|model calls| Model[(Model provider)]
    Agent -->|commands, file edits| Sandbox[Sandbox or scratch folder]
    Agent -->|function calls| Tools[Your functions]
    Tools -->|side effect?| Approval{on_approval}
    Agent -->|events| Stream[Agent.stream]
    Agent -->|RunResult .output .verified| App
```

- **Your functions** run in your process; read-only ones need no approval.
- **Commands** run in the sandbox, never on your host.
- **Typed results** come back in `result.output`, validated.

## Write your own

```python
from pydantic import BaseModel
from agent_forge import Agent, function_tool

class Answer(BaseModel):
    city: str
    population: int

@function_tool(read_only=True)
def lookup(city: str) -> dict:
    """Look up a city's population.

    Args:
        city: City name.
    """
    return {"city": city, "population": 2_100_000}

agent = Agent(provider="anthropic", model="claude-haiku-5-5", tools=[lookup])
result = agent.run_sync("How many people live in Paris?", output_type=Answer)
print(result.output)
```

Details: [SDK building blocks](sdk-building-blocks.md) (tools, typed results,
runs without a repository) and [Streaming and sessions](sdk-streaming-and-sessions.md).

## Test it without a key

Swap the model for a `ScriptedModel` and run the app in your test suite. The
script lists the steps the model would take; the agent, tools and checks run for
real.

```python
from agent_forge.testing import FolderSandbox, ScriptedModel, call, reply

model = ScriptedModel([
    call("lookup", city="Paris"),
    call("submit_result", city="Paris", population=2_100_000),
    reply("done"),
])
agent = Agent(provider_factory=model.factory, sandbox_factory=FolderSandbox.factory, tools=[lookup])
assert agent.run_sync("...", output_type=Answer).output.population == 2_100_000
```

[`tests/unit/test_examples.py`](../../tests/unit/test_examples.py) runs every
example this way in CI. To measure answers on a real model, [score your agent](score-your-agent.md).

## Go multi-agent

To let one agent call others, pass `other.as_tool(...)` in its `tools`:
[Make several agents work together](agent-teams.md).

You can also describe agents in a `system.yaml` and run them on your machine.
Systems live in the optional `agent-forge-cloud` package:

```bash
pip install -e packages/agent-forge-cloud
agent-forge system init my-system.yaml --template pipeline --provider anthropic --model claude-haiku-5-5
agent-forge system run my-system.yaml --goal "..." --repo . --live --apply
```

Each agent's work is checked by its verify command before the next one starts.
See [Systems](../system-spec.md#live-runs-on-your-machine).

## Ship it

- **Logs:** an app shows only Agent Forge's warnings and errors, and your own
  logging setup is left alone. Set `AGENT_FORGE_LOGGING_LEVEL=INFO` for step
  logs and the run summary, or set the level of the `agent_forge` logger.
- **Same behavior on every machine:** an `Agent` also loads the skills in your
  home folder (such as `~/.claude/skills`) and your plugins. To turn them off:

```python
from agent_forge.config import load_config

config = load_config()
config.skills.user = False
config.plugins.enabled = False
agent = Agent(config=config, provider="anthropic", model="claude-haiku-5-5")
```

## Live results

Six examples ran on Claude Haiku 5.5 on 2026-12-11 for under $0.01: [App examples evaluation](../eval/app-examples-2026-12.md).

## Limits

- Function tools run in your process with your permissions. Keep side effects
  behind `on_approval`, or let them [wait for an answer](waiting-approvals.md).
- `Agent.stream` and sessions are Python-only; the hosted service has its own
  [HTTP stream](hosted-service.md).
- Systems are experimental; see the [status page](../status.md).
