# Build from a plan

Give the work items of a plan to coding agents. Each item becomes a task with its own check, separate places are built at the same time, and nothing starts while a decision it needs is open.

**Status:** experimental. Tested with scripted agents and in the OS sandbox. First runs on a small real product are under way, and not in Studio yet ([#1044](https://github.com/akoita/agent-forge/issues/1044)).

## Start

Prerequisites: a Git project with at least one commit, a [model key](../getting-started.md), and a plan. [Make the plan from your idea](software-factory.md#start-from-your-idea) with the `product-file` skill, or write one in [its format](https://github.com/akoita/agent-toolkit/blob/main/plugins/portable/product/skills/product-file/references/record-format.md).

See what waits for an answer and what can start. This uses no model and no key:

```bash
agent-forge plan next docs/product
```

Read the task an agent would get:

```bash
agent-forge plan start docs/product B1 --dry-run
```

Start one item, or leave out the name to start everything that can start now:

```bash
agent-forge plan start docs/product B1
```

Expected result: a table with the item's state, the plan's row updated, and what comes next. Commit the plan to share it.

| Option | What it does |
| --- | --- |
| `--keep-going` | When work lands, starts what it made possible, until nothing more can start. Each item is started once. |
| `--max-cost 0.25` | Caps each attempt at an item, in US dollars (estimate). It does not cap the whole run. |
| `--verify-command "..."` | The project's whole check. It runs on the merged result, and on items that are checked by hand. |
| `--no-auto-integrate` | Leaves checked work for you to merge with `agent-forge super integrate`. |
| `--from-scratch` | Ignores the work of an agent that a limit cut short. |
| `--even-if-passing` | Starts an item whose check passes before any work. |
| `plan next --save` | Writes what agents have done into the plan, for example after you merged work yourself. |

## What happens to an item

```mermaid
flowchart TD
    Todo["Todo"] --> Ready{"Decisions answered,<br/>earlier items done,<br/>place free?"}
    Ready -->|no| Todo
    Ready -->|yes| Before{"Does its check<br/>pass already?"}
    Before -->|yes| You1["You look: done, or a weak check"]
    Before -->|no| Agent["An agent works in its own copy"]
    Agent --> Check{"Its command passes<br/>on a clean copy?"}
    Check -->|"no, after retries"| You2["You decide in the inbox"]
    Check -->|yes| Earlier{"Do the checks of<br/>finished items still pass?"}
    Earlier -->|"no, after retries"| You2
    Earlier -->|yes| New{"Did the agent write<br/>the test itself?"}
    New -->|yes| You3["You read the test, then merge"]
    New -->|no| Done["Merged, and Done in the plan"]
```

- **Whether to build comes first.** When an [`idea.md`](https://github.com/akoita/agent-toolkit/blob/main/plugins/portable/product/skills/product-file/references/guided-start.md#build-it-at-all) beside the plan still waits for its owner, or says not to build, nothing starts.
- **One answer per question.** An item that needs an open decision does not start. Neither does one whose answer came from someone else than the person who decides.
- **The same facts for every agent.** The task carries all decisions, assumptions and the non-goals of the direction record.
- **A limit does not waste work.** When an agent is cut short, its change is checked like any other and lands if it passes. Otherwise it is kept, and the next start continues from it.
- **The version that passed counts.** If an agent passes the check and then breaks it with more edits, the version that passed is used, and the result lists what was left out.
- **One place, one agent.** Two items that touch the same folder or file run one after the other. An item that names no place runs alone.
- **Finished work stays finished.** The command of every `Done` item runs on the new change too. It runs again just before merging when other work landed meanwhile. An agent that breaks an item is told which one.
- **A check by hand stays yours.** The work is merged once `--verify-command` passes. Mark the item `Done` after you tried it.

**To let work land without you,** commit an item's test before you start it. A test that the agent writes [waits for you to read it](check-integrity.md#new-files-named-like-the-check-command), because it judges the agent's own work.

## When it stops

| You see | Do this |
| --- | --- |
| `B3 waits for D2, an answer from Ana` | Write the answer, the name and the date in the plan. |
| `was not started: its check passes already` | Mark it `Done`, give it a check that fails today, or add `--even-if-passing`. |
| `Waiting for you` with a ticket id | Run `agent-forge super inbox`. To merge work you have read: `agent-forge super integrate --ticket <id>`, then `agent-forge plan next docs/product --save`. |
| `the state of B1 is ...` | A `\|` inside a cell splits it. Put such a command in a script. |
| `Breaks finished work. B1 (...)` | The change is kept, not merged. Ask for another try in `agent-forge super inbox`, or change B1 in the plan if it should no longer hold. |
| `Fails without this change too: B1` | B1 was broken before. Repair it: until then, it protects nothing. |
| `cut short (Max iterations reached)` | The work passed and landed. To give agents more steps, raise `default_ticket_max_iterations` under `[super_agent]` (12 by default). |
| An item went back to `Todo` | Its work failed or was rejected. Make the outcome or the check clearer, then start it again. |

## Limits

- A passing command does not prove that a page looks right. Open the result yourself, also with damaged data, when people will see it.
- The plan's commands run in the sandbox, as any check does. A plan grants no permission.
- Agents know about each other only through the plan. If two items exchange something, make agreeing on it an item of its own.
- An agent is told not to edit a finished item's tests, but by default nothing stops it. With [`compare_original_tests`](check-integrity.md), an item that passes only after its tests were edited counts as broken.
- Finished items that are checked by hand are not checked again. Every other finished item adds its command's time to each new item.

## Code and tests

- Reading the plan and choosing what can start: [`work_plan.py`](../../agent_forge/orchestration/work_plan.py). It gives the same answer as the skill's `next_steps.py`.
- Tickets and the run: [`plan_intake.py`](../../agent_forge/orchestration/plan_intake.py). Checks of finished items: [`earlier_checks.py`](../../agent_forge/orchestration/earlier_checks.py). The terminal commands are in [`cli/plan.py`](../../agent_forge/cli/plan.py).

```bash
python -m pytest tests/unit/test_plan_intake.py
```
