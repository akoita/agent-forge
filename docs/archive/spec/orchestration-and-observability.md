# Technical Specification: Orchestration & Observability

> **Archived (December 2026).** This specification describes the system as first designed and is no longer maintained. For the current system read [Architecture](../../architecture.md), the [feature catalog](../../features/README.md) and [Configuration](../../configuration.md). Run API schemas are served by the hosted service at `/openapi.json`.

> Part of the [Agent Forge Technical Specification](../spec.md).

## 4.5 Orchestration Layer

### Purpose

Manage task queuing, concurrent agent runs, and lifecycle state transitions.

### Task Queue

```python
@dataclass
class Task:
    id: str                        # UUID
    task_description: str
    repo_path: str
    config: AgentConfig
    priority: int = 0              # Higher = more urgent
    created_at: datetime
    status: TaskStatus

class TaskStatus(Enum):
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"

class TaskQueue(ABC):
    @abstractmethod
    async def enqueue(self, task: Task) -> str: ...

    @abstractmethod
    async def dequeue(self) -> Task | None: ...

    @abstractmethod
    async def get_status(self, task_id: str) -> TaskStatus: ...

    @abstractmethod
    async def cancel(self, task_id: str) -> bool: ...
```

### Queue Implementations

| Implementation | Module                     | Use Case                             |
| -------------- | -------------------------- | ------------------------------------ |
| **InMemory**   | `agent_forge.queue.memory` | Development, testing, single-process |
| **Redis**      | `agent_forge.queue.redis`  | Production, multi-worker             |

### State Machine

Valid state transitions for an `AgentRun`:

```
PENDING ──▶ RUNNING ──▶ PAUSED ──▶ RUNNING
                    │          ──▶ CANCELLED
                    │          ──▶ FAILED
                    ├──▶ COMPLETED
                    ├──▶ VERIFICATION_FAILED
                    ├──▶ FAILED
                    ├──▶ TIMEOUT
                    └──▶ CANCELLED
```

Invalid transitions (e.g., `COMPLETED → RUNNING` or `VERIFICATION_FAILED → RUNNING`) raise `InvalidStateTransitionError`.

### Completion Contracts

Before transitioning to `COMPLETED`, `react_loop` evaluates any configured `CompletionContract` (`agent_forge/agent/contracts.py`) against harness-controlled evidence (workspace diff, verifier check exit codes, tool invocation history, or required output JSON artifacts). Unmet clauses trigger bounded remediation if enabled or transition the run to `RunState.VERIFICATION_FAILED` with structured `unmet_clauses`. Contracts can be selected per task via `--contract [auto|qa|coding-fix]`, configured per profile (`completion_contract` in profile YAML), or registered by extensions via the `agent_forge.contracts` entry-point group.

### Event Bus

```python
class EventType(Enum):
    RUN_STARTED = "run.started"
    RUN_PAUSED = "run.paused"
    RUN_CANCELLED = "run.cancelled"
    RUN_COMPLETED = "run.completed"
    RUN_FAILED = "run.failed"
    ITERATION_STARTED = "iteration.started"
    ITERATION_COMPLETED = "iteration.completed"
    CHECKPOINT_SAVED = "checkpoint.saved"
    TOOL_CALLED = "tool.called"
    TOOL_COMPLETED = "tool.completed"
    TOOL_OUTPUT = "tool.output"  # live output deltas of a streaming tool
    PATCH_APPLIED = "patch.applied"
    APPROVAL_REQUESTED = "approval.requested"
    APPROVAL_DECIDED = "approval.decided"
    BUDGET_EXCEEDED = "budget.exceeded"
    TOKEN_USAGE = "token.usage"
    WORKTREE_CREATED = "worktree.created"
    WORKTREE_CLEANED = "worktree.cleaned"
    WORKTREE_INTEGRATED = "worktree.integrated"
    WORKTREE_CONFLICT = "worktree.conflict"

@dataclass
class Event:
    type: EventType
    run_id: str
    timestamp: datetime
    data: dict

class EventBus:
    async def publish(self, event: Event) -> None: ...
    async def subscribe(self, event_type: EventType, handler: Callable) -> str: ...
    async def unsubscribe(self, subscription_id: str) -> None: ...
```

### Durable Typed Event Stream

`JournalEventSink` subscribes to `EventBus` and appends each lifecycle event (except `tool.output`, whose deltas `tool.completed` repeats in full) to `~/.agent-forge/runs/<run_id>/stream.jsonl` as a versioned `StreamEvent` (`schema_version="run-event-v1"`, monotonic 0-based `seq`, ISO-8601 `timestamp`, bounded JSON-safe `data`, and `truncated` flag when large tool payloads are trimmed).

`RunEventStream` provides a shared, resumable reader over `stream.jsonl`:

- `read_page(after_seq=-1, limit=100)` returns a `StreamEventPage` with `next_after_seq`, `has_more`, and `terminal`.
- `follow(after_seq=-1, ...)` replays missed events and tails new lines until a terminal lifecycle event (`run.completed`, `run.failed`, `run.cancelled`, or `run.paused`), losing zero events across disconnects.
- CLI access: `agent-forge events <run_id> [--after-seq N] [--limit N] [--follow] [--output-format text|json]` and `agent-forge status <run_id> --follow`.

### Destructive-Operation Approval Gates

Before executing a tool call, `ApprovalGate` classifies destructive actions (`apply_patch` deletes, `rm`, `git push --force`/`-f`/`--force-with-lease`, `git reset --hard`, `git clean -f`, `git branch -D`, `git checkout --`, `git restore`) and evaluates `[agent].approval_mode`:

- `auto` (default): logs `approval.requested` / `approval.decided` (`approved=True`) and executes.
- `prompt`: invokes the operator callback (or fails closed when non-interactive).
- `deny`: rejects destructive calls before execution and returns a structured denial error to the model.

### Worktree-Isolated Parallel Execution

`Worker` supports bounded concurrency (`max_concurrent_tasks`) with per-run Git worktree isolation via `WorktreeManager` (`agent_forge/orchestration/worktree.py`):

- Each run leases a dedicated worktree and `agent-forge/run/<slug>` branch anchored to `HEAD` (`base_revision`).
- Unchanged runs and aborted, failed, or cancelled runs automatically remove both the worktree checkout and temporary branch synchronously under a per-repo lock, leaving zero orphan worktrees.
- Completed runs with diffs commit cleanly to their run branch and can be integrated at merge time via `integrate` / `integrate_all` (`merge` or `rebase`), aborting conflicting integrations without mutating the target branch.
- Operator CLI: `agent-forge worktrees list|cleanup|integrate`.

### Agent Client Protocol (ACP) Server

`ACPServer` (`agent_forge/acp/`) exposes Agent Forge over newline-delimited JSON-RPC 2.0 on `stdin`/`stdout` via `agent-forge acp [--sessions-dir PATH]` or over loopback-default authenticated WebSocket/HTTP via `agent-forge acp --transport ws [--host 127.0.0.1] [--port 8765] [--workspace PATH]` (`agent-forge[service]`) with Pydantic frame schemas in `agent_forge/acp/schema.py`:

- **WebSocket & Workspace Companion Bridge (`agent_forge/acp/ws_transport.py`, `workspace.py`, `terminal.py`):** Exposes `WS /ws/acp`, `POST /auth/session` / `/auth/logout` (`HttpOnly; SameSite=Strict` cookie + CSRF token), `GET /workspace/tree`, `GET /workspace/symbols`, `GET`/`POST /workspace/file`, `GET /workspace/image`, `GET /workspace/git/status|diff`, `WS /ws/workspace/watch`, and `WS /ws/terminal` with Bearer/cookie authentication, query-token rejection, `Origin` allowlisting, sliding-window rate limiting, sanitized PTY environments, and strict workspace-root containment.
- Supports `initialize`, `authenticate`, `session/new`, disk-backed `session/load`, paginated `session/list`, runtime `session/set_config_option` / `session/set_mode`, multi-turn stateful `session/prompt`, and `session/cancel`.
- Maps typed `StreamEvent` (`run-event-v1`) lifecycle events onto `session/update` notifications (`agent_message_chunk`, `tool_call`, `tool_call_update` with `diff` blocks, `plan`, `available_commands_update`, `current_mode_update`, `config_option_update`, `[code-mode]`, and `subagent.*`).
- Bridges `ApprovalGate` evaluation requests to bidirectional `session/request_permission` editor prompts (`allow_once`, `allow_always`, `allow_pattern` for shell commands, `reject_once`) with the matched rule in `_meta.agentForge.policy` and optionally consults workspace-contained client `fs/read_text_file` buffers before falling back to sandbox `read_file`.

### Interactive CLI Chat & Session Management

`ChatSessionRuntime` (`agent_forge/agent/chat.py`) powers interactive multi-turn terminal sessions via `agent-forge chat` and offline management via `agent-forge session`:

