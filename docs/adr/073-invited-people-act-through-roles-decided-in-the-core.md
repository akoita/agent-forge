# ADR-073: Invited people act through roles decided in the core

- **Status:** Accepted
- **Date:** 2026-12-24
- **Deciders:** `@akoita`

## Context

The Studio bridge knew one identity: whoever holds its token can do everything, including open a shell on the host. [RFC-018](../rfcs/018-multiplayer-sessions.md) lets the owner bring other people into a session, so the bridge must know who each request comes from and what that person may do.

## Decision

1. **The owner is whoever holds the bridge token. Everyone else is a person the owner invited.** `agent_forge.people` keeps invites and people in `~/.agent-forge/people.json`, as hashes only, readable by the user alone.
2. **An invite is a single-use link.** Redeeming it creates the person and signs that browser in as them. The browser keeps a secret of its own, so it stays signed in as the same person.
3. **`authorize(person, action)` in the core is the only place that says what a role allows.** The actions are `view`, `stop`, `drive`, `terminal` and `admin`. The bridge maps each route and each ACP method to one action and asks.
4. **Anything not mapped needs `admin`.** A new route or method is closed to invited people until someone opens it.
5. **Identity comes from the sign-in, never from a message.** A session cookie carries the person; a request cannot name another one.
6. **Removing a person, or turning sharing off, takes effect on the next request.** An open connection gets no further event, is closed, and a turn its person started stops.
7. **Only the owner allows something for the rest of a session.** An invited person gets no "always" choice, and any approval they send counts once, however it is spelled.
9. **An invited person reaches only sessions of the open projects.** Every method that names a session is refused for one that works in another folder, and `session/list` leaves those out. They must open a session before sending to it.
8. **Sharing is off by default and only the user's own configuration turns it on.** A project file cannot. An invite is redeemed only over HTTPS or on the computer that runs Studio.

| Role | view | stop | drive | terminal | admin |
| --- | --- | --- | --- | --- | --- |
| owner | yes | yes | yes | yes | yes |
| collaborator | yes | yes | yes | no | no |
| viewer | yes | yes, unless `viewer_can_stop = false` | no | no | no |

```mermaid
flowchart LR
  L[Invite link] -->|POST /auth/invite| S[Session bound to a person]
  S --> M{Route or method<br/>mapped to an action?}
  M -->|no| A[admin]
  M -->|yes| X[view, stop or drive]
  A --> Z["authorize(person, action)<br/>agent_forge.people"]
  X --> Z
  Z -->|refused| F[403 or error forbidden]
  Z -->|allowed| H[Handler]
```

## Alternatives considered

| Alternative | Why not |
| --- | --- |
| One shared token per role | Nobody can be removed without changing the token for all, and records could not name who acted. |
| Accounts with an identity provider | Needs a service the self-hosted bridge does not have. A person record can later carry such an identity. |
| Check roles in each route handler | A forgotten check opens a route. A table with a closed default fails safe ([ADR-063](063-features-in-the-core-interfaces-stay-thin.md)). |

## Consequences

- An invited person can read every file of the open projects, and a collaborator can edit them directly. Share only folders you would show them.
- `/super` commands typed in a chat stay with the owner.
- A collaborator's turn runs within their ceiling ([ADR-074](074-shared-approvals-go-to-everyone-who-may-answer.md)). Only the owner changes the session's level.
- A collaborator answers and assigns items of the team queue within their ceiling (#876). Starting background threads, port forwarding, re-running a command, keys, connections and settings stay with the owner.
- The hosted service is unchanged. It keeps its own client policy.
