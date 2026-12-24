# RFC 006 — Super-Agent as a Session Supervisor

**Status:** Accepted · 2026-12-01 (first slice implemented: supervisor chat over worker threads, see [Implementation status](#implementation-status))
**Related:** [RFC-005](005-super-agent-project-orchestration.md), [ADR-030](../adr/030-full-acp-conformance-and-remote-transport.md), [ADR-031](../adr/031-multi-agent-cloud-platform-and-super-agent.md), [ADR-032](../adr/032-evidence-gated-orchestration-and-core-package-boundary.md), Milestone 23 epic [#322](https://github.com/akoita/agent-forge/issues/322) (phase 6, many agents), [RFC-007](007-agent-swarms.md) (swarms of worker threads)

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

The supervisor's work splits into two kinds of thinking. Most of it is fast, one-shot judgment: pick one of a few options, score urgency, answer yes or no. The rest is open-ended: split a goal, summarize a session, write a message. A different model serves each kind best.

**Decision models** ("System One" models) fit the first kind. They take text plus typed questions and return a typed answer with calibrated probabilities, in one round trip, and they generate no text. Examples on OpenRouter's [decision rankings](https://openrouter.ai/rankings/decisions) (week of 2026-11-23): TypeSafe Jev 1.13 and 1.14, Perplexity Decider, Liquid d1, GPT-6 Luna Decisions, Gemini Decision 1. They are called through `POST /api/alpha/decisions` with `choice`, `score`, and yes/no (`noul`) question types ([Jev guide](https://openrouter.ai/blog/insights/what-is-jev/)). Jev 1.14 costs about $0.04 per million input tokens and nothing for output.

| Supervisor decision | Question type | Model |
| --- | --- | --- |
| Which session should get this instruction? | `choice` among session titles and summaries | decision model |
| Does this event deserve an interruption now? | yes/no | decision model |
| How urgent is this session for the user? | `score` on described levels | decision model |
| Is this outgoing message safe to send without asking? | yes/no against the approval policy text | decision model |
| Split a goal into sessions or tickets | multi-step plan | configured LLM |
| Summarize a session, write a digest or a message | text generation | configured LLM |
| Talk with the user | conversation and tools | configured LLM |

Decisions go through one interface, `DecisionPolicy.decide(question, state) -> Decision`, where `Decision` holds the answer and its probabilities. Two implementations ship:

1. **Decision-model policy.** Uses `supervisor.decision_model` (default `typesafe/jev-1.14`) through the existing `openrouter` provider and `OPENROUTER_API_KEY`.
2. **LLM policy.** Asks the configured supervisor LLM the same typed question with structured output. It is the fallback when no decision model is configured, when the call fails, or when confidence is below `supervisor.decision_min_confidence`.

**Status:** the interface and both policies ship in `agent_forge/orchestration/decisions.py` ([#395](https://github.com/akoita/agent-forge/issues/395)), with a fallback policy that chains them. The best-of-N swarm judge is the first user. The supervisor decisions in the table above do not use it yet.

Every decision is logged with its inputs, answer, probabilities, which policy answered, and the user's reaction (accepted, overridden, ignored). The log is our own benchmark: it compares decision models with the LLM on real supervisor work, and it picks the default from measured accuracy, cost, and latency.

Latent world models (JEPA) and trained routers such as [xRouter](https://arxiv.org/html/2510.08439v1) were also reviewed. They are research prototypes or route single queries between LLMs, so they are not candidates today.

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

## Implementation status

The first slice ships the supervisor as a Studio chat over **worker threads**, not over interactive sessions. The maintainer chose isolated threads: each thread is one ticket that a worker runs in its own git worktree, then the check runs and a ready thread merges into the user's branch. The maintainer later chose automatic merging, on by default: asking for work on the code base means asking for it there. A setting turns it off, and the thread keeps its diff after the merge.

| RFC piece | Shipped as |
| --- | --- |
| Supervisor session | ACP session with `_meta.agentForge.role: "supervisor"`. It has only thread tools and no sandbox, and persists like any session. |
| `start_session`, `send_to_session` | `start_thread`, `message_thread`. Messages to a running thread queue until its attempt ends (open question 2). |
| `list_sessions`, `read_session` | `list_threads`, `read_thread`, `wait_for_threads`. |
| Session states | Thread status: `queued`, `running`, `checking`, `ready`, `needs_you`, `conflict`, `merged`, `cancelled`, `failed`. |
| Never approves for the user | The supervisor cannot let a thread that waits for approval run. Merging needs no approval: ready threads merge on their own unless the user turned that off. |
| Proactivity, overlap trigger | Not built yet. |

User guide: [Super-Agent in Studio](../features/super-agent-and-systems.md#use-it-in-studio). Code: `agent_forge/super_agent/supervisor.py` and `agent_forge/super_agent/super_threads.py`.

## Open questions

1. Does the supervisor get its own warm sandbox, or none at all? This RFC proposes none: it only reads the registry.
2. Should `send_to_session` interrupt a running turn, or always queue? This RFC proposes queueing, as the composer does.
3. Should the supervisor's conversation persist across Studio restarts like any session? This RFC proposes yes.