- **Warm session sandbox:** Reuses a single `Sandbox` container (and active PTY sessions) across consecutive `run_turn()` calls until explicit `close()` or `--idle-timeout` expiry.
- **Live streaming & tool progress:** Streams assistant token deltas via `EventType.ASSISTANT_DELTA` (`--stream/--no-stream`) and prints real-time `EventBus` tool-call/approval status lines cleanly via `_ReplOutputCoordinator`.
- **Multiline prompts & history:** Supports trailing `\` line continuation and `"""..."""` fenced blocks alongside persistent line history (`--history-file`, defaulting to `~/.agent-forge/chat_history` on interactive TTYs).
- **Workspace & session controls:** Supports `/diff [--stat]`, `/undo [--force]`, `/subagents`, `/apply <branch> [--strategy merge|rebase]`, `/sessions [--all] [N]`, `/resume <id|latest>`, `/compact [keep_recent]`, `/context`, `/model [spec]`, `/clear [--sandbox]`, `/help`, and `/exit` (`/quit`).
- **Session lifecycle CLI:** `agent-forge chat --resume <id|latest> [--sessions-dir PATH] [--idle-timeout SECONDS]` continues sessions across restarts; `agent-forge session list|show|compact|delete` inspects, compacts, and prunes stored sessions (`text` or `json` output).

### Bounded Hierarchical Subagent Delegation

`SubagentRunner` (`agent_forge/agent/subagent.py`) and `SpawnSubagentTool` (`agent_forge/tools/subagent.py`) let a parent run opt into bounded task delegation via `spawn_subagent` (`[subagents].enabled = true` or `--subagents`):

- **`research` mode (read-only):** Runs over `build_read_only_registry()` (`read_file`, `list_directory`, `search_codebase`, `git_diff`), reuses the parent's active sandbox without closing it, and supports concurrent fan-out when multiple `spawn_subagent(mode="research")` calls appear in one assistant turn (`_can_execute_batch_in_parallel`).
- **`worker` mode (worktree-isolated):** Requires a Git repository, leases an isolated `WorktreeManager` worktree and `<branch_prefix>/<subagent_id>` branch with a dedicated sandbox, excludes `git_push`/`create_pr`/`spawn_subagent`, commits diffs to the temporary branch, returns a bounded patch preview and branch reference, and removes temporary checkouts synchronously (aborting branches on failure).
- **Resource limits & telemetry:** Enforces `max_depth` (`1`), `max_subagents_per_run` (`8`), `max_iterations` (`10`), `max_tokens` (`400,000`), and `max_result_chars` (`8,000`), emits `subagent.started` / `subagent.completed` events on `EventBus`, and accumulates child tokens into the parent run total.

### Code Mode Programmatic Tool Execution

When `[agent].execution_mode = "code_mode"` (or `--execution-mode code_mode`; default `"tool_calling"`), `build_code_mode_registry()` (`agent_forge/agent/code_mode.py`) wraps `ToolRegistry` into a 2-tool surface (`search_tools` for progressive schema lookup + `execute_code` for sandboxed Python orchestration):

- **Host RPC bridge (`HostToolBridge`):** Scripts inside the `--network none` sandbox call `call_tool(name, arguments)` and `list_tools()`, routed back to the host while keeping all LLM/MCP credentials outside the sandbox.
- **Harness invariant parity:** Every bridged call enforces `ApprovalGate` (`auto`, interactive `prompt`, `deny`), underlying MCP circuit breakers/timeouts, recursive-call blocking, `max_bridged_calls` (`50`), and deterministic `RunJournal` (`run-journal-v1`) idempotent replay.

### Polyglot Code Intelligence & Post-Edit Diagnostics

- **Tree-sitter & polyglot repo map (`agent_forge/agent/treesitter.py`, `agent_forge/agent/repo_map.py`):** Uses optional `tree-sitter` / `tree-sitter-language-pack` (`pip install agent-forge[code-intel]`) across TS/TSX, JS, Go, Rust, Java, C/C++, Ruby, C#, PHP, Kotlin, Swift, Shell, and `.sol`, falling back to comment/string-stripped brace-tracked symbol extraction (and stdlib `ast` for Python).
- **Post-edit diagnostics (`agent_forge/agent/diagnostics.py`):** When `[agent].post_edit_diagnostics = true` (`--diagnostics`), successful `write_file`, `edit_file`, and `apply_patch` calls immediately run fast syntax/compiler checks inside the sandbox (`py_compile` + `ruff`, `node --check`, `tsc --noEmit`, `go vet`, `cargo check`, `sh -n`, `json.tool`) and append `[POST-EDIT DIAGNOSTICS]` on error.

---

## 4.6 Observability

### Observability Purpose

Provide **structured logging**, **distributed trace context**, and **usage/cost tracking** for every agent run.

### Structured Logging

All log entries are JSON objects with a consistent schema:

```json
{
  "timestamp": "2026-03-07T00:30:00.000Z",
  "level": "INFO",
  "run_id": "a1b2c3d4-...",
  "iteration": 3,
  "component": "agent_core",
  "event": "tool_executed",
  "tool_name": "read_file",
  "duration_ms": 45,
  "message": "Tool 'read_file' completed successfully"
}
```

| Destination      | Format       | Level | When              |
| ---------------- | ------------ | ----- | ----------------- |
| Console (stderr) | Colored text | INFO  | Always            |
| File             | JSON         | DEBUG | Always            |
| Structured sink  | JSON         | INFO  | Optional (future) |

### Token & Cost Tracking

```python
@dataclass
class CostTracker:
    """Tracks token usage and estimated cost per agent run."""

    run_id: str
    entries: list["CostEntry"] = field(default_factory=list)

    def record(self, usage: TokenUsage, model: str) -> None: ...
    def total_cost(self) -> float: ...
    def summary(self) -> dict: ...
```

### Run Summary Report

At the end of each run, Agent Forge prints a summary panel showing `run_id`, status, task, duration, iterations, model, token/cost breakdown, tool call averages, and modified files.
