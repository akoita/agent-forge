# Technical Specification: LLM Client Layer & Tool System

> **Archived (December 2026).** This specification describes the system as first designed and is no longer maintained. For the current system read [Architecture](../../architecture.md), the [feature catalog](../../features/README.md) and [Configuration](../../configuration.md). Run API schemas are served by the hosted service at `/openapi.json`.

> Part of the [Agent Forge Technical Specification](../spec.md).

## 4.1 LLM Client Layer

### Purpose

Provide a **unified capability-aware interface** (`LLMProvider`) across LLM providers, hiding wire serialization, authentication, and retries while exposing runtime capabilities (`ProviderCapabilities`) and optional multi-profile routing (`RoutingLLMProvider`).

```mermaid
flowchart LR
    Loop[ReAct Loop] --> Router["RoutingLLMProvider / Active Provider"]
    Router --> Caps["ProviderCapabilities Negotiation"]
    Caps -->|OpenAI native| Resp["POST /v1/responses"]
    Caps -->|Custom base_url or fallback| Chat["POST /v1/chat/completions"]
    Caps -->|Anthropic| Ant["POST /v1/messages"]
    Caps -->|Gemini| Gem["POST :generateContent"]
```

### Interface Contract

```python
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, AsyncIterator


class Role(Enum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


@dataclass
class Message:
    role: Role
    content: str
    tool_call_id: str | None = None
    tool_calls: list["ToolCall"] | None = None
    reasoning_blocks: list[dict[str, Any]] | None = None
    response_id: str | None = None


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class ToolDefinition:
    name: str
    description: str
    parameters: dict


@dataclass
class LLMResponse:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: "TokenUsage" = ...
    model: str = ""
    finish_reason: str = ""  # "stop", "tool_calls", "length", "error"
    reported_model: str | None = None
    response_id: str | None = None
    reasoning_blocks: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class TokenUsage:
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cached_prompt_tokens: int = 0
    reasoning_tokens: int = 0


@dataclass
class LLMConfig:
    model: str
    temperature: float = 0.0
    max_tokens: int = 4096
    top_p: float = 1.0
    timeout_seconds: int = 120
    max_retries: int | None = None
    cache_key: str | None = None
    cache_breakpoint_index: int | None = None
    previous_response_id: str | None = None
    response_schema: dict[str, Any] | None = None
    reasoning_effort: str | None = None
    parallel_tool_calls: bool | None = None
    thinking_mode: str | None = None
    thinking_budget_tokens: int | None = None
    thinking_level: str | None = None


class LLMProvider(ABC):
    """Base class for all LLM provider adapters."""

    def capabilities(self, model: str | None = None) -> "ProviderCapabilities":
        """Return declared capabilities for this adapter and model."""
        ...

    @abstractmethod
    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> LLMResponse: ...

    @abstractmethod
    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> AsyncIterator[LLMResponse]: ...
```

### Provider Implementations

| Provider      | Module                      | Auth                        | Protocol & Model Default                          |
| ------------- | --------------------------- | --------------------------- | ------------------------------------------------- |
| **Gemini**    | `agent_forge.llm.gemini`    | `GEMINI_API_KEY` env var    | `generateContent`, `gemini-4-hydrogen` |
| **OpenAI**    | `agent_forge.llm.openai`    | `OPENAI_API_KEY` env var    | `/v1/responses` (auto fallback to `/v1/chat/completions`), `gpt-6.2-sol` / `gpt-6.2-astra` |
| **OpenAI-Compatible** | `agent_forge.llm.openai` (`openai-compatible`) | Optional (`api_key_required`) | `/v1/chat/completions` on `base_url` (Ollama, vLLM, `llama.cpp`, gateways) |
| **OpenRouter** | `agent_forge.llm.openrouter` (`openrouter`) | `OPENROUTER_API_KEY` env var | `/v1/chat/completions` on `https://openrouter.ai/api/v1`, `anthropic/claude-sonnet-5-5` |
| **Anthropic** | `agent_forge.llm.anthropic` | `ANTHROPIC_API_KEY` env var | `/v1/messages`, `claude-sonnet-5-5` / `claude-opus-5-5` |
| **Router**    | `agent_forge.llm.router`    | Profile credentials         | Data-driven per-turn selection across configured profiles |

### Provider-Specific Mapping Rules

