# Technical Specification: Sandbox Runtime & Agent Core

> **Archived (December 2026).** This specification describes the system as first designed and is no longer maintained. For the current system read [Architecture](../../architecture.md), the [feature catalog](../../features/README.md) and [Configuration](../../configuration.md). Run API schemas are served by the hosted service at `/openapi.json`.

> Part of the [Agent Forge Technical Specification](../spec.md).

## 4.3 Sandbox Runtime

### Purpose

Provide **isolated execution environments** for tool invocations using Docker containers or Linux Bubblewrap namespaces. Each agent run receives an isolated environment with the target repository mounted.

### Interface Contract

```python
from dataclasses import dataclass, field

@dataclass
class SandboxConfig:
    backend: str = "docker"                      # "docker" | "bwrap" | "auto"
    image: str = "agent-forge-sandbox:latest"    # Resolved polyglot or devcontainer image tag
    toolchain: str = "auto"                      # "auto" | "python" | "node" | "go" | "rust" | "jvm" | "full" | "universal"
    dockerfile: str = ""                         # Repo-relative Dockerfile built via content hash
    build_context: str = ""                      # Build context path when dockerfile is set
    build_args: dict[str, str] = field(default_factory=dict)
    build_target: str | None = None
    setup_command: str = ""                      # Phase 1 online setup before offline Phase 2
    setup_timeout_seconds: int = 300             # Phase 1 setup command timeout
    workspace_path: str = "/workspace"           # Mount point inside container
    cpu_limit: float = 1.0                       # CPU cores
    memory_limit: str = "512m"                   # Memory limit
    timeout_seconds: int = 300                   # Max container lifetime
    network_enabled: bool = False                # Network access (default: isolated)
    writable_cache_mounts: bool = True           # Mount writable cache tmpfs
    mount_host_toolchains: bool = True           # Bind user toolchain dirs read-only in bwrap
    extra_ro_binds: list[str] = field(default_factory=list)
    allowed_egress_domains: list[str] = field(default_factory=list)
    published_ports: list[str] = field(default_factory=list)
    env_vars: dict[str, str] = field(default_factory=dict)
    session_max_duration_seconds: int = 0       # Background session cap; 0 = timeout_seconds

class Sandbox(ABC):
    """Manages an isolated execution environment."""

    @abstractmethod
    async def start(self, repo_path: str, config: SandboxConfig) -> None: ...

    @abstractmethod
    async def exec(self, command: str, timeout: int = 30) -> ToolResult: ...

    @abstractmethod
    async def read_file(self, path: str) -> str: ...

    @abstractmethod
    async def write_file(self, path: str, content: str) -> None: ...

    @abstractmethod
    async def stop(self) -> None: ...

    @abstractmethod
    async def is_alive(self) -> bool: ...
```

### Sandbox Docker Image

Agent Forge ships polyglot sandbox Dockerfiles (`Dockerfile`, `Dockerfile.node`, `Dockerfile.go`, `Dockerfile.rust`, `Dockerfile.jvm`, `Dockerfile.full`, `Dockerfile.universal`) selected explicitly or automatically via `sandbox.toolchain`, plus `.devcontainer/devcontainer.json` / `sandbox.dockerfile` resolution and two-phase `sandbox.setup_command` online-to-offline bootstrap. Host loopback preview ports bind only when `published_ports` and `network_enabled=True` are set.

The Python base image includes common development tools pre-installed:

```dockerfile
# agent_forge/sandbox/Dockerfile
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    ripgrep \
    tree \
    curl \
    jq \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
    black \
    ruff \
    pytest \
    mypy

WORKDIR /workspace

RUN useradd -m -s /bin/bash agent && chown agent:agent /workspace
USER agent
```

### Container Lifecycle

```
┌──────────┐     start()      ┌─────────┐     exec() × N     ┌──────────┐
│  IDLE    │ ──────────────▶  │ RUNNING │ ◀───────────────▶ │ RUNNING  │
└──────────┘                  └────┬────┘                   └──────────┘
                                   │
                           stop() or timeout
                                   │
                                   ▼
                              ┌──────────┐
                              │ STOPPED  │
                              └──────────┘
```

### Sandbox Philosophy

> **Sandboxing means isolation, not restriction.**

The sandbox is an **isolation boundary** — it prevents agent actions from affecting the host system, other agents, or external services. Inside the sandbox, the agent has access to the tools and runtimes it needs to complete its task.

| Principle                     | Description                                                                                                                             |
| ----------------------------- | --------------------------------------------------------------------------------------------------------------------------------------- |
| **Isolation**                 | Each agent run gets its own ephemeral container. No shared state between runs.                                                          |
| **Secure by default**         | New sandboxes start with restricted permissions (no network, read-only root).                                                           |
| **Configurable capabilities** | Permissions are opt-in — operators explicitly grant network access, writable paths, and custom runtimes based on task requirements. |
| **Ephemeral**                 | Containers are created per-run and destroyed after completion. No persistence between runs. An interactive session (Studio, ACP) keeps one warm sandbox across its turns and stops it when idle; see `agent_forge/sandbox/warm.py`. |

