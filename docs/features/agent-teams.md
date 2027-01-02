# Make several agents work together

**Status:** available, experimental: tested with scripted models, with no live report yet. **For:** a Python developer who has one
[working agent](python-sdk.md) and wants specialists that share a job.

Give each specialist its own `Agent`, then pass it to another agent as a tool
with `as_tool`. The lead writes the task and reads the answer. Your check, not a
model, decides whether the specialist's work passed.

## Run the example

```bash
git clone https://github.com/akoita/agent-forge && cd agent-forge
python3 -m venv .venv && source .venv/bin/activate && pip install -e .
python examples/apps/agent_team.py --scripted   # no key, no sandbox
```

A support lead gets a customer's email. It calls `fix_bug`, which repairs the
shop's code, and `check_policy`, which returns a typed decision. You see:

```text
[fix_bug] Verified: `python3 -m unittest` passed on a clean copy with the change.
...
reply: Thanks for telling us. You keep the $81 price, and the discount bug is fixed.
```

With a [sandbox and a model key](python-sdk.md#first-run), leave out `--scripted`
to run it on a real model. The code is in
[`agent_team.py`](../../examples/apps/agent_team.py).

## Let a lead agent decide who to call

```python
from agent_forge import Agent

fix_bug = Agent(instructions="Fix bugs with the smallest change.").as_tool(
    "fix_bug",
    "Find and fix a bug in the shop's code. Describe what is wrong.",
    repo="path/to/repo",
    verify_command="pytest -q",       # your project's own check
)
lead = Agent(tools=[fix_bug], max_cost_usd=0.20)   # the limit covers the whole team

result = lead.run_sync("Customer email: the discount is applied twice.")
print(result.message)
for part in result.delegated:         # one entry per call, in the order they ended
    print(part.tool, part.result.verified)
    print(part.result.patch)          # the checked change, for you to apply
```

```mermaid
flowchart LR
    App[Your program] -->|task| Lead[Lead agent]
    Lead -->|fix_bug: task| Fixer[Fixer on a copy of the repo]
    Lead -->|check_policy: task| Policy[Policy agent]
    Fixer --> Check{Your check}
    Check -->|check_passed, patch| Lead
    Policy -->|typed output| Lead
    Lead -->|RunResult .message .delegated| App
```

| Rule | Behavior |
| --- | --- |
| What a specialist knows | Only the task the lead writes, its own `instructions`, and its `repo` or `files`. It does not see the lead's conversation. |
| Your files | A specialist works on a copy of the repository's last commit. Nothing changes in `repo`; apply `part.result.patch` yourself. |
| What the lead is told | How the run ended, `check_passed` when there is a check, the typed `output`, the last message and the patch (first 8,000 characters). |
| Limits | Tokens and cost of every specialist count for the lead. A specialist gets what the lead has left, or its own lower limit. |
| At the same time | Calls the lead makes in one step run together when `approval_mode` is `auto`. Each gets what was left when it started, so together they can pass the limit before the lead stops. |
| Approvals | A specialist without `on_approval` asks the lead's. The stricter `approval_mode` of the two applies. When the lead [waits for approvals](waiting-approvals.md), such an action is refused. |
| Text from outside | When a specialist reads a web page or a connected service, the lead [asks more](../guide/stay-in-control.md#after-the-agent-reads-outside-text) too, and the other way round. |
| Depth | Specialists can have specialists, up to five levels. |

An `Agent` you start inside your own [function tool](sdk-building-blocks.md#give-the-agent-your-own-functions)
counts for the calling run in the same way.

## Decide the order yourself

When the steps are always the same, plain Python is cheaper and easier to
follow than a lead agent:

```python
cause = investigator.run_sync(f"Find the cause: {report}", repo=repo, output_type=Cause)
fix = fixer.run_sync(f"Fix this: {cause.output}", repo=repo, verify_command="pytest -q")
if fix.verified:
    review = reviewer.run_sync("Review change.patch", files={"change.patch": fix.patch})
```

Without `verify_command`, `run` edits `repo` itself. To keep it unchanged, give
the investigator a copy.

## Which way to choose

| You want | Use |
| --- | --- |
| The same steps every time | Plain Python, above |
| A model to choose who helps, and when | `as_tool` |
| Agents described in a file, each step checked and merged before the next | [`system.yaml`](../system-spec.md) (experimental) |
| One coding job split over parallel branches | [Super-Agent](super-agent-and-systems.md) (experimental) |

Start with one agent. Each specialist is a separate conversation, so a team
costs more tokens than one agent doing the same work.

## When something goes wrong

| You see | Do this |
| --- | --- |
| `... could not run: No API key for provider ...` in the lead's tool result | Set the key of the provider you gave that specialist. |
| The lead says it is done, but `part.result.verified` is `False` | Trust `verified`. `print(part.result)` says why the check failed. |
| `The calling agent has used its cost limit` | Raise the lead's `max_cost_usd`. |
| A specialist misses facts | Ask for them in the tool's description; the lead writes the task from it. |

## How to test it

```bash
pytest tests/unit/test_agent_teams.py "tests/unit/test_examples.py" -v
```

To test your own team, give each agent its own
[`ScriptedModel`](python-sdk.md#test-your-app-without-a-key), as the example does.

## Limits

- `Agent.stream` shows a specialist as one tool call, without its inner steps.
- The lead cannot continue a specialist's conversation: each call starts fresh.