- **OpenAI:** Native OpenAI endpoints (`api_mode="auto"` or `"responses"`) call `POST /v1/responses` with `instructions`, `input` items, delta slicing after matching `previous_response_id`, `prompt_cache_key`, `reasoning.effort`, and `text.format` JSON schemas. Custom `base_url` endpoints or explicit `api_mode="chat_completions"` automatically use `POST /v1/chat/completions`.
- **OpenAI-Compatible (`openai-compatible`):** Defaults to `chat_completions` on the configured `base_url`, omits `Authorization` when `api_key` is blank (keyless localhost servers via `is_local_endpoint`), omits `parallel_tool_calls` unless supported, degrades `structured_output=False` to system-prompt JSON schema instructions, and degrades `tool_calling=False` to fenced ```` ```tool_call``` ```` prompt emulation.
- **OpenRouter (`openrouter`):** Extends `OpenAIProvider` over `chat_completions` with optional attribution headers (`HTTP-Referer`, `X-Title`), `usage.include` / `stream_options.include_usage` billing extraction (`TokenUsage.reported_cost_usd`), fallback `models` list, `provider` preferences (`allow_fallbacks`, `require_parameters`, `data_collection`, `zdr`, `order`, `only`, `ignore`, `sort`), `reasoning_details` multi-turn replay, and `upstream_provider` / `native_finish_reason` capture.
- **Anthropic:** Emits ephemeral `cache_control` breakpoints on `system` and final tools when `cache_key` is set, maps `parallel_tool_calls=False` to `disable_parallel_tool_use`, passes `thinking` budgets, roundtrips `thinking`/`redacted_thinking` blocks, and records `cache_read_input_tokens`.
- **Gemini:** Translates schemas to `functionDeclarations`, sets `responseMimeType`/`responseSchema` and `thinkingConfig.thinkingBudget`, extracts `thought: True` parts into `reasoning_blocks`, and reads `cachedContentTokenCount` / `thoughtsTokenCount`.
- **Inspecting and probing capabilities:** Run `agent-forge models capabilities [PROFILE] [--probe] [--output-format text|json]`.

### Error Handling

| Error Type         | Strategy                                                    |
| ------------------ | ----------------------------------------------------------- |
| Rate limit (429)   | Exponential backoff with bounded retries                    |
| Auth error (401)   | Fail immediately (`LLMAuthError`)                           |
| Timeout            | Cancel after `config.timeout_seconds`, bounded retry        |
| Malformed response | Retry within limit, then raise `LLMResponseError`           |
| Context overflow   | Compact via `ContextEngine` (clearing `previous_response_id`) |

---

## 4.2 Tool System

### Purpose

Define a **pluggable tool registry** where each tool describes itself (name, description, parameter schema) and executes inside the sandbox runtime.

### Tool Interface Contract

```python
from abc import ABC, abstractmethod
from dataclasses import dataclass

@dataclass
class ToolResult:
    output: str             # stdout or primary output
    error: str | None       # stderr or error message
    exit_code: int          # 0 = success
    execution_time_ms: int  # wall-clock time

class Tool(ABC):
    """Base class for all agent tools."""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    @abstractmethod
    def description(self) -> str: ...

    @property
    @abstractmethod
    def parameters(self) -> dict: ...

    @abstractmethod
    async def execute(self, arguments: dict, sandbox: "Sandbox") -> ToolResult: ...

    def to_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name,
            description=self.description,
            parameters=self.parameters,
        )
```

### Built-in Tools

The default coding set leaves out `apply_patch`, `list_directory` and `search_codebase`: the shell and the file tools cover them. The [December 2026 harness eval](../../eval/harness-ablation-2026-12.md) found no loss without them and about a fifth fewer tokens per run. Read-only roles, which have no shell, still get `list_directory` and `search_codebase`. Code that needs all three calls `create_default_registry(overlapping_tools=True)`.

#### `read_file`

| Field       | Value                                                                               |
| ----------- | ----------------------------------------------------------------------------------- |
| Description | Read the contents of a file at the given path                                       |
| Parameters  | `path` (string, required) — relative path within the workspace                      |
| Behavior    | Runs `cat <path>` inside sandbox. Returns file content or error.                    |
| Limits      | Max file size: 100 KB. Files larger than this return a truncated preview + warning. |

#### `write_file`

| Field       | Value                                                                     |
| ----------- | ------------------------------------------------------------------------- |
| Description | Create or overwrite a file at the given path with the provided content    |
| Parameters  | `path` (string, required), `content` (string, required)                   |
| Behavior    | Writes content to the specified path inside sandbox. Creates parent dirs. |
| Validation  | Path must be within `/workspace`. Reject paths containing `..` traversal. |

#### `edit_file`

| Field       | Value                                                                                   |
| ----------- | --------------------------------------------------------------------------------------- |
| Description | Apply a targeted edit to a file by replacing a specific text block                      |
| Parameters  | `path` (string, required), `old_text` (string, required), `new_text` (string, required) |
| Behavior    | Reads file, replaces first occurrence of `old_text` with `new_text`, writes back.       |
| Error       | If `old_text` not found, return error with message + file content preview.              |

#### `apply_patch`

| Field       | Value                                                                                                          |
| ----------- | -------------------------------------------------------------------------------------------------------------- |
| Description | Atomically apply multi-file patch operations (`modify`, `create`, `delete`) with preconditions & rollback      |
| Parameters  | `operations` (array of `{path, action?, expected_sha256?, content?, hunks?}`, required), `dry_run` (bool)      |
| Behavior    | Validates all paths, SHA-256 preconditions, and hunks in memory before committing; rolls back on write error.  |
| Output      | Returns `changed_files` manifest + unified diff preview and emits `patch.applied` on the event stream.         |