### Permission Model

Sandbox capabilities are configured through `SandboxConfig` and CLI flags. Each permission starts restricted and can be explicitly enabled:

| Capability          | Default           | Opt-in via                           | Use case                          |
| ------------------- | ----------------- | ------------------------------------ | --------------------------------- |
| **Backend**         | Docker            | `backend="..."` / `--sandbox-backend`| Bubblewrap fallback, CI, fast startup |
| **Network access**  | Disabled          | `network_enabled=True` / `--network` | Install dependencies, fetch APIs  |
| **Custom runtime**  | Python 3.12       | `image="..."` / `--sandbox-image`    | Node.js, Go, Rust, multi-runtime  |
| **Writable paths**  | `/workspace` only | `writable_cache_mounts=True`         | Cache dirs (`~/.npm`, `~/.cache`) |
| **Command timeout** | 300s              | `timeout_seconds=...` / `--command-timeout` | Long builds, `npm install` |
| **Tmpfs size**      | 64 MB (noexec)    | Future: `--tmpfs-size`               | Larger temporary storage          |

### Security Constraints (Defaults)

| Constraint            | Implementation                                           |
| --------------------- | -------------------------------------------------------- |
| **No host network**   | `--network none` by default (bwrap: `--unshare-net`)     |
| **Read-only root FS** | `--read-only` with `/workspace` RW (bwrap: `--remount-ro /`) |
| **No privileged**     | Never use `--privileged`; drop all Linux caps (`cap_drop=["ALL"]`) |
| **No new privileges** | `--security-opt no-new-privileges`                       |
| **Init process**      | `--init` so PID 1 handles `SIGTERM` and reaps children   |
| **Resource caps**     | `--cpus`, `--memory`, `--pids-limit 256` (Docker only)   |
| **Credential scrubbing** | `sanitize_sandbox_env()` on config env vars; bwrap uses `--clearenv` + `env={}` |
| **Tmpfs for temp**    | `--tmpfs /tmp:rw,noexec,nosuid,size=64m`                 |
| **Auto-remove**       | `--rm`, `stop()` force-remove fallback, plus cancel/run cleanup |

See [ADR 005](../../adr/005-hosted-sandbox-backend.md) for hosted qualification results across Docker and Bubblewrap. `--privileged` and `no-new-privileges` are **hard constraints** that cannot be relaxed.

---

## 4.4 Agent Core (ReAct Loop)

### Agent Purpose

Implement the **Reasoning + Acting** loop: the agent iteratively calls the LLM, parses tool invocations, executes them, and feeds results back until the task is complete or a termination condition is reached.

### Agent Interface Contract

```python
@dataclass
class AgentConfig:
    max_iterations: int = 25          # Safety guard
    max_tokens_per_run: int = 1_000_000 # Budget guard, 40k per step
    model: str = "gemini-4-hydrogen"
    provider: str = "gemini"          # "gemini" | "openai" | "anthropic" | "openrouter" | "openai-compatible"
    temperature: float = 0.0
    system_prompt: str | None = None  # Override default system prompt

@dataclass
class AgentRun:
    id: str                           # UUID
    task: str                         # User's coding task description
    repo_path: str                    # Path to target repository
    config: AgentConfig
    state: "RunState"
    messages: list[Message]           # Full conversation history
    iterations: int = 0
    total_tokens: TokenUsage = field(default_factory=lambda: TokenUsage(0, 0, 0))
    tool_invocations: list["ToolInvocation"] = field(default_factory=list)
    created_at: datetime
    completed_at: datetime | None = None
    error: str | None = None

class RunState(Enum):
    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    VERIFICATION_FAILED = "verification_failed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"

@dataclass
class ToolInvocation:
    tool_name: str
    arguments: dict
    result: ToolResult
    iteration: int
    timestamp: datetime
    duration_ms: int
```

### ReAct Loop Algorithm

