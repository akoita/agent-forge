# ADR-079: A run that read outside text asks more before it sends anything out

- **Status:** Accepted
- **Date:** 2026-12-25
- **Deciders:** `@akoita`

## Context

Text from outside the project, such as a web page or a tool's answer, can carry instructions aimed at the agent. Access levels and remembered answers were given before the agent read it. The Super-Agent already marked sessions that read outside text, for landing only.

## Decision

1. **One mark, in the core** (`agent_forge/outside_text.py`). Tools that declare `reads_outside_text` set it, and so does a tool that declares `shows_command_output` while the sandbox has any network.
2. **The mark stays** for the whole session. It is journaled with the result that set it, so it survives a resume, also after a killed program. It survives context compaction, and passes to and from subagents.
3. **Once set, a request that sends something out goes to a person:** a push, a pull request, a change in a connected service, or a wider sandbox network. No access level, remembered answer or `auto` mode allows it. With nobody to ask, it is refused.
4. **Everything else is judged as before.** Deletes inside the project are covered by checkpoints.
5. **No model judges the content.** The mark depends only on where text came from.
6. **The mark goes between a chat and its threads.** A thread that a marked run starts or messages is marked, and so is one continued from it. A thread that a swarm starts after a marked member, such as a fix or a checking thread, is marked. A chat that reads a marked thread through the thread tools is marked. A running thread counts as marked when it can reach hosts, through the network setting or hosts the user allowed.

## Consequences

- At Full access and in unattended runs, a push or a pull request can now wait or be refused where it ran before.
- The Super-Agent's landing rules read the same mark. More things set it now, so landing asks in more cases, including in the turn that read the text.
- It covers requests, not traffic. While a network is already open, any program can use it.
- A push is recognised in a command line, not inside a script's own code.
- Remembered answers for web and MCP tools are unchanged.
