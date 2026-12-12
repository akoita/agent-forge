# Extending Agent Forge

> How to add new tools, LLM providers, agent profiles, and domain-specific extensions.

## Adding a New Tool

### 1. Implement the `Tool` ABC

Create a new module in `agent_forge/tools/`:

```python
# agent_forge/tools/my_tool.py
from agent_forge.tools.base import Tool, ToolResult

class MyTool(Tool):
    @property
    def name(self) -> str:
        return "my_tool"

    @property
    def description(self) -> str:
        return "Description shown to the LLM."

    @property
    def parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "input": {"type": "string", "description": "What the tool takes as input"},
            },
            "required": ["input"],
        }

    async def execute(self, arguments: dict, sandbox) -> ToolResult:
        input_val = arguments.get("input", "")
        result = await sandbox.exec(f"echo {input_val}")
        return ToolResult(
            output=result.output,
            error=result.error,
            exit_code=result.exit_code,
            execution_time_ms=result.execution_time_ms,
        )
```

### 2. Register in the Default Registry

```python
# agent_forge/tools/__init__.py
from agent_forge.tools.my_tool import MyTool

def create_default_registry() -> ToolRegistry:
    registry = ToolRegistry()
    # ... existing tools ...
    registry.register(MyTool())
    return registry
```

### 3. Add Tests

```python
# tests/unit/test_my_tool.py
@pytest.mark.asyncio
async def test_my_tool_basic():
    tool = MyTool()
    sandbox = AsyncMock()
    sandbox.exec.return_value = ToolResult(output="hello", error=None, exit_code=0, execution_time_ms=1)

    result = await tool.execute({"input": "hello"}, sandbox)
    assert result.output == "hello"
    assert result.exit_code == 0
```

### Key Rules for Tools

- `name` must be unique across the registry.
- `parameters` must be valid JSON Schema.
- `description` must tell the LLM when to invoke the tool.
- Always return a `ToolResult` (never raise unhandled exceptions from `execute`).

## Shipping a Tool Plugin

Agent Forge loads external tool plugins automatically from Python entry points in `agent_forge.tools`.

### 1. Package the Tool

Create a Python package depending on `agent-forge` that exposes a `Tool` subclass (zero-argument constructor) or a pre-instantiated `Tool` object.

### 2. Declare the Entry Point

```toml
[project.entry-points."agent_forge.tools"]
my_tool = "my_package.tool:MyTool"
```

### 3. Install the Plugin

```bash
pip install my-package
# or for local development:
pip install -e ./path/to/plugin
```

`create_default_registry()` loads installed plugins automatically for the CLI and hosted service.

### Plugin Validation Rules

- Entry points must resolve to a `Tool` instance or zero-arg `Tool` subclass.
- Plugin tool names must be unique across built-ins and other plugins.
- Plugin load failures raise immediately with the entry-point name and value.

### Example Package

See [`examples/echo-tool-plugin`](../examples/echo-tool-plugin/) for a minimal working plugin package.

---

## Adding a New LLM Provider

### 1. Implement the `LLMProvider` ABC

```python
# agent_forge/llm/my_provider.py
from agent_forge.llm.base import LLMProvider, LLMResponse, Message, LLMConfig

class MyProvider(LLMProvider):
    def __init__(self, api_key: str) -> None:
        self._api_key = api_key

    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> LLMResponse: ...

    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> AsyncIterator[LLMResponse]: ...
```

### 2. Register in the Factory

Add the provider to `_PROVIDERS` in `agent_forge/llm/factory.py` so `create_provider(name, api_key)` instantiates it by name.

### 3. Add Provider Config

```toml
[providers.my_provider]
api_key_env = "MY_PROVIDER_API_KEY"
default_model = "my-model-v1"
```

### Key Rules for Providers

- Map tool calls cleanly between the provider wire format and `ToolCall`.
- Populate `TokenUsage` in every response for cost tracking.
- Retry transient errors with exponential backoff and raise `LLMAuthError`, `LLMRateLimitError`, or `LLMTimeoutError` where appropriate.

---

## Creating Agent Profiles

Agent profiles define agent personas as YAML files loaded at startup.

### Profile Schema

```yaml
# my-profile.yaml
id: "my-profile-v1"
name: "My Custom Profile"
description: "Specialized for X tasks"
prompt_scope: |
  You are an expert at X. Focus on Y and Z.
llm_provider: "gemini"          # optional override
llm_model: "gemini-4-hydrogen"  # optional override
max_iterations: 30              # optional override
reasoning_effort: high          # optional: none, minimal, low, medium, high, xhigh, max
```

