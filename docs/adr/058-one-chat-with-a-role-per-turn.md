# ADR-058: The Agent and the Super-Agent share one chat, with a role per turn

- **Status:** Accepted
- **Date:** 2026-12-22
- **Deciders:** `@akoita`
- **Amends:** the separate supervisor chat of [RFC-006](../rfcs/006-super-agent-session-supervisor.md)

## Context

Studio has two chats that look alike, with separate histories and prompt boxes. Switching replaces the conversation, and neither agent knows what the other did. [RFC-011](../rfcs/011-one-chat-agent-and-super-agent.md) compares four ways out.

## Decision

1. **One conversation holds both agents.** Each prompt says who takes it, in `_meta.agentForge.role`: `agent` or `supervisor`. Without it, the session's own role applies, so other ACP clients keep working.
2. **Limits follow the turn's role.** Tools, sandbox, approval mode and saved "always allow" answers come from the agent that acts. A Super-Agent turn has no sandbox and no file or shell tools.
3. **Landing asks each time in a shared chat.** Once the Agent has taken a turn, a Super-Agent turn needs your answer to merge, apply, pull, commit, open a pull request or change what happens to finished threads. No access level or saved answer skips it.
4. **Unknown roles are refused** with an invalid-params error, never mapped to a default.

```mermaid
flowchart TD
  P[Prompt] --> R{Role of this turn}
  R -->|agent| A[Folder sandbox, session access level]
  R -->|supervisor| S[Thread tools only, no sandbox]
  S --> L{Lands work?}
  L -->|no| T[Start, read or steer threads]
  L -->|yes, Agent turns in this chat| Q[You answer, every time]
  L -->|yes, Super-Agent turns only| D[Runs when you asked for it]
```

## Security basis

The Agent reads web pages and command output. In a shared history, an instruction planted there reaches an agent that can change your branch. [OWASP LLM01](https://genai.owasp.org/llm2026/llm012026-prompt-injection/) says that labelling such text is not enough against an attacker who knows the marking. It asks for least privilege per operation and explicit confirmation before privileged or externally visible actions. Point 3 applies that in code, outside the model.

## Consequences

- Follow-ups such as "do the same for the other module" work across a switch.
- A shared chat asks more often than a Super-Agent chat did. The prompt names the thread by its title.
- A folder that you set to merge finished threads by itself still does so, including for threads started from a shared chat.
- The two system prompts alternate within a chat, so a switch loses the provider's prompt cache for that turn.
