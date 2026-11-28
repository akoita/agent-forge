# Add an extension or profile

Use this guide when adding domain-specific profiles, tools, prompt fragments, or workflows outside `agent_forge/`.

## Before you start

Review [AGENTS.md](../../AGENTS.md) (§ 4 Domain-agnostic core) and [Extending Agent Forge](../extending.md#extension-sdk). Never place domain vocabulary or domain dependencies inside `agent_forge/*`.

## Steps

1. Scaffold a standalone extension package (`agent-forge init-extension <name>`) or add to an existing package under `plugins/` (for example `plugins/cloud_deploy/` or `plugins/evm_foundry/`).
2. Define profile YAML files with `id`, `name`, `description`, `prompt_scope`, and optional `llm_provider`/`llm_model`/`max_iterations` overrides.
3. Declare Python entry points in the extension's `pyproject.toml` under `agent_forge.extensions`, `agent_forge.profiles`, `agent_forge.tools`, `agent_forge.prompts`, and `agent_forge.workflows`.
4. Install the extension in editable mode (`pip install -e ./path/to/extension`) and verify runtime discovery:

   ```bash
   agent-forge extensions list
   ```

5. Add extension-specific tests inside the extension package rather than in core `tests/unit/` suites that assume no plugins are installed.
6. Update [Features](../features/README.md) if the change adds a user-facing capability.

## Check your change

```bash
python3 scripts/check_boundaries.py
pytest tests/unit/test_extension_discovery.py tests/unit/test_extension_prompts.py -v
make check
```

Expected: `agent-forge extensions list` displays your extension, `boundary check OK` passes, and `make check` exits `0`.

## Common mistakes

- **Putting domain tests in core assertions:** Core tests must pass with zero plugins installed.
- **Forgetting package data in `pyproject.toml`:** Ensure `profiles/`, `prompts/`, and `workflows/` are included in built wheels (verified by `Dockerfile.extension`).
- **Using `detectors` instead of `prompt_scope`:** Core profiles use generic `prompt_scope` fields.

## Related

- [Extending Agent Forge](../extending.md)
- [Hosted service: Deploy with extensions](../hosted-service.md#deploy-with-extensions)
- [Example echo-tool plugin](../../examples/echo-tool-plugin/README.md)
