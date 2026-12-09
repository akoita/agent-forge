# ADR-041: Lifecycle Hooks with the Approval Policy as the Last Pre-Tool Step

- **Status:** Accepted
- **Date:** 2026-12-09
- **Issues:** [#286](https://github.com/akoita/agent-forge/issues/286) · Epic [#275](https://github.com/akoita/agent-forge/issues/275)
- **Deciders:** `@akoita`
- **Builds on:** [ADR-032](032-evidence-gated-orchestration-and-core-package-boundary.md), [ADR-033](033-execution-targets-for-interactive-sessions.md)

## Context

The approval mode (`auto`, `prompt`, `deny`) was the only control point in the agent loop. Users could not run their own deterministic checks: block a command, rewrite an argument, or refuse to finish while tests fail. Claude Code and Codex expose hooks for this, and teams already write hook scripts for them.

## Decision

1. **Five events.** `session_start`, `pre_tool`, `post_tool`, `stop` (before the run completes) and `session_end`.
2. **A hook is a host command or a Python entry point.** It receives one JSON event and answers allow, deny, or modify, with a reason. The wire format follows [Claude Code's hooks](https://code.claude.com/docs/en/hooks): exit 0 with optional JSON, exit 2 to block with the reason on stderr. Both Agent Forge's field names and Claude Code's `hookSpecificOutput` shape are accepted, so existing scripts work unchanged.
3. **One pre-tool path.** Configured `pre_tool` hooks run in order, then the approval gate runs as the built-in last step with the arguments the hooks left. A denial at any step becomes the tool's result, so the model reads it as a tool error. Code Mode bridge calls use the same chain.
4. **Fail closed before tools, open elsewhere.** A `pre_tool` hook that errors or times out denies the call. Errors in other events are journaled and ignored.
5. **A stop hook can send the model back to work** with its reason as a user message, at most three times per run and never past `max_iterations`.
6. **Every decision is journaled** as a `hook_decision` entry, and `replay_journal` returns them. A denied call is recorded as the tool outcome, so a resumed run reuses it instead of asking the hook again.
7. **A repository cannot add hooks.** Hooks come from user config, environment, CLI or the selected profile. A project's own `agent-forge.toml` `[hooks]` is ignored unless user config sets `hooks.allow_project = true`, following ADR-033's rule that a folder cannot trust itself.
8. **Hooks get no secrets.** Commands run in the workspace folder with environment variables named like keys, tokens, secrets or passwords removed.

```mermaid
flowchart LR
    Call["Model requests a tool"] --> H1["pre_tool hooks\n(in order)"]
    H1 -->|"deny or error"| Denied["Tool error to the model"]
    H1 -->|"allow / modify"| Gate["Approval gate\n(auto, prompt, deny)"]
    Gate -->|"denied"| Denied
    Gate -->|"approved"| Run["Tool runs in the sandbox"]
    Run --> Post["post_tool hooks\nadd context to the result"]
```

## Consequences

- **Positive:** Teams enforce their own policy without forking. Approval rules and hooks share one path and one journal.
- **Accepted costs:** Hooks run on the host, outside the sandbox, as the user. A slow hook slows every matching call, and runs with `pre_tool` or `post_tool` hooks lose parallel read-only tool batches.
- **Revisit when:** a hook must run inside the sandbox, or an HTTP hook transport is requested.
