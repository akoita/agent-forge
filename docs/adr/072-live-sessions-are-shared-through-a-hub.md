# ADR-072: Live sessions are shared through a hub in the core

- **Status:** Accepted
- **Date:** 2026-12-24
- **Deciders:** `@akoita`

## Context

Every connection to the Studio bridge built its own copy of a session. A second window on the same session showed a replay and then went stale, two prompts could race, and a turn ended when the window that sent it closed. [RFC-018](../rfcs/018-multiplayer-sessions.md) needs several people on one session, so the session must exist once.

## Decision

1. **One live session per bridge.** `SessionHub` in `agent_forge.orchestration` holds each open session's state once. Every connection reads and changes that copy.
2. **The hub numbers every session event** and sends it to every connection that follows the session, in that order. On the wire the number is `_meta.agentForge.seq` of `session/update`, `_agentforge/usage` and `_agentforge/session/turn`.
3. **Input is serialized, not merged.** A prompt while a turn runs is refused with the error code `busy`. There is no CRDT: a session is a log with one writer at a time.
4. **A turn belongs to the session, not to a connection.** It goes on while anyone follows the session, and stops when the last follower leaves. A permission request goes to the driver; when nobody drives and the connection that sent the prompt is gone, the request is refused at once.
5. **A late or returning connection catches up from a bounded log** (5,000 events per session). `session/load` sends the running turn from its start, or only the missed events when the client names the stream's `epoch` and its last `seq`. When the log no longer covers them, the bridge replays the stored session.
6. **One connection drives.** The first to open a session does. Only its prompts are taken; another one's are refused with `not_driver`. Any connection takes over with `_agentforge/session/take_over`: a running turn goes on, and a waiting permission request is sent again to the new driver. When the driver leaves, nobody drives until a connection takes over or sends the next prompt. Every change goes to all connections as `_agentforge/session/presence`.
7. **The hub knows no protocol.** The ACP server says which messages are session events and where the number goes.

```mermaid
flowchart LR
  A[Connection A] -->|prompt| H[SessionHub<br/>one state, seq, log]
  B[Connection B] -->|prompt: busy| H
  H -->|event n| A
  H -->|event n| B
  C[Connection C, late] -->|session/load| H
  H -->|turn so far, then event n| C
```

## Alternatives considered

| Alternative | Why not |
| --- | --- |
| A CRDT document per session | Nothing is edited concurrently; merge rules and a dependency for no gain. |
| Keep one copy per connection and sync through the session store | The store is written at turn boundaries; a running turn would stay invisible. |
| Put the hub in `agent_forge.acp` | The hosted service's conversations will need the same ordering ([ADR-063](063-features-in-the-core-interfaces-stay-thin.md)). |

## Consequences

- A second window, or a teammate with access to the bridge, sees a session live. Closing the window that sent a prompt no longer stops the turn while another one watches.
- Identity, roles and per-person limits are not part of this decision; they follow in #875. A participant is a connection, not yet a person. Until then, every connection has the bridge owner's rights, as before.
- A slow connection delays the others, because events are sent in order. A per-connection queue can replace this if it shows.
- A turn longer than the log loses its oldest events for late joiners until the turn is stored.
- `ACPServer` over `stdio` keeps a private hub and behaves as before.
