# SDK building blocks for apps

Build an app on `agent_forge.Agent`: give the agent your own functions, decide what it may do, get typed results and run tasks that need no repository. Start with the [Python SDK](python-sdk.md) page for `Agent`, `RunResult` and the seams; design decisions are in [ADR-050](../adr/050-sdk-for-agentic-apps.md).

```mermaid
flowchart LR
    App["Your app"] --> Agent["Agent(tools=..., on_approval=...)"]
    Agent --> Loop["Agent loop"]
    Loop -->|"model-written commands"| Sandbox["Sandbox"]
    Loop -->|"function tool call"| Gate{"Approval gate"}
    Gate -->|allowed| Fn["Your function\n(host process)"]
    Gate -->|denied| Loop
```

## Give the agent your own functions

Pass typed functions as `tools=`. Each one becomes a tool whose schema comes from its type hints and whose descriptions come from its Google-style docstring.

```python
from typing import Literal
from agent_forge import Agent, ApprovalRequest, function_tool

@function_tool(read_only=True)
def lookup_price(sku: str, currency: Literal["usd", "eur"] = "usd") -> dict:
    """Look up a product's current price.

    Args:
        sku: The product's stock-keeping unit.
        currency: Currency of the returned price.
    """
    return {"sku": sku, "price": 12.5, "currency": currency}

def refund(order_id: str, amount: float) -> str:
    """Refund part of an order."""
    return billing.refund(order_id, amount)

async def ask_me(request: ApprovalRequest) -> bool:
    return input(f"{request.reason} Allow? [y/N] ") == "y"

agent = Agent(tools=[lookup_price, refund], on_approval=ask_me)
```

| Rule | Behavior |
| --- | --- |
| Where it runs | In your process, beside the agent, not in the sandbox. Model-written commands still run only in the sandbox. |
| Arguments | Validated against the hints before the call (`str`, numbers, `Literal`, lists, Pydantic models, defaults). Invalid ones go back to the model as a tool error. |
| Result | A `str` is passed as is; anything else is sent as JSON. An exception or a timeout (`timeout_seconds`, 60 by default) becomes a tool error. |
| Approval | A tool that is not `read_only=True` is side-effecting and goes through the approval gate. With `on_approval`, `approval_mode` defaults to `prompt` and your callback decides; under `auto` it is allowed, under `deny` refused. When nobody can answer right away, [let the run wait](waiting-approvals.md). |
| Names | A tool may not reuse a built-in tool's name, such as `read_file`. |

Use `FunctionTool(fn, name=..., description=...)` for a function you cannot decorate, and `tool.fn(...)` to call the original. A sync function runs in a worker thread; after a timeout the thread is not killed, so keep blocking work bounded.

## Get a typed result

Pass `output_type` to get a validated object back instead of only text or a patch.

```python
from typing import Literal
from pydantic import BaseModel
from agent_forge import Agent

class Ticket(BaseModel):
    title: str
    priority: Literal["low", "high"]
    labels: list[str] = []

result = Agent().run_sync("Triage the email in inbox/42.txt", repo="support/", output_type=Ticket)
ticket = result.output   # a Ticket, or None if the run failed
```

| Rule | Behavior |
| --- | --- |
| Types | Anything Pydantic validates: a `BaseModel`, a dataclass, a `TypedDict`, `list[str]`. A type whose schema is not an object is sent as `{"result": ...}`. |
| How the agent answers | A `submit_result` tool whose parameters are the type's JSON Schema. It works the same on every provider. |
| Invalid result | Returned to the model with the reasons, so it can fix it and call again. |
| No result | The model is reminded up to twice; then the run ends `verification_failed` and `output` is `None`. |
| With `verify_command` | Both must hold: the check passes on a clean checkout and a valid result is submitted. |

## Run without a repository

Not every task is about a codebase. Leave out `repo` and the run gets a fresh scratch folder, seeded with `files` and removed afterwards.

```python
from agent_forge import Agent

agent = Agent(instructions="Write for a non-technical reader. Keep it under 200 words.")
result = agent.run_sync(
    "Summarize the sales figures in sales.csv into summary.md",
    files={"sales.csv": open("sales.csv").read()},
    outputs=["summary.md"],
    verify_command="test -s summary.md",
)
print(result.artifacts["summary.md"].decode())
```

| Option | What it does |
| --- | --- |
| `files={"path": str or bytes}` | Written into the scratch folder before the run. Paths must stay inside it. Only without `repo`. |
| `keep_workspace=True` | Keep the scratch folder; `result.workspace` is its path. Otherwise get results through `outputs` or `output_type`. |
| `Agent(instructions=...)` | Your app's instructions, added to the system prompt after the built-in rules, which they do not replace. |
| `Agent(profile="name", profiles_dir=...)` | An [agent profile](../extending.md#creating-agent-profiles): its task guidance, scope and hooks, and defaults for provider, model, steps and effort. Explicit arguments win. |

A scratch run without a profile uses the built-in `general` task guidance instead of the coding one. A run on a `repo` keeps the coding guidance unless a profile replaces it.

To show progress while a run works, or to hold a conversation over several turns, see [Streaming and sessions](sdk-streaming-and-sessions.md).

## How to test it

```bash
pytest tests/unit/test_function_tools.py tests/unit/test_structured_output.py \
  tests/unit/test_sdk_scratch_runs.py -v
```

Test your own app the same way with [`agent_forge.testing`](python-sdk.md#test-your-app-without-a-key).

## Related

- [Python SDK](python-sdk.md)
- [ADR-050](../adr/050-sdk-for-agentic-apps.md)
