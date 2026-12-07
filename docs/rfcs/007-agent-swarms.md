# RFC 007 — Agent Swarms in the Super-Agent

**Status:** Accepted · 2026-12-01 ([ADR-035](../adr/035-agent-swarms-pattern-runtime.md))
**Related:** [RFC-005](005-super-agent-project-orchestration.md), [RFC-006](006-super-agent-session-supervisor.md), [ADR-011](../adr/011-worktree-isolated-parallel-execution.md), [ADR-031](../adr/031-multi-agent-cloud-platform-and-super-agent.md), [ADR-032](../adr/032-evidence-gated-orchestration-and-core-package-boundary.md), Milestone 24 epic [#389](https://github.com/akoita/agent-forge/issues/389)

**Reader:** the maintainer deciding how the Super-Agent should run several agents on one goal.

**Recommendation:** add *swarms*: a group of worker threads with one goal, one named pattern and one fan-in step. The supervisor writes a typed swarm plan. A fixed runtime runs it under hard caps, checks every member, then selects one result or merges disjoint results. The user approves the plan with a cost estimate and integrates once. Ship best-of-N first, then split, then read-only review and hypothesis swarms. Keep swarms experimental until a cost-matched eval supports them.

## Contents

- [Problem](#problem)
- [Evidence](#evidence)
- [Proposal](#proposal)
- [Alternatives](#alternatives)
- [Boundaries and safety](#boundaries-and-safety)
- [Delivery plan](#delivery-plan)
- [Verification](#verification)
- [Open questions](#open-questions)

## Problem

The supervisor ([RFC-006](006-super-agent-session-supervisor.md)) starts one isolated worker thread per request. Two kinds of goals need more than one thread:

- **Hard single changes.** One attempt may fail or pick a weak design. Several independent attempts, filtered by the check, raise the chance that one is right.
- **Multi-part goals.** An endpoint, its test and its README section can run in parallel when their files do not overlap.

Today the supervisor can call `start_thread` several times, but nothing ties those threads together. There is no shared cap, no early stop, no step that compares or merges results, and no single integration. The user ends up comparing diffs by hand.

## Evidence

Published results point to one design: parallel attempts plus good selection help, while agents talking to each other mostly add cost.

| Finding | Result | Source |
| --- | --- | --- |
| Parallel rollouts with a pairwise tournament over short summaries | SWE-bench Verified 70.9% to 77.6%; Terminal-Bench 47.0% to 59.1% (one model) | [arXiv 2604.16529](https://arxiv.org/abs/2604.16529) |
| Judge selection vs voting vs synthesis | Win rate 0.81 vs 0.50 vs 0.18; copies of one model gave 0.51 | [arXiv 2603.20324](https://arxiv.org/abs/2603.20324) |
| One independent critic that sees the task and the diff | +4 to +9 points at 1.00 to 1.25× cost; same-agent completion gates cost 1.5 to 1.8× | [arXiv 2610.34577](https://arxiv.org/abs/2610.34577) |
| Decomposable vs sequential tasks | +81% on a decomposable task; −39% to −70% on sequential planning | [arXiv 2512.08296](https://arxiv.org/abs/2512.08296) |
| Peer debate vs isolated self-correction | Self-correction matched or won with 2.1 to 3.4× fewer tokens | [arXiv 2605.00914](https://arxiv.org/abs/2605.00914) |
| Multi-agent failure modes | Most failures are system design and verification gaps, not model limits | [arXiv 2503.13657](https://arxiv.org/abs/2503.13657) |

Three rules follow. Select one candidate instead of blending several. Mix model families when possible, because copies of one model produce near-identical candidates. Put the gate in code, because agents overrate their own success.

## Proposal

### Concepts

| Concept | Meaning |
| --- | --- |
| **Swarm** | A group of member tickets with one goal, one pattern, caps and a state. Stored in the RFC-005 ledger. |
| **Member** | One worker thread, unchanged from RFC-006: its own worktree, sandbox and check. It carries a role and a model. |
| **Pattern** | Code that validates a plan, drafts member tickets and runs the fan-in. |
| **Swarm plan** | The typed request the supervisor writes and the user approves. |
| **Selection record** | The judge's comparisons, votes, probabilities, and the user's final pick. |

```mermaid
flowchart LR
    User["User in Studio"] -->|"asks"| Sup["Supervisor\n(writes swarm plan)"]
    Sup -->|"plan + cost estimate"| Card["Approval card"]
    Card -->|"approved"| RT["Swarm runtime\n(caps, early stop)"]
    RT --> M1["Member 1\nworktree + check"]
    RT --> M2["Member 2\nworktree + check"]
    RT --> M3["Member 3\nworktree + check"]
    M1 & M2 & M3 --> Fan["Fan-in by pattern\n(select or ordered merge)"]
    Fan -->|"ready"| User
    User -->|"integrate once"| Main["Target branch"]
```

Members never message each other. Each reports one result to the runtime.

### Swarm plan

```yaml
pattern: best_of_n            # best_of_n | split | review | hypothesis
goal: Add a /health endpoint with a test
members:
  - {model: claude-haiku-5-5, count: 2}
  - {model: gemini-4-hydrogen, count: 1}
gate: verify                  # the workspace check command
select: judge_then_user       # judge_then_user | user | auto
caps: {members: 3, cost_usd: 1.00, minutes: 30}
stop: {passing: 2}            # cancel the rest once two members pass
```

The runtime validates the plan before the approval card appears. A plan above `super_agent` limits is refused, not trimmed. The card shows an estimate: members × default ticket tokens × model price.

### Swarm state machine

```mermaid
stateDiagram-v2
    [*] --> awaiting_approval
    awaiting_approval --> running: "user approves"
    awaiting_approval --> cancelled: "user declines"
    running --> selecting: "stop rule met or all members ended"
    running --> cancelled: "user cancels"
    running --> failed: "cap reached or no member passed"
    selecting --> ready: "winner chosen or merge checked"
    selecting --> failed: "merge conflict after remediation"
    ready --> integrated: "user integrates"
    ready --> cancelled: "user discards"
    integrated --> [*]
    cancelled --> [*]
    failed --> [*]
```

Leaving `running` for any reason cancels the members still working. Ending in `cancelled` or `failed` removes every member worktree and sandbox.

### Patterns

| Pattern | Members | Fan-in | Writes |
| --- | --- | --- | --- |
| `best_of_n` | N attempts at the same ticket, models from the plan | Check filters; judge recommends among passing members; user confirms; winner integrated, others removed | One member's diff |
| `split` | One member per disjoint scope | Merge in dependency order onto a swarm branch, run the whole-goal check there, offer one integration | All members' diffs |
| `review` | Read-only reviewers with one lens each, then one refuter per finding | One report with surviving findings | None |
| `hypothesis` | Read-only investigators with one hypothesis each | The supervisor proposes one fix thread | None until the fix thread |

`split` refuses plans whose scopes overlap without a dependency edge, and plans where every part depends on the previous one. A sequential goal runs as one thread.

### Selection

The judge compares passing members in pairs, with a few votes per pair, and the winners advance. It reads a short summary per member (task, diff stats, check result, the worker's note) and the diff, never the raw transcript.

Comparisons go through the RFC-006 `DecisionPolicy` as `choice` questions, so a decision model or the configured LLM can answer. Every comparison is logged with the user's final pick. That log measures judge accuracy, and it decides when `select: auto` is safe to offer.

### Supervisor tools

| Tool | Effect | Approval |
| --- | --- | --- |
| `start_swarm(plan)` | Validate the plan, show the card, start members | ask |
| `read_swarm` | State, members, caps used, selection record | none |
| `cancel_swarm` | Cancel all members and clean up | none |
| `integrate_swarm` | Integrate the chosen member or the swarm branch | ask |

The supervisor cannot choose a winner for the user unless the user set `select: auto`.

### Studio surface

- A swarm card in the supervisor chat, with one lane per member: model, state, check result, and tokens and dollars against the cap.
- Idle and cancelled lanes collapse; failed lanes stay visible.
- A compare view with passing diffs side by side and the judge's reasons.
- One notification when the swarm is ready, not one per member.

### Swarm skill

`skills/swarm/SKILL.md` tells the supervisor when a swarm pays and which pattern fits. It loads through the Agent Skills loader ([#285](https://github.com/akoita/agent-forge/issues/285)). Until that ships, the same text is a section of the supervisor prompt. Saved plans in `.agent-forge/swarms/*.yaml` can be started by name.

### Defaults

| Setting | Default | Limit |
| --- | --- | --- |
| Members | 3 | 8, and within `super_agent.max_concurrent_workers` for parallel runs |
| Cost cap | $1.00 per swarm | `super_agent.max_total_cost_usd` when set |
| Time cap | 30 minutes | — |
| Member models | Haiku 5.5, plus a second model family when a key and quota exist | Latest model families only |
| Selection | `judge_then_user` | `auto` is opt-in |
| Feature flag | off | `super_agent.swarms_enabled` |

The settings are `super_agent.swarms_enabled` and the `super_agent.swarm_*` keys in [configuration](../configuration.md).

**Implementation status:** the swarm record, its state machine, caps and the group runtime shipped with #391. The best-of-N fan-in ships with #392: list ready members with diff stats, check result and the worker's note, choose one, and integrate only that one. The supervisor tools (`start_swarm`, `read_swarm`, `wait_for_swarm`, `cancel_swarm`, `integrate_swarm`) and the cost estimate on the approval card ship with #393. The Studio swarm card and compare view ship with #394. Judge selection ships with #395: a pairwise tournament through `DecisionPolicy` (`agent_forge/orchestration/decisions.py`), the selection record on the swarm, `select` modes, and an exportable selection log. Split ships with #396: plan checks on scopes and `depends_on`, a swarm branch, ordered merges with one restart per conflicting part, and the whole-goal check before one integration. Review ships with #397: read-only reviewers per lens report claims as JSON, one read-only refuter per claim, a report of the claims that hold, and one fix thread from it. Hypothesis ships with #398: investigators (ticket kind `investigate`) test one cause each in a throwaway worktree, report a verdict with evidence, and the supported causes can start one fix thread. The playbook ships with #399 as the bundled `swarm` skill (`agent_forge/skills/swarm/SKILL.md`, Agent Skills format), which is also the supervisor's swarm prompt until the skill loader (#285) lands, plus saved plans in `.agent-forge/swarms/*.yaml` and `list_swarm_plans`. The harness ships with #400; a Haiku pilot eval ([results](../eval/swarms-2026-12.md)) found no pattern that clearly beats a matched-cost single session, so every pattern stays experimental and opt-in.

## Alternatives

| Option | Decision | Trade-off |
| --- | --- | --- |
| **A. Patterns run by a fixed runtime, plus a SKILL.md playbook** | Recommended | Caps, early stop and fan-in are enforced in code. Adds a swarm record and pattern classes. |
| B. A SKILL.md playbook only, over `start_thread` | Rejected | No code change, but the model must remember caps, stop rules and comparison steps, which is the main failure source in multi-agent systems. |
| C. Members message each other (team or debate) | Rejected | More tokens, conformity effects, and unclear accountability for the final diff. |
| D. Leaderless fleet that claims tasks from a shared board | Rejected | Suits very long greenfield runs; gains at small scale are smaller than a model upgrade. |
| E. Blend candidates into one synthesized diff | Rejected | Synthesis scored below a single model in published comparisons; selection is cheaper and clearer. |

## Boundaries and safety

- **Package.** Swarm record, runtime and patterns go in the Super-Agent package that [#297](https://github.com/akoita/agent-forge/issues/297) splits out. The code speaks of tickets, scopes, checks and diffs only, so `scripts/check_boundaries.py` stays green.
- **No approval by proxy.** Members and the supervisor never answer another session's approval and never integrate without the user.
- **Read-only roles.** `review` members get no write tools. `hypothesis` investigators also get `run_shell` to run tests, but only in their own throwaway worktree and `--network none` sandbox; the worktree and any change are removed when they end. Tests enforce both.
- **Fail closed.** An unknown pattern, a plan over a limit, or a reached cap stops the swarm. Nothing is trimmed silently.
- **Isolation.** Each member keeps its own worktree and `--network none` sandbox, with host-brokered credentials ([ADR-014](../adr/014-host-brokered-auth-and-git-push.md)).
- **Experimental.** Off by default per ADR-032 until the eval below supports another status.

## Delivery plan

Tracked in Milestone 24, epic [#389](https://github.com/akoita/agent-forge/issues/389).

1. **Design:** this RFC and [ADR-035](../adr/035-agent-swarms-pattern-runtime.md) ([#390](https://github.com/akoita/agent-forge/issues/390)).
2. **Best-of-N with user pick:** swarm record and runtime ([#391](https://github.com/akoita/agent-forge/issues/391)), the pattern ([#392](https://github.com/akoita/agent-forge/issues/392)), supervisor tools ([#393](https://github.com/akoita/agent-forge/issues/393)), Studio swarm card ([#394](https://github.com/akoita/agent-forge/issues/394)).
3. **Selection:** judge through `DecisionPolicy` ([#395](https://github.com/akoita/agent-forge/issues/395)).
4. **Split:** swarm branch and whole-goal check ([#396](https://github.com/akoita/agent-forge/issues/396)).
5. **Read-only patterns:** review ([#397](https://github.com/akoita/agent-forge/issues/397)) and hypothesis ([#398](https://github.com/akoita/agent-forge/issues/398)).
6. **Skill and evidence:** SKILL.md playbook ([#399](https://github.com/akoita/agent-forge/issues/399)) and the cost-matched eval ([#400](https://github.com/akoita/agent-forge/issues/400)).

## Verification

- **Unit:** plan validation, every state transition, each cap, early stop, cancel and cleanup, read-only enforcement, tournament logic with scripted judges.
- **Integration:** a best-of-N swarm of two members on a stand-in sandbox with real worktrees; a split swarm whose two parts merge cleanly and one whose parts conflict.
- **Live (Haiku 5.5):** one best-of-N and one split run on small tasks, recorded in the PRs.
- **Eval ([#400](https://github.com/akoita/agent-forge/issues/400)):** each pattern against a single session at matched dollar cost, reporting verified completion, cost, time, interruptions and judge agreement.

## Open questions

1. Should a best-of-N member that fails the check get one retry, as single threads do, or should the swarm rely on its other members? This RFC proposes no retry inside a swarm.
2. Should removed members' branches be kept for a few days for inspection? This RFC proposes deleting worktrees but keeping branches until the swarm is integrated or discarded.
3. Should the judge also see the check's full log, or only pass and fail? This RFC proposes pass and fail plus test counts, to keep the judge's input short.