#### `run_shell`

| Field       | Value                                                                                   |
| ----------- | --------------------------------------------------------------------------------------- |
| Description | Execute a shell command inside the sandboxed workspace                                  |
| Parameters  | `command` (string, required), `timeout_seconds` (int, optional, default 30)             |
| Behavior    | Runs command via `bash -c` in sandbox. Captures stdout + stderr.                        |
| Limits      | Hard timeout at `min(timeout_seconds, 600)`. Max output: 50 KB (`metadata` reports `truncated`, `total_bytes`, `returned_bytes`, `bytes_elided`, and pagination `hint`). |
| Blocklist   | Reject commands matching `rm -rf /`, fork bombs, `mkfs`, `dd if=/dev/`, `shutdown`.     |

#### `shell_start`, `shell_poll`, `shell_write`, `shell_cancel`

Persistent PTY/pipe session tools for interactive programs and long-running background services across agent iterations:

| Tool | Key Parameters | Behavior & Limits |
| --- | --- | --- |
| `shell_start` | `command` (req), `pty` (bool, default `true`), `wait_seconds` (default `0.5`), `max_duration_seconds`, `max_bytes` (default `32768`, max `65536`) | Launches an isolated session (subject to shell blocklist, approval gate, max `4` concurrent sessions per sandbox, and auto-timeout). Returns `session_id` and first paginated output window. |
| `shell_poll` | `session_id` (req), `wait_seconds` (default `0.5`), `offset` (optional byte offset), `max_bytes` (default `32768`) | Reads unread output (or from `offset`) from a bounded `2 MB` rolling byte spool with explicit `total_bytes`, `bytes_elided_before`, and `bytes_remaining_after` metadata. |
| `shell_write` | `session_id` (req), `input` (req), `wait_seconds` (default `0.5`), `max_bytes` | Sends stdin/keystrokes to an active PTY or pipe session and returns newly captured output. |
| `shell_cancel` | `session_id` (req) | Sends `SIGTERM`/`SIGKILL` to the session's process group inside the sandbox, closes sockets/FDs, and returns remaining output. Active sessions tear down on `sandbox.stop()`. |

#### `search_codebase`

| Field       | Value                                                                                                   |
| ----------- | ------------------------------------------------------------------------------------------------------- |
| Description | Search for a pattern across files in the workspace using ripgrep                                        |
| Parameters  | `pattern` (string, required), `file_glob` (string, optional), `max_results` (int, optional, default 20) |
| Behavior    | Runs `rg --json` inside sandbox. Parses and formats results.                                            |
| Output      | Returns list of `{file, line, content}` matches.                                                        |

#### `report_problem`

| Field       | Value |
| ----------- | ----- |
| Description | Tell the user about a problem with the task or environment that they need to fix or decide |
| Parameters  | `kind` (`environment`, `task`, `tool` or `other`, required), `detail` (string, required, up to 1,000 characters) |
| Behavior    | Changes nothing and does not stop the run. The report appears in the turn receipt (`problems`), the CLI run summary, Studio's receipt card, and the Super-Agent's `read_thread` result. |

#### `list_directory`

| Field       | Value                                                                                                                                |
| ----------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| Description | List files and directories at the given path                                                                                         |
| Parameters  | `path` (string, optional, default `/workspace`), `recursive` (bool, optional, default false), `max_depth` (int, optional, default 3) |
| Behavior    | Runs `find` or `tree` inside sandbox.                                                                                                |

#### `git_push`

| Field       | Value                                                                                                                                      |
| ----------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| Description | Push a committed branch from the host workspace checkout while the sandbox remains `--network none`                                        |
| Parameters  | `remote` (default `origin`), `branch` (optional), `set_upstream` (default `true`), `force_with_lease` (default `false`), `allow_protected` (default `false`) |
| Behavior    | Runs host `git push` using `Sandbox.host_workspace_path` and an ephemeral `0700` `GIT_ASKPASS` script fed by host `CredentialStore`/env; refuses `main`/`master` unless `allow_protected=true`, routes through `ApprovalGate`, and scrubs secrets from output. |

### Tool Registry

```python
class ToolRegistry:
    """Manages available tools and dispatches executions."""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Tool '{tool.name}' already registered")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool:
        if name not in self._tools:
            raise ToolNotFoundError(f"Unknown tool: '{name}'")
        return self._tools[name]

    def list_definitions(self) -> list[ToolDefinition]:
        return [t.to_definition() for t in self._tools.values()]
```

### External MCP Tool Client

`MCPClientManager` (`agent_forge/tools/mcp.py`) discovers `[mcp.servers.<name>]` entries from configuration, connects over `stdio` or Streamable `http` (`application/json` + `text/event-stream` SSE), ingests remote JSON Schemas into `ToolRegistry` as `mcp__<server>__<tool>`, routes every invocation through `ApprovalGate` with no blanket trust, and isolates failures with per-call timeouts and a three-state `MCPCircuitBreaker`. CLI operators inspect configured servers with `agent-forge mcp list` and `agent-forge mcp inspect`.
