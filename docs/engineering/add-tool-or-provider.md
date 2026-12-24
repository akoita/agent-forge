# Add a tool or LLM provider

Use this guide when adding a generic built-in `Tool` under `agent_forge/tools/` or a new `LLMProvider` adapter under `agent_forge/llm/`.

## Before you start

Read [AGENTS.md](../../AGENTS.md) (§ 4 Domain-agnostic core and § 5 Architecture conventions) and [Extending Agent Forge](../extending.md). Domain-specific tools belong in an extension package, not in `agent_forge/`.

## Steps

### Option A: Add a built-in `Tool`

1. Implement a `Tool` subclass in `agent_forge/tools/<tool_name>.py` with `name`, `description`, JSON Schema `parameters`, and async `execute(arguments, sandbox) -> ToolResult`.
2. Enforce `/workspace` path containment or route destructive side effects through `ApprovalGate` (`agent_forge/agent/approvals.py`).
3. Stop cancels a running call at once. Set `stop_grace_seconds` when a half-done call is worse than a short wait, such as a file write ([ADR-070](../adr/070-stop-ends-the-running-command.md)).
4. Register the tool in `create_default_registry()` in `agent_forge/tools/__init__.py` (and exclude it in `build_read_only_registry()` if it mutates state).
5. Add unit tests in `tests/unit/test_<tool_name>.py` using a mock or fixture sandbox, plus integration coverage in `tests/integration/` if container behavior matters.

### Option B: Add an `LLMProvider` adapter

1. Implement `LLMProvider` (`complete`, `stream`, `capabilities`) in `agent_forge/llm/<provider>.py`, populating `TokenUsage` and mapping `LLMAuthError` / `LLMRateLimitError`.
2. Register the adapter in `_PROVIDERS` in `agent_forge/llm/factory.py`.
3. Add `[providers.<name>]` defaults in `agent_forge/config.py` and document its API key env var in [Configuration](../configuration.md) and `agent-forge.toml`.
4. Add `respx`-mocked HTTP unit tests in `tests/unit/test_llm_<provider>.py`.

## Check your change

```bash
python3 scripts/check_boundaries.py
pytest tests/unit/test_tools.py tests/unit/test_llm_base.py -v
make check
```

Expected: `boundary check OK`, targeted unit tests pass, and `make check` exits `0`.

## Common mistakes

- **Raising exceptions from `Tool.execute`:** Return a `ToolResult(output="", error=..., exit_code=1, execution_time_ms=...)` so the ReAct loop can recover.
- **Leaking domain vocabulary into core:** Words such as `audit`, `severity`, `finding`, or `detector` fail `scripts/check_boundaries.py`.
- **Live network calls in unit tests:** Always mock provider HTTP endpoints with `respx`.

## Related

- [Extending Agent Forge](../extending.md)
- [Architecture](../architecture.md)
- [Add a remote sandbox provider](../features/remote-sandbox.md#add-a-provider)
