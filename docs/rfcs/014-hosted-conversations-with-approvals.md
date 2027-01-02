# RFC 014 — Hosted Conversations with Approvals

**Status:** Accepted, step 1 built · 2026-12-23. The conversation service, its routes, the security rules and the Python client are merged ([#824](https://github.com/akoita/agent-forge/pull/824)). Step 2 is not built: clients poll, and a turn has no event stream and no check command.
**Related:** [ADR-063](../adr/063-features-in-the-core-interfaces-stay-thin.md) (thin interfaces), [RFC-008](008-sandbox-permissions-for-coding-sessions.md) (access levels), [threat model](../security/threat-model.md)

**Reader:** a contributor who builds or reviews the hosted REST API.

**Recommendation:** add `/v1/conversations` to the hosted service. Each turn runs through the same core path as a hosted run, with the session, sandbox and approval gate that Studio uses. An approval can allow a listed action. It can never widen the sandbox.

## Problem

`POST /v1/runs` runs one task and ends. A client cannot follow up in the same folder, and nobody can be asked: a run has no approval step at all. Studio and the terminal have both.

## Proposal

```mermaid
sequenceDiagram
  participant C as Client app
  participant S as Hosted service
  participant A as Agent in its sandbox
  C->>S: POST /v1/conversations (source, access level)
  C->>S: POST .../turns (message)
  S->>A: run the turn
  A->>S: wants to run a destructive command
  S-->>C: pending approval (full action, digest, expiry)
  C->>S: POST .../approvals/{id} (allow or deny, digest)
  S->>A: continue, or refuse
  C->>S: GET .../turns/1 (reply), .../receipt, .../diff
```

### Routes

| Route | Purpose |
| --- | --- |
| `POST /v1/conversations` | Fetch the source into a private folder and create the conversation |
| `GET /v1/conversations/{id}` | Status, turns, spend and pending approvals |
| `POST .../turns` | Send a message. `409` while a turn runs |
| `POST .../turns/{n}/cancel` | Stop a turn |
| `GET .../turns/{n}/receipt` | What the turn changed, ran and cost |
| `POST .../approvals/{approval_id}` | Allow or deny one pending action |
| `GET .../diff` | The folder's changes since the start, as a patch |
| `DELETE /v1/conversations/{id}` | End it and delete its folder and history |

Clients poll in this version. Event streaming per turn can follow, on the stream that runs already have.

### What the core provides

| Need | Existing core part |
| --- | --- |
| One turn in a continuing conversation | `run_agent_task` with a `DevSession` and a warm sandbox |
| Access levels and remembered rules | `agent/access.py` (`access_gate`) |
| Receipt | `run_receipt` |

The service adds only what belongs to it: routes, ownership, limits, and an `ask` function that waits for an HTTP answer.

## Security rules

These follow OWASP's guidance for [AI agents](https://cheatsheetseries.owasp.org/cheatsheets/AI_Agent_Security_Cheat_Sheet.html) and [transaction authorization](https://cheatsheetseries.owasp.org/cheatsheets/Transaction_Authorization_Cheat_Sheet.html).

| Rule | How it is enforced |
| --- | --- |
| Off by default | A client needs `allow_conversations = true` in `clients.toml`. Without API-key authentication, the routes answer `403` |
| A client sees only its own | The owner comes from the API key, never from the request. Another client's conversation answers `404` |
| Only the conversation's own folder | A client can allow deleting files, discarding git changes and, at `review`, each step. The network, pushes and writes into git or editor folders are refused without asking |
| The person sees the exact action | The pending approval holds the tool, its complete arguments and the rule that matched |
| An answer covers only that action | The answer must repeat the SHA-256 digest of the action. A wrong digest changes nothing and answers `409` |
| Single use, with an expiry | An answer is consumed once. After `approval_timeout_seconds` (default 900) the action is refused |
| Nobody answers | Refused: on timeout, cancel, delete and service restart |
| The sandbox never widens | The operator's `sandbox` settings alone decide the network |
| No standing permission | "Always allow" is not offered over REST |
| Levels are limited | `review` and `boundary` only. `auto` and `full` answer without a person, so they are refused |
| The operator's own setup stays private | No connections, no hooks, and no tool that pushes or opens pull requests with the operator's git account |
| Everything is recorded | Each request and answer goes to the service's event log, with the digest and not the arguments |

**What this does not solve:** the service trusts the client app to show the action to a person. An app that answers by itself holds the same key. The log shows how fast each answer came.

## Limits

| Limit | Default |
| --- | --- |
| Open conversations per client (`max_conversations`) | 3 |
| Turns count as runs, also after a conversation is deleted, in `max_active_runs` and `max_runs_per_day` | as configured |
| Cost and time per turn | `agent.max_cost_usd`, `agent.max_duration_seconds` |
| Idle time before the sandbox stops (`conversation_idle_seconds`) | 1,800 seconds. The folder and the history stay |

After a restart, a turn that was running is marked `interrupted` and keeps its finished steps ([ADR-071](../adr/071-a-killed-turn-keeps-its-finished-steps.md)). The conversation continues with the next message.

## Alternatives

| Option | For | Against |
| --- | --- | --- |
| **Conversations next to runs** (recommended) | Runs stay simple and unchanged | One more resource |
| Add follow-ups and approvals to `/v1/runs` | No new resource | A run is retried on another worker after a crash; a half-answered approval cannot be |
| Expose Studio's WebSocket protocol | No new API | Made for one trusted person on their own computer, not for clients with policies |

## Delivery

1. The conversation service, its routes, the Python client and tests with a scripted model.
2. Later, if used: event streaming per turn, and a check command per turn.

To roll back, remove `allow_conversations` from `clients.toml`, or revert the change. Runs are not affected.
