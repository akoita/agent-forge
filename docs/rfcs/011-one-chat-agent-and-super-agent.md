# RFC 011 — One Chat for the Agent and the Super-Agent

**Status:** Accepted · 2026-12-22, recorded in [ADR-058](../adr/058-one-chat-with-a-role-per-turn.md)
**Related:** [RFC-006](006-super-agent-session-supervisor.md), [RFC-008](008-sandbox-permissions-for-coding-sessions.md), [Super-Agent in Studio](../features/studio-super-agent.md)

**Reader:** a contributor who wants to know why the two agents share one chat in Studio.

**Recommendation:** keep both agents, in one conversation. A switch in the prompt box picks who takes the next message. The conversation, the draft and the open panels never move.

## Problem

Studio has two chats that look alike. Each has its own history and its own prompt box, and opening one hides the other. This causes three problems:

- **Unclear choice.** Nothing on screen says which chat suits a task.
- **Lost context.** The Super-Agent does not know what you just did with the Agent, so you explain it again.
- **Lost place.** Switching replaces the conversation, the history and the draft at once.

## What each one adds

Each agent must do something the other cannot. If a row stops being true, one of them should go.

| | Agent | Super-Agent |
| --- | --- | --- |
| In one line | Works **with you**, in your folder | Works **for you**, in parallel |
| Where changes go | Your files, as you watch | Separate copies, until you land them |
| Your part | Approve, steer or undo each turn | Give a goal, then review results |
| Best for | One task you want to follow closely | Several tasks, or work you do not want to watch |
| Cannot do | Run several tasks at once | Edit your files or run commands itself |

## Proposal

```mermaid
flowchart LR
  P[Your message] --> S{Switch in the prompt box}
  S -->|Agent| A[One turn in your folder]
  S -->|Super-Agent| T[Threads in their own copies]
  A --> C[Same conversation]
  T -->|cards with live status| C
  C --> P
```

1. **One switch.** The prompt box starts with `Agent | Super-Agent`. One line under the box says what will happen, for example "With you, in your folder". A keyboard shortcut and an action do the same.
2. **Nothing else moves.** Switching keeps the draft, attachments, model, scroll position and open panels. It takes effect when you send.
3. **One history.** Each prompt heading says who took it. Thread cards sit under the prompt that started them. The proof trail covers both.
4. **Shared memory of the chat.** The Super-Agent sees the earlier Agent turns, and the reverse. It writes what matters into each thread's instructions, because workers never see the chat.
5. **The choice stays put.** The switch keeps its last position for that conversation. New conversations start on Agent. Studio never switches by itself.
6. **One button.** The activity bar has one Chat button. It keeps the pulse and the count of threads that need you.

### Example

You ask the Agent for a yearly total and watch it land in `app.py`. You flip the switch and ask for CSV export, PDF export and docs. Three cards appear under that prompt. While they work, you flip back and ask the Agent for a rename.

## Safety

The switch changes who acts, so each turn gets its limits from its own agent. Nothing carries over.

| Rule | How it holds |
| --- | --- |
| A Super-Agent turn cannot edit files or run commands | It gets the supervisor's own tools and no sandbox, as today |
| Landing a thread asks you each time once the Agent has taken a turn in the chat | Merge, apply, pull, commit, pull request and the landing setting each need your answer, whatever the access level, and offer no "always allow" |
| "Always allow" answers stay with the Agent | A Super-Agent turn ignores the Agent's saved approvals |
| Threads keep their own network setting | The chat's access level does not reach them, as today |

Shared history adds one risk. Text the Agent read, such as a web page or a command's output, becomes visible to an agent that can start threads. Labelling that text as data helps but does not stop an attack, so the limits sit outside the model. This follows [OWASP LLM01, prompt injection](https://genai.owasp.org/llm2026/llm012026-prompt-injection/): least privilege per operation, and explicit confirmation before a privileged or externally visible action.

One case stays yours to choose. If you already set a folder to merge finished threads by itself, threads from a shared chat follow that setting too.

## What changes in the code

The role is stored per session today, but `agent_forge/acp/server.py` already picks the supervisor at the start of each turn. The system prompt is also refreshed on every turn. So the role can move from the session to the turn.

| Part | Change |
| --- | --- |
| Bridge | Read the role from each prompt; record it on the turn; work out approvals, checkpoints and receipts from the turn's role |
| Studio | One session and one connection; merge the two panels; show threads in the shared timeline |
| Old conversations | Super-Agent chats open in the same list, with the switch on Super-Agent |

A client that sends no role gets the session's role, so other ACP clients keep working.

## Alternatives

| Option | For | Against |
| --- | --- | --- |
| **One chat, a switch** (recommended) | Nothing moves; context is shared | Largest change |
| Two chats with a handoff | Smaller change; "Send to Super-Agent" carries a summary | Two histories, and the view still changes |
| Two chats side by side | Smallest change | Two prompt boxes, less room, no shared context |
| One agent that decides by itself | No switch to learn | You cannot tell in advance whether your files will change |

## Delivery plan

1. **Bridge:** a role per turn, with the safety tests. No visible change.
2. **Studio:** the switch, the shared timeline, one Chat button, and old Super-Agent chats in the shared list.

Each step is one PR.

## Verification

- Switching with a draft, an attachment and an open terminal changes nothing but the switch and its line.
- After an Agent turn at Full access, a Super-Agent turn still cannot write a file and still asks before a merge.
- "Do the same for the other module" works right after a switch, in both directions, on a low-cost live model.
- Every supported provider accepts a history that holds the other agent's tool calls.

## Settled while building

- **Rewind.** Rewinding past a Super-Agent turn leaves its threads running, and the menu says so. Work already applied to your files is part of the folder, so rewinding files undoes it.
- **Panel width.** At 1024 px with files, chat and a thread open, the switch shows the other agent as an icon and the prompt settings take two rows.
- **Connections.** The Super-Agent no longer has its own connection. Its turns are short because threads do the work, and a message sent meanwhile waits in the queue for the agent it was written for.
