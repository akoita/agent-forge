# ADR-077: A shared session's approval goes to everyone who may answer it

- **Status:** Accepted
- **Date:** 2026-12-24
- **Deciders:** `@akoita`

## Context

With [invited people](076-invited-people-act-through-roles-decided-in-the-core.md) in a session, an approval sent only to the driver stalls when the driver is away, and nothing says who approved an action. [RFC-018](../rfcs/018-multiplayer-sessions.md) asks for per-person ceilings, routing, two-person categories and a record. It left open what "a ceiling covers a category" means.

## Decision

1. **A turn runs at the lowest of the session's access level, the driver's ceiling and the ceiling of whoever sent the prompt.** The owner has no ceiling. A gate that would allow everything asks instead when the driver's ceiling is below `full`.
2. **A ceiling of `review` covers steps that stay inside the workspace:** the per-step approval and changes a checkpoint can undo. `boundary`, `auto` and `full` cover every category. A category added later is outside until someone lists it.
3. **A request goes to every present owner and collaborator whose ceiling covers it.** The first valid answer settles it. Everyone who got the request is told, so their card closes.
4. **An answer names the action.** The request carries the SHA-256 of the tool, its arguments and the category. An invited person's answer must repeat it. The owner's may omit it, so editors that speak plain ACP keep working.
5. **Who answered comes from the sign-in of the connection the answer arrived on,** never from the message.
6. **A category in `multiplayer.two_person` needs two different people,** neither the one whose prompt led to it. One refusal settles it. With fewer than two such people present, it is refused at once. Two approvals never add up to a standing permission. Such a category is asked every time: no level rule, no `auto` mode and no remembered answer allows it.
7. **Every answer is recorded,** also the ignored ones, with person, role, category, digest and time. The turn's result carries the list.
8. **The rules live in `agent_forge.shared_approvals`.** It sends nothing. The ACP server delivers requests and feeds answers in ([ADR-063](063-features-in-the-core-interfaces-stay-thin.md)).

```mermaid
sequenceDiagram
  participant G as Access gate
  participant R as ApprovalRound (core)
  participant A as Owner
  participant B as Collaborator, boundary
  participant C as Collaborator, review
  G->>R: request (git_push), digest d
  R-->>A: asked
  R-->>B: asked
  Note over C: not asked: review does not cover git_push
  B->>R: approve, digest d
  R->>G: approved
  R-->>A: settled, card closes
```

## Alternatives considered

| Alternative | Why not |
| --- | --- |
| Ask only the driver | A request waits on one person, and a two-person rule is impossible. |
| Let each ceiling list its categories in config | More to get wrong. Two tiers match what the levels mean today. |
| Require the digest from every client | Breaks editors that speak plain ACP as the owner. |
| Count the prompter in a two-person rule | One person could then ask and half-approve their own request. |

## Consequences

- An owner with two windows sees each approval in both. This replaces "the approval moves with the seat" from [ADR-075](075-live-sessions-are-shared-through-a-hub.md), decision 6.
- A person who joins after a request went out does not get it. The team queue (#876) will list it.
- A running turn keeps the approval mode it started with. A take-over changes the ceiling used for the requests that follow.
- The signed run report (#850) does not carry the records yet.
