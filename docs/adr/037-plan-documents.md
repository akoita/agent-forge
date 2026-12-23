# ADR-037: Plan Documents with Step Comments and Checks

- **Status:** Accepted
- **Date:** 2026-12-07
- **Issues:** [#346](https://github.com/akoita/agent-forge/issues/346) · Epic [#322](https://github.com/akoita/agent-forge/issues/322)
- **Deciders:** `@akoita`
- **Builds on:** [ADR-034](034-checkpoints-rewind-and-staged-mode.md) (turn receipts are evidence), [ADR-036](036-worktree-sessions.md) (session state lives in the session file)

## Context

ACP `plan` updates are a status list the client can only show. The user cannot fix a wrong step before the agent runs it, and a step marked `completed` says nothing about whether it works. Studio's thesis is proof over chatter: a turn should show evidence, not claims.

## Decision

1. **The plan is a session document.** It lives in the session file under `metadata.plan`: steps with an id, title, check command, status and comments, plus `revision` and `agentRevision`.
2. **The agent writes it with a core tool.** `update_plan` (`agent_forge/tools/update_plan.py`) takes the whole step list. It is read-only, so Plan mode and Ask mode allow it. Each interface binds it to the session (terminal chat too, since 2026-12-23). The ACP bridge also sends the document to the client in the `plan` update's `_meta.agentForge.plan`; plain ACP clients still read `entries`.
3. **Plan mode is a session mode.** Mode `plan` denies every mutating tool call, like Ask, and adds plan-mode rules to the turn's task. The gate fails closed: a tool runs only if it is marked read-only, so shell commands are refused too (`ApprovalGate(read_only=True)`, since 2026-12-23; before, only calls that needed approval were denied).
4. **Comments reach the agent before the step runs.** A comment is delivered once: in the `update_plan` result that marks its step `in_progress`, or at the start of the next turn. User edits made after the agent last saw the plan go with the next turn. The transcript keeps the prompt the user typed.
5. **A check is proven by the journal only.** At the end of a turn the bridge marks each step's check `met` when the same command ran and exited 0: alone, last in a `&&` or `;` chain, or first in an `&&` chain during the turn, `failed` when it ran and failed, and `not_run` otherwise. A completed step whose check has not passed is flagged `unproven`. The bridge never runs a check by itself, so checks add no execution and no new approval path.

```mermaid
sequenceDiagram
    participant U as User (Studio)
    participant B as Bridge
    participant A as Agent
    A->>B: update_plan(steps)
    B-->>U: plan update (document)
    U->>B: _agentforge/plan/comment {stepId, text}
    A->>B: update_plan(step in_progress)
    B-->>A: result with the user's comments
    A->>B: run_shell(check)
    B-->>U: turn receipt with plan checks (met / failed / not run)
```

## Consequences

- A user can steer a step mid-turn without stopping the turn.
- The receipt states which steps are proven; a model that claims "done" without running its check is visible.
- A check is matched by command text, so a check written differently from the command the agent ran counts as not run. The agent is told to run the check as written.
- Plans are per session. Super-Agent tickets keep their own plan updates.