```
function react_loop(run: AgentRun, llm: LLMProvider, tools: ToolRegistry, sandbox: Sandbox):

    run.messages.append(system_prompt(run.task))
    run.messages.append(user_message(run.task))

    while run.iterations < run.config.max_iterations:
        run.iterations += 1

        # 1. REASON — ask the LLM what to do next
        response = await llm.complete(
            messages=run.messages,
            tools=tools.list_definitions(),
            config=run.config,
        )
        run.total_tokens += response.usage

        # 2. CHECK BUDGET
        if run.total_tokens.total_tokens > run.config.max_tokens_per_run:
            run.state = RunState.TIMEOUT
            break

        # 3. CHECK COMPLETION
        if response.finish_reason == "stop" and not response.tool_calls:
            run.messages.append(assistant_message(response.content))
            run.state = RunState.COMPLETED
            break

        # 4. ACT — execute each tool call
        run.messages.append(assistant_message(response.content, response.tool_calls))

        for tool_call in response.tool_calls:
            tool = tools.get(tool_call.name)
            result = await tool.execute(tool_call.arguments, sandbox)

            run.tool_invocations.append(ToolInvocation(
                tool_name=tool_call.name,
                arguments=tool_call.arguments,
                result=result,
                iteration=run.iterations,
                timestamp=now(),
                duration_ms=result.execution_time_ms,
            ))

            run.messages.append(tool_message(tool_call.id, result))

    else:
        run.state = RunState.TIMEOUT

    return run
```

### System Prompt Design

```
You are Agent Forge, an autonomous coding agent. You are given a coding task
and a workspace containing a code repository.

## Your Capabilities
You can use the following tools to complete the task:
{tool_descriptions}

## Rules
1. Always read relevant files before making changes.
2. Make small, focused changes. Do not rewrite entire files unnecessarily.
3. After making changes, verify they work (e.g., run tests or linters). Run
each check so its own exit status is the command's status: do not pipe it into
tail or head, and do not append `; echo` after it.
4. If you encounter an error, analyze it and try a different approach.
5. When the task is complete, provide a summary of what you changed and why.
6. Do NOT attempt to access the internet or external services.
7. Stay within the /workspace directory.

## Sandbox
- Backend: {sandbox_backend}
- Runtime image: {sandbox_image}
- Network: {network_status}
- Max shell command timeout: {command_timeout_seconds}s{published_ports_section}

{workspace_facts}{repo_context}

## Task
{task_description}
```

`{workspace_facts}` is a "Where Your Work Lands" section built from the sandbox config. It tells the agent:

- `/workspace` is a live mount of the task folder, so the user sees edits at once.
- Commands run in the sandbox, not on the user's machine.
- Which ports the user can open, or that none are reachable (no published ports, no network).
- To report what it observes instead of inventing facts about the environment.

The hosted prompt leaves this section out, because a hosted run has no user folder.

### Context Engine

`ContextEngine` (`agent_forge.agent.context`) assembles a bounded prompt view on each LLM turn without mutating `run.messages`:

```mermaid
flowchart LR
    Repo[Parent + Root Instructions and Repo Map] --> Prefix[Static Prefix before Task]
    Turns[Conversation + Tool Results] --> Sync[Update WorkingSet + Child Instructions]
    Sync --> Budget{Tokens > trigger_tokens?}
    Budget -->|No| Send[Pass cached prefix + cache_key to LLMConfig]
    Budget -->|Yes| S1[Stage 1: Prune superseded reads and oversized outputs]
    S1 --> S2[Stage 2: Fold oldest atomic turn groups into summary]
    S2 --> Send
```

- **Instruction discovery (`instructions.py`):** Loads `AGENTS.md`, `CLAUDE.md`, and `.agent-forge/instructions.md` from enclosing `.git` ancestors down to target child directories, deduplicating symlinks (`Path.resolve()`) and injecting unseen child instructions append-only when subtrees are touched.
- **Repository map (`repo_map.py`):** Extracts Python (`ast`) and multi-language (regex) definitions and ranks files with Personalized PageRank within `context.max_repo_map_tokens`.
- **Two-stage compaction & cache alignment:** Pins modified files in `WorkingSet`, keeps recent turns and active failures intact, folds complete `(ASSISTANT, TOOL...)` turn groups so tool call pairings remain valid, emits `"context_compacted"` entries to `journal.jsonl`, and sets `LLMConfig.cache_key` and `cache_breakpoint_index`.
- **Durable multi-turn ADE sessions (`session.py`):** `WorkingSet` and `ContextEngine` export/restore full snapshots (`export_state()` / `from_state()`, plus `force_compact()`), while `DevSession` and `SessionStore` persist multi-turn conversation history, tool invocations, turns, and context snapshots atomically under `~/.agent-forge/sessions/<session_id>/` (`session.json`, `messages.jsonl`, `events.jsonl`, `context_state.json`).

### Termination Conditions

| Condition                                          | Action          | State       |
| -------------------------------------------------- | --------------- | ----------- |
| LLM returns no tool calls and `finish_reason=stop` | Task complete   | `COMPLETED` |
| `iterations >= max_iterations`                     | Force stop      | `TIMEOUT`   |
| `total_tokens >= max_tokens_per_run`               | Budget exceeded | `TIMEOUT`   |
| Unrecoverable error                                | Log error, stop | `FAILED`    |
| User cancellation                                  | Graceful stop   | `CANCELLED` |
