# RFC 006 — Super-Agent as a Session Supervisor

**Status:** Proposed · 2026-12-01
**Related:** [RFC-005](005-super-agent-project-orchestration.md), [ADR-030](../adr/030-full-acp-conformance-and-remote-transport.md), [ADR-031](../adr/031-multi-agent-cloud-platform-and-super-agent.md), [ADR-032](../adr/032-evidence-gated-orchestration-and-core-package-boundary.md), Milestone 23 epic [#322](https://github.com/akoita/agent-forge/issues/322) (phase 6, many agents)

**Reader:** the maintainer deciding how Studio users should run and follow several agent sessions at once.

**Recommendation:** add a *supervisor*: one conversational ACP session that can see, message, and start the user's other sessions. It reports their status, routes the user's instructions to the right session, and proactively proposes next steps. It never approves an action for the user. Build it on a new session registry with an explicit state per session, and ship it opt-in and experimental.

## Problem

Studio sessions are good single conversations. Each one is persisted, reloadable, titled, and has its own draft and warm sandbox. Running several at once still leaves the user as the coordinator:

- **No state at a glance.** A session list shows titles and turn counts. It does not show which session is working, waiting on an approval, done, or failed.
- **No overview.** To learn what happened, the user opens each session and reads its timeline.
- **No routing.** An instruction such as "tell the preview work to also cover HTTPS" means finding the right session by hand.
- **No proactivity.** Nothing notices a failed test run, an approval waiting for ten minutes, or two sessions editing the same file.

The Super-Agent from [RFC-005](005-super-agent-project-orchestration.md) solves a different problem. It is a batch router: it splits one goal into tickets, runs them in worktrees, verifies them, and escalates through an attention budget. It has no conversation with the user and does not know about interactive sessions.

Coding tools are converging on the pattern this RFC proposes: a main agent that the user talks to, which follows the other agents' work and coordinates it.

## Proposal

### Concepts

| Concept | Meaning |
| --- | --- |
| **Session** | An existing ACP `DevSession`: one conversation with one agent, its history, sandbox, and draft. Unchanged. |
| **Session state** | New, derived from events: `idle`, `working`, `waiting_on_user`, `done`, `failed`. |
| **Session registry** | New bridge component that tracks every live and stored session, its state, and a short rolling summary. |
| **Supervisor** | A session with the `supervisor` profile. Its tools act on the registry, not on files. |
| **Ticket** | Unchanged RFC-005 work package. A ticket's worker appears in the registry as a session the supervisor started. |

```mermaid
flowchart LR
    User["User in Studio"] -->|chat| Sup["Supervisor session\n(supervisor profile)"]
    Sup -->|"list / read / message / start"| Reg["Session registry\n(state + summary per session)"]
    Reg --> S1["Session A\n(working)"]
    Reg --> S2["Session B\n(waiting_on_user)"]
    Reg --> S3["Ticket worker\n(done)"]
    S1 & S2 & S3 -->|"events: turn end, approval, test result"| Reg
    Reg -->|"digest triggers"| Sup
    Sup -->|"decision cards"| User
```

### Session state machine

The registry derives state from events the bridge already emits (turn start and end, `approval.requested`, `approval.decided`, `run.failed`). Sessions do not report it themselves.

```mermaid
stateDiagram-v2
    [*] --> idle
    idle --> working: "prompt sent"
    working --> waiting_on_user: "approval requested"
    waiting_on_user --> working: "approval decided"
    working --> done: "turn ends, verify passed or none"
    working --> failed: "turn errors or verify fails"
    done --> working: "new prompt"
    failed --> working: "new prompt"
    done --> idle: "user opens session"
```

### Supervisor tools

All tools are read-only or reversible. Each one is an ordinary tool with an approval policy, so the existing approval gate applies.

| Tool | Effect | Approval |
| --- | --- | --- |
| `list_sessions` | Sessions with state, title, last activity, changed files | none |
| `read_session` | Recent turns of one session, summarized, with diff stats | none |
| `send_to_session` | Queue a prompt in a session, marked as sent by the supervisor | ask by default |
| `start_session` | New session with a goal, optionally in its own worktree | ask by default |
| `propose_decision` | Show the user a card with two to four options | none |
| `route_goal` | Hand a multi-part goal to the RFC-005 router and start its tickets | ask |

The supervisor cannot answer an approval request that belongs to another session. Only the user can.

### Proactivity

The registry raises a *digest trigger* when a session changes state to `done`, `failed`, or `waiting_on_user`. It also raises one when two sessions change the same file. The supervisor gets the trigger as a hidden turn. It may then post a short status line or a decision card, or stay silent.

The RFC-005 `AttentionBudget` limits how often the supervisor may interrupt. Triggers that come in while the budget is spent are batched into the next digest.

### Studio surface

- A **Supervisor** entry pinned at the top of the session sidebar planned in Milestone 23 phase 6.
- A state badge on every session row, with a count of sessions waiting on the user in the status bar.
- Messages the supervisor sends into a session carry a "from supervisor" label in that session's timeline.

### Decision model

The supervisor makes three kinds of decisions: where to route an instruction, when to interrupt the user, and how to split a goal. It makes them with the **LLM configured in the app**, through a separate `supervisor.model` setting that defaults to the session model.

Specialized decision models were reviewed in December 2026. None is ready for this job:

| Family | Example | Why not now |
| --- | --- | --- |
| Latent world models (JEPA) | [Value-guided JEPA planning](https://arxiv.org/abs/2601.00844) | Research prototypes on control tasks. No public API or weights for software work. |
| Trained routers | [xRouter](https://arxiv.org/html/2510.08439v1), [Uno-Orchestra](https://arxiv.org/html/2605.05007) | 7B policies trained to route single queries to models. Not trained on agent sessions or on when to interrupt a person. |
| Small orchestrators | [ParaManager](https://arxiv.org/html/2604.17009) | Plans parallel tool calls on math and QA benchmarks. No released weights found. |

So that a trained model can replace the LLM later, decisions go through one interface: `DecisionPolicy.decide(kind, context) -> Decision`. The first implementation calls the configured LLM. Every decision is logged with its context and the user's reaction (accepted, overridden, ignored). That log is the training and evaluation set for a future small router, and it lets us compare any candidate model against the LLM on our own data.

## Alternatives

| Option | Decision | Trade-off |
| --- | --- | --- |
| **A. Supervisor as an ACP session with registry tools** | Recommended | Reuses the composer, timeline, approvals, and model picker. Adds a registry and a profile. One more concurrent LLM context. |
| B. Extend the RFC-005 router with a REST chat endpoint | Rejected | Keeps the platform plane separate, as ADR-031 asks, but rebuilds chat UI, streaming, and approvals beside ACP. |
| C. No agent: a dashboard of session states only | Phase 1 of A | Cheap and useful, but has no routing or proactivity. The registry and badges ship first anyway. |
| D. Sessions message each other directly | Rejected | No single place that answers "what is going on", and unclear accountability, as in the swarm option of RFC-005. |

Option A uses ACP for a conversation, which is its purpose under ADR-031. The registry data the supervisor reads also goes out over REST for the sidebar, so the two-plane boundary still holds.

## Boundaries and safety

- **Package.** The registry is core (it describes sessions). The supervisor profile and tools go in the Super-Agent package that ADR-032 splits out ([#297](https://github.com/akoita/agent-forge/issues/297)).
- **Domain-agnostic.** Tools speak about sessions, files, and states only. `scripts/check_boundaries.py` stays green.
- **No approval by proxy.** The supervisor never answers another session's permission request and never runs commands itself.
- **Cost.** The supervisor defaults to an economy model. Summaries come from stored turns, not from replaying full transcripts.
- **Experimental.** Off by default, behind `studio.supervisor.enabled`, per ADR-032.

## Delivery plan

1. **Registry and states.** Derive session states from events. Expose `GET /sessions/state` and an event stream. Studio adds badges and the waiting count. This is useful without any supervisor.
2. **Supervisor read-only.** Profile with `list_sessions`, `read_session`, and `propose_decision`. The user can ask "what is going on" and get an answer.
3. **Routing.** Add `send_to_session` and `start_session`, with approvals.
4. **Proactivity.** Digest triggers under the attention budget, plus the same-file overlap trigger.
5. **Tickets.** `route_goal` connects the RFC-005 router, so ticket workers show up as sessions.

## Verification

- **Unit:** state derivation for every transition above, overlap detection, attention-budget batching, and refusal to answer another session's approval.
- **Integration:** two real sessions on a stand-in sandbox. One finishes and one waits on approval. The supervisor's digest names both with correct states.
- **Live UX check (Haiku tier):** a scripted three-session scenario. Measure how many session switches the user needs to answer "what is waiting on me", with and without the supervisor, and how long an approval waits before the user sees it.

## Open questions

1. Does the supervisor get its own warm sandbox, or none at all? This RFC proposes none: it only reads the registry.
2. Should `send_to_session` interrupt a running turn, or always queue? This RFC proposes queueing, as the composer does.
3. Should the supervisor's conversation persist across Studio restarts like any session? This RFC proposes yes.
