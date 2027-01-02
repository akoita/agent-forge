# ADR-082: Agents suggest notes, and the user keeps them

- **Status:** Accepted
- **Date:** 2027-01-02
- **Deciders:** `@akoita`
- **Extends:** [ADR-029](029-deterministic-repo-memory.md)

## Context

Only a person could add a note to a project's memory, and only new Agent chats read the notes. Asking the agent to "remember this" had no lasting effect. Every later chat follows the notes, so text that reaches them without a reader could steer work long after the chat that wrote it.

## Decision

1. **An agent suggests, a person decides.** The `suggest_note` tool records one short note. It needs no approval and never stops the turn. Later chats read the note only after the user keeps it.
2. **Suggestions wait outside the project,** in `~/.agent-forge/suggested-notes/`. No sandbox mounts that folder and no agent reads it back.
3. **The person sees what matters for the answer:** the full text, its source, the note it replaces, and a warning when the chat had read text from outside the project.
4. **What was shown is what is saved.** A waiting note never changes: one that differs in anything is a new suggestion with its own id. **Keep** is refused when the note it replaces has changed since. Characters that a screen does not show are removed.
5. **Few and short.** A note has at most 400 characters and 20 can wait. Notes that look like a secret are refused. A dismissed note is not suggested again.
6. **A file tool that writes the memory file asks first,** because a direct write would skip the decision.
7. **Every agent of a project reads the same notes:** the Agent, the Super-Agent, its threads and the terminal chat. They come from the user's own folder, also when the work happens in a copy. Each turn of an open chat reads them again.
8. **When the notes exceed the budget, the oldest are left out.**

Threads and one-shot runs read the notes but do not suggest any: nobody watches them as they work.

```mermaid
flowchart LR
    A[Agent or Super-Agent] -->|suggest_note| W[Waiting, outside the project]
    W -->|Keep| M[.agent-forge/memory.md]
    W -->|Dismiss| X[Not suggested again]
    P[You, by hand] --> M
    M --> R[Every agent's next turn]
```

## Alternatives

- **Save without asking:** less work for the user, but an agent's mistake or a web page's text would reach every later chat.
- **An approval card:** it would stop the turn for something that can wait.
- **Summaries or a vector index:** deferred, as in ADR-029. The notes fit the prompt.

## Consequences

- A change to the notes changes the system prompt once, so the next turn rebuilds the provider's prompt cache.
- Whether notes improve results on real tasks is not measured.
- Hosted runs have no suggestions, because nobody could answer them.
