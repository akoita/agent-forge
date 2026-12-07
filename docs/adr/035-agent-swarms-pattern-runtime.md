# ADR-035: Agent Swarms as Patterns Run by a Fixed Runtime

- **Status:** Accepted
- **Date:** 2026-12-01
- **Issues:** [#390](https://github.com/akoita/agent-forge/issues/390) · Epic [#389](https://github.com/akoita/agent-forge/issues/389) · Implements in [#391](https://github.com/akoita/agent-forge/issues/391)–[#400](https://github.com/akoita/agent-forge/issues/400)
- **Deciders:** `@akoita`
- **Design:** [RFC-007](../rfcs/007-agent-swarms.md)
- **Builds on:** [RFC-005](../rfcs/005-super-agent-project-orchestration.md) (ticket ledger), [RFC-006](../rfcs/006-super-agent-session-supervisor.md) (supervisor and worker threads), [ADR-032](032-evidence-gated-orchestration-and-core-package-boundary.md) (evidence gate)

## Context

The supervisor starts one isolated worker thread per request. Goals that need several threads at once, such as competing attempts at a hard change or disjoint parts of one feature, have no shared caps, no step that compares or merges results, and no single integration. Published results show that parallel attempts with code-based checks and judge selection improve coding outcomes, while agents messaging each other mostly add cost. [RFC-007](../rfcs/007-agent-swarms.md) lists the evidence.

## Decision

### 1. A swarm is a group of threads with one pattern and one fan-in

A swarm record in the RFC-005 ledger groups member tickets under one goal, with caps, a state and a selection record. Each member is an unchanged RFC-006 worker thread with its own worktree, sandbox and check.

### 2. The supervisor plans; a fixed runtime executes

The supervisor writes a typed swarm plan. The runtime validates it, shows the user an approval card with a cost estimate, runs the members, enforces caps and early stop, and runs the pattern's fan-in. Caps, stop rules and comparison steps live in code, not in the model's context.

### 3. Four patterns, delivered in this order

| Pattern | Fan-in |
| --- | --- |
| `best_of_n` | Check filters; judge recommends; user confirms; only the winner is integrated |
| `split` | Ordered merge onto a swarm branch, whole-goal check, one integration |
| `review` | Read-only reviewers, one refuter per finding, one report |
| `hypothesis` | Investigators with read tools and test runs in throwaway worktrees, then one fix thread |

### 4. Selection picks one candidate; it never blends

The judge compares passing members in pairs through the RFC-006 `DecisionPolicy`. Every comparison is logged with the user's final pick. `judge_then_user` is the default; `auto` is opt-in.

### 5. Members never talk to each other

No member-to-member messages, no peer debate, no leaderless task boards. Members never answer approvals, and only the user integrates.

### 6. Defaults and status

Three members (max 8), $1.00 and 30 minutes per swarm, members on Haiku 5.5 plus a second model family when available. Swarms are off by default and experimental until the cost-matched eval ([#400](https://github.com/akoita/agent-forge/issues/400)) supports another status.

### 7. The swarm skill is a playbook on top of the runtime

`skills/swarm/SKILL.md` teaches the supervisor when to swarm and which pattern fits. It loads through the Agent Skills loader ([#285](https://github.com/akoita/agent-forge/issues/285)); until then the same text is part of the supervisor prompt.

## Alternatives

| Option | Why not |
| --- | --- |
| SKILL.md playbook only, over `start_thread` | The model would have to remember caps, stop rules and comparisons; nothing enforces them. |
| Members that message each other | More tokens, conformity effects, unclear ownership of the final diff. |
| Leaderless fleet with a shared task board | Suits very long greenfield runs; small-scale gains are below a model upgrade. |
| Synthesize one diff from several candidates | Scored below a single model in published comparisons. |

## Consequences

- New swarm record, runtime and pattern classes in the Super-Agent package ([#297](https://github.com/akoita/agent-forge/issues/297)); generic vocabulary only, so the boundary check stays green.
- Studio gains a swarm card and compare view in the supervisor chat.
- Each swarm multiplies token use by its member count, bounded by its caps.
- The judge log becomes a benchmark for decision models against user picks.
- A sequential goal runs as one thread; `split` refuses it.
