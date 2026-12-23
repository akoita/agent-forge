# Plans in Studio

Have the agent write a plan first, fix or comment on its steps, then watch each step's check prove it is done (`available`).

## What it does

- **Plan mode** (Mode → **Plan**, or **Plan first** in the command palette) lets the agent read the code but change nothing: file edits and shell commands are refused. It writes a plan of short steps, each with a check command.
- The **Plan** panel above the conversation shows the steps, their status, `2 of 5 done`, and each step's check result: **Check passed**, **Check failed** or **Check not run yet**.
- **Comment** (the speech-bubble button on a step) leaves a note for that step. The agent reads it before it starts the step, even while a turn runs. A comment shows **Waiting for the agent** until then, and **Read by the agent** after. You can remove a comment until it is read.
- **Edit steps** (the pencil) changes titles and checks, reorders, adds and deletes steps. Edits go with your next message; the panel says so.
- **Carry out the plan** switches to Code mode and asks the agent to follow the plan step by step.
- The **turn receipt** lists **Plan checks**: met, not met or not run, and flags a step marked done without proof.

## How to use it

1. Open a session and choose Mode → **Plan**.
2. Ask for the change, for example `Add a /health endpoint with a test`. The plan appears in the panel.
3. Comment on a step to steer it, or edit the steps.
4. Select **Carry out the plan**. Comments on a step reach the agent when it starts that step.
5. Read the receipt's **Plan checks**. A step marked done whose check did not pass shows **Marked done without proof**.

If the panel stays empty in Plan mode, the model did not call `update_plan`. Ask again with "Write the plan with update_plan".

## How it works

```mermaid
stateDiagram-v2
    [*] --> Waiting: user comments
    Waiting --> Read: agent marks the step in_progress
    Waiting --> Read: next turn starts
    Waiting --> [*]: user removes it
    Read --> [*]
```

- The plan is stored in the session file, so it survives a reload and is copied by a fork.
- A check counts as **met** only when that exact command ran in the turn and exited 0, alone or joined with `&&`. A rewritten command, such as one with extra arguments, counts as not run. The bridge never runs checks itself. See [ADR-037](../adr/037-plan-documents.md).
- In other modes the agent may still write a plan with `update_plan`; the panel then shows it the same way.

## Protocol

Agent Forge ACP extensions; plain ACP clients get the standard `plan` update.

| Method | Params | Result |
| --- | --- | --- |
| `_agentforge/plan/get` | `{sessionId}` | `{sessionId, plan}` |
| `_agentforge/plan/edit` | `{sessionId, steps: [{id?, title, check}]}` | `{sessionId, plan}`; steps not listed are removed |
| `_agentforge/plan/comment` | `{sessionId, stepId, text}` or `{sessionId, stepId, removeCommentId}` | `{sessionId, plan}` |

`plan` session updates carry the document in `_meta.agentForge.plan`: `{steps: [{id, title, check, status, comments: [{id, text, at, delivered}], lastCheck?}], revision, agentRevision}`. The `session/prompt` result's receipt has `plan: [{id, title, check, status, result, unproven}]`.

## Limits

- Plan and Ask modes refuse every shell command, even one that only reads, because the command's text cannot prove it. The agent uses its read, list, search and diff tools instead.
- At most 30 steps, 20 comments per step and 2,000 characters per comment.
- Steps cannot be edited while a turn runs; comments can.
- Terminal chat shows and runs the same plan with [`/plan`](interactive-chat-and-sessions.md#plan-first), but edits steps only through comments.
- Plans cover one session. Super-Agent tickets keep their own read-only plan.
