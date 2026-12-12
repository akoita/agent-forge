# Lifecycle hooks

Hooks run your own deterministic checks at fixed points of a run: block a command, rewrite its arguments, add a lint report to a tool result, or keep the agent working until tests pass. Contract and rationale: [ADR-041](../adr/041-lifecycle-hooks.md).

## What it does

| Event | When | A hook can |
| --- | --- | --- |
| `session_start` | A run starts | Log or prepare. Informational. |
| `pre_tool` | Before each tool call | Allow, deny with a reason, or rewrite the arguments |
| `post_tool` | After each tool call | Add text the model reads with the result |
| `stop` | The model says it is done | Send it back to work with a reason |
| `session_end` | A run ends | Log or clean up. Informational. |

The approval policy (`auto`, `prompt`, `deny`) runs after your `pre_tool` hooks, as the last step of the same chain.

## Where it runs

`agent-forge run`, `chat`, ACP sessions (Studio and editors, except the Super-Agent's own chat) and Code Mode. Hooks run on your machine, in the workspace folder, not in the sandbox.

## How to use it

Add hooks to your user config, `~/.agent-forge/config.toml`:

```toml
[[hooks.pre_tool]]
name = "no-network"
matcher = "run_shell"            # exact names (a|b or a,b), "*" for all, or a regex
command = "python3 ~/.agent-forge/hooks/no_network.py"
timeout_seconds = 10

[[hooks.stop]]
name = "tests"
command = "make test-unit > /dev/null 2>&1 || { echo 'unit tests fail' >&2; exit 2; }"
timeout_seconds = 300
```

A profile YAML can add hooks too, as a list of entries with `event` plus the same fields:

```yaml
hooks:
  - event: post_tool
    matcher: write_file|edit_file
    entry_point: my_package.hooks:lint_changed_file
```

### Use a hooks file from another agent

Agent Forge also reads `hooks.json` files in the format Claude Code, VS Code and plugin packages use. Put one at `~/.agent-forge/hooks.json`, or list files in `[hooks] files`:

```json
{"hooks": {"PreToolUse": [{"matcher": "Bash",
  "hooks": [{"type": "command", "command": "~/hooks/no_rm.sh", "timeout": 10}]}]}}
```

Hooks from such a file use the standard names. `Bash` matches `run_shell`, `Write|Edit` matches the file tools, and the event carries `hook_event_name: "PreToolUse"`, `tool_name: "Bash"` and `file_path`. Unsupported events and `prompt` handlers are reported and skipped. `agent-forge hooks list` shows every active hook and its source. Details: [open standards conformance](open-standards.md#hooks).

### The protocol

The hook reads one JSON event on stdin:

```json
{"hook_event_name": "pre_tool", "run_id": "…", "cwd": "/path/to/repo",
 "tool_name": "run_shell", "tool_input": {"command": "curl https://example.com"}}
```

`post_tool` adds `tool_response` (`output`, `error`). `stop` adds `last_assistant_message` and `stop_hook_active` (true after a stop hook already sent the model back once).

| Hook answer | Effect |
| --- | --- |
| Exit 0, no output | Allow |
| Exit 0 with `{"decision": "deny", "reason": "…"}` | Deny (`pre_tool`) or keep working (`stop`, also `"block"`) |
| Exit 0 with `{"updated_input": {…}}` | Run the tool with these arguments (`pre_tool`) |
| Exit 0 with `{"additional_context": "…"}` | Append the text to the tool result (`post_tool`) |
| Exit 2 | Block, with stderr as the reason |
| Any other exit code, or a timeout | Error: denies a `pre_tool` call, ignored elsewhere |

Claude Code's output shape (`hookSpecificOutput.permissionDecision`, `updatedInput`, `additionalContext`) is accepted too. A Python `entry_point` (`module:function`) receives the event dict and returns the same dict shape, or `None` to allow.

## Security model

- **A repository cannot add hooks.** `[hooks]` in a project's `agent-forge.toml` and a project's `.agent-forge/hooks.json` are ignored unless your user config sets `hooks.allow_project = true`. The sandbox mounts that file read-only, so the agent cannot write it.
- **No secrets.** Environment variables named like keys, tokens, secrets or passwords are removed before a hook command starts.
- **Fail closed before tools.** A `pre_tool` hook that crashes or times out denies the call.
- **Bounded stop loops.** A stop hook can send the model back at most three times per run.

## How to test it

```bash
pytest tests/unit/test_hooks.py -v
```

Every decision is a `hook_decision` entry in the run journal; `agent-forge events <run_id>` and `replay_journal` show them.

## Limits

- Hooks are commands or Python functions; there is no HTTP hook transport.
- Runs with `pre_tool` or `post_tool` hooks run tool calls one at a time.
- Studio lists the active hooks in its [Extensions view](studio-extensions.md). It does not show hook decisions yet, beyond the tool error the model reads.

## Related

- [Configuration](../configuration.md)
- [ADR-041](../adr/041-lifecycle-hooks.md)
- [Live check, December 2026](../eval/lifecycle-hooks-2026-12.md)
