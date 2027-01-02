# ADR-081: An approval that waits covers one exact action, once

- **Status:** Accepted
- **Date:** 2027-01-02
- **Deciders:** `@akoita`

## Context

`on_approval` must answer while the program runs. When the person who decides is away, the app keeps a process open or refuses the action ([#1036](https://github.com/akoita/agent-forge/issues/1036)). Saving the question and taking the answer later opens new risks: the action can change in between, an answer can be replayed, and a crash can repeat an action.

Two published sources set the rules:

- The [OWASP AI Agent Security Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/AI_Agent_Security_Cheat_Sheet.html): bind an approval to the tool, target and exact parameters, make it short-lived and single-use, consume it just before execution, and fail closed.
- The [OpenAI Agents SDK guide to human in the loop](https://openai.github.io/openai-agents-python/human_in_the_loop/): saved state is not authenticated, each decision must match a stored pending item and be consumed atomically, and an approval does not give exactly-once execution.

## Decision

1. **The run pauses; the process does not wait.** The loop stops at the call, leaves it unanswered in the history and saves the question beside the run. Resuming uses the existing path for unanswered calls.
2. **The logic is in the core** (`agent_forge/agent/waiting_approvals.py`). `WaitingGate` is an `ApprovalGate` whose person answers later. The SDK adds only its scratch folder and result type (`agent_forge/sdk_waiting.py`).
3. **An answer names a digest.** SHA-256 over the run, folder, call, a random value, the tool and its definition, the final arguments, the kinds of action and the reason. It is computed again from the call about to run. A difference is a new question.
4. **An answer replaces only the person.** On resume the call passes hooks, private-detail screening and the policy again. The agent's current rules apply, not saved ones.
5. **Used before the action runs.** A marker file created exclusively is flushed to disk first. If the program then dies before a result is saved, the action is not repeated and the agent is told that its outcome is unknown.
6. **A yes expires**, after 24 hours by default. A no does not.
7. **Only the run's own calls wait.** A call in a subagent or a Code Mode script is refused as if nobody could answer.
8. **One program at a time** works on a run, held with a lock that the system frees after a crash.

## Alternatives

- **Hand the saved state to the app**, as some SDKs do. The app would have to protect it from changes. The run folder already holds the same data privately.
- **Let an approval cover similar later calls.** That is a standing permission, and nobody sees the later actions.
- **Repeat the action after a crash.** It can pay twice. Asking the agent to check is slower and safe.

## Consequences

- An app can send the question by mail or chat and continue the run from another process that shares the run folder.
- `answered_by` is a record. The app must authenticate the person.
- Someone who can write to the run folder can change the run, as before.
- The digest covers the call, not the state it acts on, such as the commits a push will send.
- Runs with a verify command, sessions and the hosted service cannot wait yet.
- A resumed run now keeps its refusal counts and detailed token counts, and a run paused for approval keeps its cost.
