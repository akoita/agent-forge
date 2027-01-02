# RFC 019 — A Guided Software Factory: From an Idea to Work Agents Can Build

**Status:** Proposed · 2027-01-02 · Milestone [58](https://github.com/akoita/agent-forge/milestone/58), Epic [#1046](https://github.com/akoita/agent-forge/issues/1046)
**Related:** [ADR-054](../adr/054-software-factory-decision-records-as-portable-skills.md) (decision records as skills), [RFC-015](015-verified-software-factory.md) (verified pipeline), [RFC-018](018-multiplayer-sessions.md) (shared sessions), [ADR-063](../adr/063-features-in-the-core-interfaces-stay-thin.md) (features in the core), [#854](https://github.com/akoita/agent-forge/issues/854) (autonomy levels)

**Reader:** the contributor who builds the next Software Factory steps.

**Recommendation:** make one plan, written from a plain idea, the source of all later work. The plan names who decides what, covers the whole life of the product, and holds a backlog where each item has a check. Agent Forge reads that plan, sends ready items to coding agents in separate copies, and re-runs every earlier check before an item counts as done.

## Problem

| Today | Effect |
| --- | --- |
| A person must know which decision record to ask for | People without a software background cannot start |
| Records and the coding agents are not connected | Someone copies the goal, the decisions and the check by hand, and forgets some |
| A thread's check covers its own change | A later change can break an earlier one that had passed |
| Shared sessions share a chat, not decisions | Two agents can build on two different answers |

## Goals and non-goals

| Goals | Non-goals |
| --- | --- |
| From an idea in plain words to work that can start, with a few questions at most | A new issue tracker |
| One answer per question, by the person who decides it | Agents that play the CEO or the architect |
| Agents build items from the plan, each with its check | Running without people |
| Earlier results stay true while the product grows | A claim of legal or standards compliance |

## Evidence

Most are recent preprints, and several use simulated users or one model.

| Finding | Consequence here |
| --- | --- |
| One to three questions kept 86 to 94% of the benefit of unlimited questions ([2610.24411](https://arxiv.org/abs/2610.24411)) | Ask three at most, write the rest as assumptions |
| Agents carried out 94 to 98% of the choices they asked about, and 61 to 66% of the others ([2612.46079](https://arxiv.org/abs/2612.46079)) | Put every decision in the agent's task |
| Two cooperating agents did about half as well as one doing both jobs ([2601.13295](https://arxiv.org/abs/2601.13295)) | Parallel work only in separate places, with the exchange between them agreed first |
| Agents solved fewer issues when they built on their own earlier work ([survey, 2612.21569](https://arxiv.org/abs/2612.21569)) | Re-run the checks of finished items |
| Prompts for clean code did not stop its decay over a long task ([2603.24755](https://arxiv.org/abs/2603.24755)) | Measure growth, do not only ask |
| A reviewer that did not build the change raised solved tasks by 4 to 10 points ([2610.34577](https://arxiv.org/abs/2610.34577)) | Try it on larger work, off by default |
| On small, clear fixes, specs and a second AI review added nothing ([our trial](../eval/spec-trial-2026-12.md)) | Keep small work light |

## Proposal

```mermaid
flowchart LR
    Idea["Idea"] --> Plan["plan.md<br/>decisions, areas, backlog"]
    Plan --> Next{"What is next?"}
    Next -->|"a decision"| Person["The person<br/>who decides it"]
    Person --> Plan
    Next -->|"ready work"| Thread["Agent thread<br/>in its own copy"]
    Thread --> Check["Fresh check, plus the<br/>checks of finished items"]
    Check -->|"passes, person lands it"| Plan
    Check -->|"fails"| Thread
```

### 1. The plan

The plan is a Markdown record in the format of the [`product-file` skill](https://github.com/akoita/agent-toolkit/blob/main/plugins/portable/product/skills/product-file/references/guided-start.md). It works in any coding agent, and its two scripts only read. This part is built; [a worked example](https://github.com/akoita/agent-toolkit/blob/main/docs/examples/rehearsal/README.md) shows it.

### 2. Building from the plan

- **Read:** a core module parses the plan and returns the same *decide*, *doing*, *start* and *hold* lists as the skill's `next_steps.py`. A shared set of example plans keeps the two in step.
- **Start:** one action turns a ready item into a Super-Agent thread. Its task is the item's brief, and its check is the item's command, protected as in [ADR-068](../adr/068-protected-checks-fail-the-run-and-specs-stay-records.md).
- **Refuse:** an item with an open decision does not start. An item whose command already passes before the work is shown to the person, because its check proves nothing.
- **Finish:** the item becomes `Done` when its thread lands, not when the agent says so.

### 3. Earlier checks stay true

An item's checkout runs the command of every finished item, and again before landing when other work landed meanwhile. A failure names the item that broke. The list is written when the work starts and completed from the ticket ledger, so a thread cannot shorten it.

### 4. Several people and agents

RFC-018 gives identity, roles and the team queue. The plan adds what is shared between sessions:

| Conflict | Rule | Enforced by |
| --- | --- | --- |
| Two answers to one question | The role's person answers; others comment | The core, with the signed-in person in a shared session |
| Two items in one place | The second waits | The core, when it starts a thread |
| Two people take one item | The first recorded start wins | The ticket ledger |
| Two parts that must fit together | Their agreement is an item of its own, needed by both | The plan's `Needs` column |

### 5. Who starts what

| The factory does it | It proposes | Always a person |
| --- | --- | --- |
| Draft, order the work, run checks, notice what is due | Start an item, change the scope, open a pull request | Spend, publish, accept a risk, answer a legal question, stop the product |

It proposes at the end of an item, never in the middle of one. In a field study of 15 developers, 52% of suggestions were taken up after a commit and 62% were dismissed during an edit ([2601.10253](https://arxiv.org/abs/2601.10253)). Moving something from the second column to the first follows [#854](https://github.com/akoita/agent-forge/issues/854).

## Alternatives

| Option | For | Against |
| --- | --- | --- |
| **A plan file in the repository** (recommended) | Works offline, in any agent, with history and review from Git | Two people editing the same lines get a merge conflict |
| GitHub issues as the plan | Familiar, shared by default | Needs an account, and keeps strategy in public for public repositories. [#840](https://github.com/akoita/agent-forge/issues/840) already brings issues into the ledger |
| A database behind Studio | Live updates | Another store to host and back up, unusable from other agents |
| One long run from the idea | Nothing to read | Errors pile up, and nobody decided what was built |

## Delivery

Each step can be reverted alone and has its own stop rule.

| Step | Done when | Stop if |
| --- | --- | --- |
| 1. Guided start (agent-toolkit) | An idea becomes a checked plan | Three people prefer a plain chat and a list |
| 2. Build an item from the plan ([#1041](https://github.com/akoita/agent-forge/issues/1041)) | One action starts an agent with the item's brief and check. Built for the terminal: [build from a plan](../features/build-from-a-plan.md) | It is slower than pasting the task |
| 3. Checks of finished items ([#1042](https://github.com/akoita/agent-forge/issues/1042)) | A test shows a later item that breaks an earlier one and cannot land. Built | Step 4 shows no fewer breakages |
| 4. Trial on work that builds on itself ([#1043](https://github.com/akoita/agent-forge/issues/1043)) | The same product built from a plan and from one long request, judged by hidden checks | The plan gives no better result for its cost |
| 5. The plan in Studio ([#1044](https://github.com/akoita/agent-forge/issues/1044)) | Each person sees what waits for them, and their answer carries their sign-in | Nobody opens it in two weeks |
| 6. Reminders ([#1045](https://github.com/akoita/agent-forge/issues/1045)) | One note when something is due or can start | More than half are ignored |

What happens after the merge (going online, watching, repairing) is [RFC-020](020-from-merged-to-running.md).

Step 4 uses a paid model and needs the maintainer's approval and a spending cap.

## Verification

- Steps 2, 3 and 5 are tested with the scripted model: two items in separate places run together, two in one place do not, an open decision blocks a start, and an edited plan in a thread changes nothing that decides its result.
- Commands in a plan come from a model. They run in the sandbox like any other command, never on the host, and a plan grants no permission.

## Risks

| Risk | Answer |
| --- | --- |
| The plan looks complete and is not | It says so, lists its assumptions, and marks what a specialist must confirm |
| Records nobody reads | One plan, short by rule, and a stop rule per step |
| Text in a plan gives orders to an agent | The plan is data: it can name work and checks, not change policy |
| Re-running all checks gets slow | Run them once before landing, not after each edit |

## Open questions

1. **Where do answers from Studio go?** Recommended: into the plan file, as an edit the person sees.
2. **Is a growth limit worth it?** Recommended: first report growth in the trial of step 4, and add a limit only if quality visibly drops.
