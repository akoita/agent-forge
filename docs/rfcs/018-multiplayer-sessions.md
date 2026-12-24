# RFC 018 — Multiplayer Sessions: One Session, One Queue, Several People

**Status:** Draft · 2026-12-24 · Milestone [45](https://github.com/akoita/agent-forge/milestone/45), Epic [#872](https://github.com/akoita/agent-forge/issues/872)
**Related:** [RFC-008](008-sandbox-permissions-for-coding-sessions.md) (access levels), [RFC-014](014-hosted-conversations-with-approvals.md) (approvals bound to a digest), RFC-015 (Software Factory v2, [PR 825](https://github.com/akoita/agent-forge/pull/825)), [#842](https://github.com/akoita/agent-forge/issues/842) (one queue per person), [#849](https://github.com/akoita/agent-forge/issues/849) (signed evidence), [ADR-063](../adr/063-features-in-the-core-interfaces-stay-thin.md) (thin interfaces), [threat model](../security/threat-model.md)

**Reader:** the maintainer deciding whether to build Milestone 45, and the contributor who builds it.

**Recommendation:** add a **session hub** to the core. It owns each live session once per bridge, gives every event a server sequence number, and lets several signed-in people attach to the same session. Exactly one person drives at a time; anyone with the right role can take over or stop. Each pending approval goes to the people whose role and access ceiling cover it, and is recorded with who answered. The team queue is #842's per-person queue, with identity from sign-in instead of a setting, and with assignment.

Build it on the Studio bridge first. The hosted service's conversations ([RFC-014](014-hosted-conversations-with-approvals.md)) can add participants later from the same core.

## Problem

| Today | Effect |
| --- | --- |
| Each `/ws/acp` connection creates its own `ACPServer`, with its own `_sessions` ([`ws_transport.py`](../../agent_forge/acp/ws_transport.py)) | A second tab or person that loads a session gets a replay, then a stale copy. Its prompts race the first connection's |
| A permission request goes to the connection that started the turn | If that person is away, the request times out and is refused, though a teammate is watching |
| The bridge knows one bearer token and browser cookies, not people | Sharing access means sharing the owner's token: everyone is the owner, and the log cannot say who approved what |
| The queue from #842 takes `super_agent.person` from configuration | Anyone can claim any name, so the queue cannot be trusted for who may clear an item |
| Approvals are not tied to a person in the run report | Signed evidence (#849) can link approvals to a run, but not to the person who gave them |

## Goals and non-goals

| Goals | Non-goals |
| --- | --- |
| Two or more people see the same session, live, in the same order | Editing the same file together in real time (a CRDT editor) |
| One driver at a time, explicit take-over, stop by any participant | Chat, voice or video between people |
| Roles and a per-person access ceiling, enforced in the core | Multi-tenant hosting for untrusted teams ([threat model](../security/threat-model.md), TM-01 stays) |
| Approvals routed to the right people, recorded with identity | Notifications by email or chat (a later connector) |
| A team view of the queue, with assignment | A new sandbox per person: the session keeps one sandbox |

## Proposal

```mermaid
flowchart LR
  subgraph Bridge["Studio bridge (one process)"]
    direction TB
    Auth[Sign-in<br/>invite → person id] --> Hub
    Hub[Session hub<br/>one live session, seq log,<br/>driver, participants] --> Gate[Access gate<br/>per-person ceiling,<br/>approval routing]
    Gate --> Run[Turn runner<br/>DevSession + sandbox]
    Hub --> Queue[Team queue<br/>person_queue + assignment]
  end
  A[Ana · owner] <-->|WebSocket| Hub
  B[Ben · collaborator] <-->|WebSocket| Hub
  C[Cy · viewer] <-->|WebSocket| Hub
```

### 1. Shared state with server-ordered events (#873)

- **One live session per bridge.** A core `SessionHub` holds each open session once. An `ACPServer` connection attaches to the hub's session instead of building its own. The running turn, its event forwarder and its pending approvals belong to the hub, not to a connection.
- **One ordered log.** Every update gets a per-session sequence number, the same pattern as `RunEventStream`'s monotonic offsets ([`event_stream.py`](../../agent_forge/orchestration/event_stream.py)). A client that reconnects sends its last `seq` and gets what it missed, or a full replay when that is gone.
- **Input is serialized, not merged.** Prompts, cancels, take-overs and answers go through the hub in arrival order. A prompt while a turn runs is refused with `busy`, as `POST .../turns` answers `409` in RFC-014.
- **Why no CRDT:** the session is an append-only log of turns with one writer at a time. Ordering it on the server gives every client the same state without merge rules.

The ACP wire format gains two fields only: `seq` on `session/update`, and `participants` on load. A client that ignores them works as today, alone.

### 2. Presence, take-over and stop (#874)

```mermaid
stateDiagram-v2
  [*] --> Idle
  Idle --> Running: driver sends a prompt
  Running --> Waiting: the gate asks
  Waiting --> Running: an allowed person answers
  Running --> Idle: turn ends
  Running --> Idle: any participant stops
  Waiting --> Idle: any participant stops, or timeout refuses
  Idle --> Idle: a collaborator takes over (driver changes)
  Running --> Running: a collaborator takes over (turn continues)
```

| Action | Who | Effect |
| --- | --- | --- |
| See presence | Everyone | Each participant's name, role, number of open tabs, last activity, and who drives |
| Send a prompt | The driver only | Others get `not_driver` and a take-over button |
| Take over | Owner, collaborator | The driver changes at once; the old driver is told. A running turn continues; its next approvals use the new driver's ceiling |
| Stop | Every participant (see question 3) | Cancels the turn as `session/cancel` does today, logged with the person |

The first person to open a session drives. When the driver leaves, the session stays idle with no driver until someone takes over; it never picks one silently.

### 3. Roles, per-person ceilings and approvals (#875)

**Roles.** `owner` (the person who shared the session), `collaborator` and `viewer`. A viewer reads the log, presence and diffs. A viewer cannot prompt, answer, write files, open a terminal, forward ports or change settings.

**Ceilings.** Each participant has an access ceiling, one of RFC-008's levels. A turn runs at the lower of the session's level and the driver's ceiling. The sandbox never widens: the operator's `sandbox` settings alone decide the network, as in RFC-014.

**Approval routing.** When the gate asks, the hub sends the request to every collaborator and owner whose ceiling covers the request's category. The first valid answer wins.

| Rule | How it is enforced |
| --- | --- |
| An answer covers only that action | It repeats the action's SHA-256 digest; a wrong digest changes nothing (RFC-014) |
| Single use, with an expiry | Consumed once; refused after `permission_timeout_seconds` |
| The right person | The answer's person id comes from sign-in, never from the message. Out-of-ceiling answers are refused |
| Two-person categories | A category in `multiplayer.two_person` needs two different people; the driver who sent the prompt cannot be one of them |
| Standing permission | "Always allow" in a shared session is owner-only (see question 5). Each remembered rule records who added it |
| Everything is recorded | Each request and answer, with person, role, digest and time, goes in the session log and the turn receipt |

**Where it is enforced.** Every Studio route maps to one core action (`prompt`, `answer`, `write_file`, `terminal`, `forward_port`, `settings`). The core function `authorize(person, action, session)` decides; the bridge only calls it ([ADR-063](../adr/063-features-in-the-core-interfaces-stay-thin.md)). The terminal WebSocket is owner-only in a shared session, because it is a shell on the host.

**Evidence.** The run receipt lists approvals with person ids. Milestone 41's signed run report carries them, so `verify-evidence` can show who approved each action.

### 4. Shared team queue (#876)

The team queue is the `person_queue` view from #842, with three changes:

| Change | Detail |
| --- | --- |
| Identity from sign-in | The person is the signed-in participant. `super_agent.person` stays for the single-user terminal |
| Assignment | Any collaborator can set or change an item's owners. The change is an event in the ledger, with who made it |
| Clearing | A person can answer an item only when their role allows it and, for an approval, their ceiling covers it |

Pending approvals from shared sessions appear as queue items, so a teammate who is not in the session sees them. Answering from the queue goes through the same digest check.

### 5. Sign-in for people

The owner creates an invite: `agent-forge share --role collaborator --ceiling boundary --name ben --expires 7d`, or the same from Studio. The invite is a single-use link. Redeeming it creates a person record on this bridge, stored hashed, and a browser session bound to that person.

| Rule | Detail |
| --- | --- |
| Off by default | `multiplayer.enabled = false`. With it off, the bridge behaves as today |
| Reachable only safely | A non-loopback bind already needs `AGENT_FORGE_ACP_TOKEN` (TM-04). Multiplayer also needs TLS, direct or from a proxy |
| Revocable | The owner can remove a person; their sessions end and their pending answers are refused |
| Names match the queue | The person's name may be a GitHub login, so issue assignees from #840 match without a mapping |

## Alternatives

| Option | For | Against |
| --- | --- | --- |
| **Session hub in the core, on the bridge first** (recommended) | Fixes the stale-second-tab bug for one person too; the hosted service reuses it | The bridge must handle remote people safely |
| A CRDT document (Yjs, Automerge) per session | Offline edits merge | The session is a log with one writer; merge rules add nothing and cost a dependency |
| Hosted conversations only (RFC-014 plus participants) | API keys and limits exist there | Polling, no Studio; a team must run the hosted service |
| Share the owner's token (today's workaround) | No work | No identity, no roles, approvals cannot be attributed |

## Delivery

One pull request per issue, in order. Each can be reverted alone.

1. **#873** `SessionHub`, per-session `seq`, resume after reconnect. Two scripted clients converge after concurrent prompts.
2. **#874** Presence, driver, take-over, stop by any participant. End-to-end test with two clients.
3. **#875** Person records and invites, roles, ceilings, approval routing, two-person categories, approvals in the receipt. A viewer cannot run a command; a collaborator's approval is recorded with identity.
4. **#876** Team queue: identity from sign-in, assignment, clearing by role. Studio's **Needs you** shows **Team**.

Interfaces: Studio and the desktop app get all four. The terminal gets `agent-forge share` and `agent-forge super inbox --team`. The hosted service is not changed in this milestone.

To roll back, set `multiplayer.enabled = false`. Sessions keep working for one person.

## Verification

- **End-to-end test (close criterion):** two signed-in people complete a scripted ticket. One drives; the other approves a two-person category with the driver; the receipt names both.
- **Security tests:** a viewer's prompt, answer, file write and terminal are refused; a forged person id in a message is ignored; a revoked person's pending answer is refused; a wrong digest changes nothing.
- **Trial for the stop rule:** two people take the same five tickets as one person did, on this repository. Compare time to a merged change and time spent waiting on approvals. Stop if two people show no gain.

## Risks

| Risk | Answer |
| --- | --- |
| The bridge was built for one trusted person on their own computer | Off by default; TLS required; every route goes through `authorize`; the terminal stays owner-only |
| A participant stops turns to disrupt | Every stop is logged with the person; the owner can remove them or limit stop to collaborators |
| Two people answer the same approval | First valid answer wins; the second gets `already_answered` |
| `ACPServer` grows past the module-size limit | The hub and `authorize` live in new core modules; `check_module_size.py` still applies |

## Open questions

Each has a recommendation; the maintainer decides.

1. **Where does multiplayer run first?** *Recommended:* the Studio bridge, run on a shared machine behind TLS. The hosted service follows from the same core if teams ask.
2. **How do people sign in?** *Recommended:* single-use invite links in this milestone. Sign-in with GitHub can come later, behind the same person record.
3. **Can a viewer stop a turn?** *Recommended:* yes. Stopping is the safe action, and the log names who did it. The owner can turn it off per session.
4. **What happens to a running turn on take-over?** *Recommended:* it continues. The new driver's ceiling applies to its next approvals, and either person can stop it.
5. **Who can say "always allow" in a shared session?** *Recommended:* the owner only. Collaborators answer one action at a time.
6. **Which categories need two people by default?** *Recommended:* none. The owner lists them in `multiplayer.two_person`; the end-to-end test uses one.
7. **Should a non-driver's prompt wait as a suggestion?** *Recommended:* no, in this milestone. It is refused with a take-over button. A suggestion box can follow if the trial asks for it.
8. **Who runs the stop-rule trial?** It needs a second person. *Recommended:* one outside contributor for a one-hour trial. If none can join by the end of the milestone, record the stop rule as not evaluated and keep `multiplayer.enabled` off by default.
