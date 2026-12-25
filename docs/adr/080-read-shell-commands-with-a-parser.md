# ADR-080: Shell commands are read with a parser before they run

- **Status:** Accepted
- **Date:** 2026-12-25
- **Deciders:** `@akoita`

## Context

The approval gate matched a command's text against a few patterns. The text of a command does not say how a shell will split it, and the patterns could not say that a command was unknown until it ran.

## Decision

1. **Read the command from its parse tree** (`agent_forge/shell_reading.py`, `tree-sitter` with the Bash grammar, pinned). No model judges it.
2. **The patterns stay, and the two results are joined.** Every command of a line is judged. The request takes the strictest kind. Rules, "always allow" answers and two-person approval look at every kind found. Nothing that asked before stops asking.
3. **A new kind, `shell_command_unreadable`,** covers a program or a deciding argument that is only known when the command runs. No remembered answer or command pattern allows it. After outside text it is always asked.
4. **Where that kind cannot reach a person, it is left out** and the rest of the line is judged. It is common in scripts, so how often it would stop unattended runs is measured first; each case is logged. After outside text it is not left out: such a call is refused.
5. **The parser is native code reading the model's text outside the sandbox.** Input length is capped, which bounds the parse time, and any failure reads as unreadable. If the parser cannot load, the patterns still apply and the log says so.

## Consequences

- `tree-sitter` and `tree-sitter-bash` are core dependencies.
- A command longer than 8 KiB is unreadable, so it asks.
- It catches mistakes, not an attacker: a script, a build target or another language passes it. The sandbox stays the boundary.
