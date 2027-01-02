# Approvals that can wait

For developers who build an app with the [Python SDK](python-sdk.md). A run pauses at an action that needs a person, your program may end, and the run continues when the answer arrives, hours later or in another process.

Use [`on_approval`](sdk-building-blocks.md#give-the-agent-your-own-functions) instead when someone can answer while the program runs.

## Pause a run

```python
from agent_forge import Agent, function_tool

@function_tool
def refund(order_id: str, amount: float) -> str:
    """Refund an order."""
    return shop.refund(order_id, amount)

agent = Agent(tools=[refund], wait_for_approval=True)
result = agent.run_sync("Order A-1002 arrived broken. Refund it.")

if result.state == "paused" and result.waiting_approval:
    waiting = result.waiting_approval
    print(waiting.describe())                  # the tool, the reason and every argument
    save_for_later(waiting.run_id, waiting.digest)
```

The refund has not run. `paused` without a `waiting_approval` means another stop, such as a budget.

## Answer it later

Create the agent the same way, with the same provider, model and tools, then resume.

```python
from agent_forge import ApprovalAnswer

answer = ApprovalAnswer(approved=True, digest=digest, answered_by="dana@example.com")
result = agent.resume_sync(run_id, answer)     # or: await agent.resume(run_id, answer)
```

Send back the digest of the action the person **saw**. Do not read it again from the run when the answer arrives: that would approve whatever waits then. `agent.waiting_approval(run_id)` gives the current action for showing it.

The result may be `paused` again, at the next action that needs a person.

```mermaid
stateDiagram-v2
    [*] --> running
    running --> paused: an action needs a person
    paused --> running: resume with yes, the action runs once
    paused --> running: resume with no, the agent reads the refusal
    paused --> paused: the action changed, or no answer given
    running --> completed
```

Try both steps without a key: `python examples/apps/approve_later.py --scripted`.

## What an answer covers

| Rule | Behavior |
| --- | --- |
| One exact action | The digest covers the run, folder, tool and its definition, final arguments, kind and reason. If any differs on resume, the run asks again and the action does not run. |
| Once | The answer is marked as used on disk before the action starts. A second use is refused. |
| In time | A yes counts for 24 hours. Change it with `Agent(approval_lifetime=timedelta(hours=1))`. A no always counts. |
| No wider permission | Hooks, `approval_mode="deny"` and the other checks run again and can still refuse. |
| One at a time | A run that is working cannot be resumed by another program or task. |
| On record | The question, the answer, `answered_by` and the time are in the run's journal. |

## When something goes wrong

`resume` raises `WaitingApprovalError`, and the action does not run.

| Message | What to do |
| --- | --- |
| `This answer is for another action` | Show `agent.waiting_approval(run_id)` and ask the person again. |
| `This approval expired` | Call `agent.resume(run_id)` without an answer. The run pauses again with a new digest. |
| `This action was already answered` | If the program was cut off after the answer, call `agent.resume(run_id)` without one. See below. |
| `Run … is working now` | Wait for the other program. |
| `The folder of run … is gone` | A run without `repo` uses a temporary folder, which a restart may clear. Pass `repo` for long waits. |

**If the program dies during an approved action**, nobody can tell whether it finished. Agent Forge does not repeat it. On the next resume the agent is told that the outcome is unknown. Give your function an idempotency key, such as the order id, if the action must never happen twice.

## What your app must do

- **Check who answers.** `answered_by` is only recorded. Sign the person in and check that they may approve before you call `resume`.
- **Show the whole action.** `describe()` prints every argument and makes hidden characters visible. Escape it for HTML.
- **Keep the run folder private.** `~/.agent-forge/runs/<id>` holds the conversation. Someone who can write there can change the run.
- **Re-check what can change.** The digest covers the call, not the world: a push sends the commits that exist when it runs.

## Limits

- Not with `verify_command`, `spec`, `Agent.session()` or a custom `react_loop_fn` yet. Each raises `ValueError`.
- A gated call inside a subagent, a Code Mode script or an [agent used as a tool](agent-teams.md) is refused, because its parent call cannot stop halfway. An agent that waits cannot be a tool itself.
- `result.delegated` lists only the runs since the last resume. Their cost is always counted.
- The run folder must be on the same machine or a shared disk.
- The time limit of a run starts again at each resume. Steps, tokens and cost carry over.
- In the Python SDK only. The terminal and Studio ask while they run. The hosted service has [its own approvals](hosted-service.md), which still end with the server.

## How to test it

```bash
pytest tests/unit/test_waiting_approvals.py -v
```

## Related

- [ADR-081](../adr/081-approvals-that-wait-cover-one-exact-action.md): why it works this way
- [SDK building blocks for apps](sdk-building-blocks.md)
- [Threat model](../security/threat-model.md), TM-26
