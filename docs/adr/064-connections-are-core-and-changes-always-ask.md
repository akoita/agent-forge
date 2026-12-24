# ADR-064: Connections live in the core, and every change asks

- **Status:** Accepted
- **Date:** 2026-12-23
- **Issue:** [#807](https://github.com/akoita/agent-forge/issues/807)
- **Deciders:** `@akoita`

## Context

An agent in Studio could not open a GitHub issue: the Super-Agent dropped every MCP server, and nothing told the user how to connect one. MCP servers in `config.toml` worked for some agents only, trusted the server's own labels, and followed the access level, so **Full access** posted without asking. [RFC 012](../rfcs/012-connections-to-services-and-tools.md) compares the options and lists the sources.

## Decision

1. **A connection is a core object.** `agent_forge/connections/` holds the catalog, the store, the rules and the tool the agent sees. The CLI and Studio call it and add no rule of their own.
2. **A run opts in.** `run_agent_task(connections=...)` is unset by default, so the SDK, the hosted service and Super-Agent threads never use the owner's accounts by accident.
3. **Code decides what a tool may do:** read, change or off. A read is on the catalog's list or one the user accepted. Everything else is a change. The server's label is a suggestion.
4. **A change always needs an answer.** Its tool declares `approval_mode = "prompt"`, which is stricter than any access level, and its category can never be allowed for a session.
5. **With nobody there, a change is refused,** unless the user named that tool for that run with `--allow-change`.
6. **Limits are arguments the model never sees.** They are removed from the tool's schema, filled in at the call and refused when given another value.
7. **Services are data.** `catalog.toml` holds address, sign-in, offered tools, reads and limits. GitHub needed no code of its own.
8. **Reading a service taints a Super-Agent chat.** From then on, landing work asks each time ([ADR-058](058-one-chat-with-a-role-per-turn.md)).
9. **A command-line tool runs on the host, under stricter rules.** Only the connected program runs, by full path, without a shell, in an empty folder and with a small environment. Commands that start with words the user accepted are reads. Every other command is a change, and `--allow-change` never covers it.

10. **Code keeps private details out of what is sent.** `agent_forge/agent/private_details.py` checks every tool that declares `sends_text_outside`, before the approval. The agent must rewrite first. What it sends again is marked in the request, and is refused with nobody there. The user's own credentials are always refused. A prompt instruction alone would not be a guarantee.

11. **One GitHub sign-in for the agents and for Open PR.** A catalog service that names a shared `credential` keeps its token there, not in the connection. The record carries `asks_each_time`, so `git_push` and `create_pr` keep this ADR's promise with it: they ask at every access level and are refused with nobody there. A token set for automation (environment, `agent-forge auth`) follows the approval mode, as in [ADR-014](014-host-brokered-auth-and-git-push.md). Without the flag, a token given to the agents on the promise of a question would let **Full access** push unasked.

A tool of a server the user described is off when its name or definition differs from the one they reviewed. Catalog tools skip this check, because the catalog fixes which tools are reads and a vendor edits its descriptions often.

## Consequences

- One request behaves the same in `run`, `chat` and both Studio agents.
- Removing the GitHub connection signs **Open PR** out too.
- Posting many items asks many times. That is the intended cost.
- Each turn connects to each enabled service, which adds a short delay.
- `[mcp.servers]` is unchanged, for people who want the access level to decide.

**Revisit when** a service needs a rule the catalog cannot express, or people answer so many questions that they stop reading them.