| Field            | Type          | Description                                  |
| ---------------- | ------------- | -------------------------------------------- |
| `id`             | `str`         | Unique identifier (used in `--profile` flag) |
| `name`           | `str`         | Human-readable name                          |
| `description`    | `str`         | What this profile is optimized for           |
| `prompt_scope`   | `str`         | Injected into the system prompt              |
| `llm_provider`   | `str \| None` | Override the default LLM provider            |
| `llm_model`      | `str \| None` | Override the default model                   |
| `max_iterations` | `int \| None` | Override the maximum iteration count         |
| `reasoning_effort` | `str \| None` | Effort sent to models that support one; `--reasoning-effort` wins |

Ask for more effort with `reasoning_effort`, not with prompt text. Text such as "think step by step" or "be extra careful" adds cost, and some current models decline requests that ask them to write out their reasoning.

### Built-in & Custom Profiles

Built-in profiles live in `agent_forge/profiles/builtins/` (`gemini`, `openai`, `thorough`). Custom directories and extension packages override earlier sources on duplicate `id`:

1. Built-in profiles (`agent_forge/profiles/builtins/`)
2. Extension profiles (`agent_forge.profiles` entry-point group)
3. User-provided directories (`--profiles-dir ./my-profiles/`)

```bash
agent-forge run --profiles-dir ./my-profiles --profile my-profile-v1 --task "..." --repo ./project
```

---

## Extension SDK

Agent Forge includes a scaffolding CLI and auto-discovery system for building domain-specific extensions as separate Python packages.

### Quick Start

```bash
agent-forge init-extension my-security-scanner
cd my-security-scanner
pip install -e '.[dev]'
pytest
agent-forge extensions list
```

### Scaffold Structure

```
my-security-scanner/
├── Dockerfile                          # Extend a base Agent Forge image
├── pyproject.toml                        # entry_points pre-configured
├── README.md
├── my_security_scanner/
│   ├── __init__.py                       # ExtensionInfo + DIR exports
│   ├── profiles/default.yaml             # Sample agent profile
│   ├── prompts/system_prompt.md          # Sample system prompt fragment
│   ├── workflows/sample-workflow.md      # Sample workflow document
│   └── tools/sample_tool.py              # Sample Tool subclass
└── tests/test_sample_tool.py
```

### Entry-Point Groups

| Group                     | Purpose                 | Resolves To                |
| ------------------------- | ----------------------- | -------------------------- |
| `agent_forge.extensions`  | Extension metadata      | `ExtensionInfo`            |
| `agent_forge.profiles`    | Profile directories     | `pathlib.Path`             |
| `agent_forge.tools`       | Tool plugins            | `Tool` subclass            |
| `agent_forge.prompts`     | System prompt fragments | `str`, `Path`, or callable |
| `agent_forge.workflows`   | Workflow directories    | `pathlib.Path`             |

```toml
[project.entry-points."agent_forge.extensions"]
my-security-scanner = "my_security_scanner:extension_info"

[project.entry-points."agent_forge.profiles"]
my-security-scanner = "my_security_scanner:PROFILES_DIR"

[project.entry-points."agent_forge.prompts"]
my-security-scanner = "my_security_scanner:PROMPTS_DIR"

[project.entry-points."agent_forge.workflows"]
my-security-scanner = "my_security_scanner:WORKFLOWS_DIR"

[project.entry-points."agent_forge.tools"]
my_scanner_tool = "my_security_scanner.tools.scanner:ScannerTool"
```

### Prompt Injection & Workflows

- **Prompts:** Fragments from `agent_forge.prompts` (`str`, `Path`, or callable) are appended in an `## Extension Prompts` section after the profile's `prompt_scope`.
- **Workflows:** Files under `agent_forge.workflows` are listed by `agent-forge extensions list` for reference and are not auto-injected into the runtime prompt.

### Deployment Template & Domain Rules

Scaffolded extensions include a `Dockerfile` layering on `agent-forge-service:latest`:

```bash
docker build --build-arg AGENT_FORGE_IMAGE=agent-forge-service:latest -t agent-forge-my-security-scanner:latest .
```

All domain-specific concepts belong in external extension packages (for example `pip install my-agent-forge-extension`), never inside `agent_forge/*` (enforced by `scripts/check_boundaries.py`). Domain tests live with the extension package.

---

## Custom Sandbox Configuration

Customize the base sandbox image in `agent_forge/sandbox/Dockerfile` and rebuild with `make build-sandbox`:

```dockerfile
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    git ripgrep tree curl jq build-essential \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir ruff pytest mypy

WORKDIR /workspace
RUN useradd -m -s /bin/bash agent && chown agent:agent /workspace
USER agent
CMD ["sleep", "infinity"]
```

For backend selection (`docker`, `bwrap`, `auto`), polyglot toolchains, `.devcontainer` support, and per-project `agent-forge.toml` `[sandbox]` settings, see [Configuration](configuration-recipes.md#sandbox-tuning). The interface contracts are the abstract base classes in `agent_forge/llm/base.py`, `agent_forge/tools/base.py` and `agent_forge/sandbox/base.py`.
