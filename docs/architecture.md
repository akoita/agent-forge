# Architecture

> How Agent Forge is structured — from CLI to sandbox.

## System Overview

Agent Forge implements the **ReAct** (Reasoning + Acting) pattern:

```mermaid
graph LR
    A["User Task"] --> B["CLI"]
    B --> C["Orchestration"]
    C --> D["ReAct Loop"]
    D --> E["LLM ↔ Tools ↔ Sandbox"]
    E --> F["Result"]
```

### System Architecture

```mermaid
graph TD
    CLI["CLI / API Layer<br/>(Click commands)"]
    CLI --> Orch

    subgraph Orch["Orchestration Layer"]
        Queue["Task Queue<br/>(Redis / in-memory)"]
        SM["State Machine"]
        EB["Event Bus"]
    end

    Orch --> Core

    subgraph Core["Agent Core"]
        Loop["ReAct Loop<br/>Observe → Reason → Act"]
        Loop --> LLM
        Loop --> Tools
        Loop --> Sandbox
        Profiles["Profile System<br/>(YAML-based personas)"]
        Profiles -.-> Loop
    end

    subgraph LLM["LLM Client"]
        Gemini["Gemini API"]
        OpenAI["OpenAI API"]
        Anthropic["Anthropic API"]
        Reasoning["DeepSeek, Kimi and<br/>Mistral APIs"]
        OpenRouter["OpenRouter and<br/>OpenAI-compatible APIs"]
    end

    subgraph Tools["Tool Registry"]
        read_file
        write_file
        edit_file
        apply_patch
        list_directory
        run_shell
        search_codebase
        git_diff
        git_commit
    end

    subgraph Sandbox["Sandbox Runtime"]
        Factory["Sandbox Factory<br/>(auto / native / docker / remote)"]
        Native["OS sandbox<br/>(Bubblewrap on Linux, Seatbelt on macOS)"]
        Docker["Docker Container<br/>(ephemeral, optional gVisor runtime)"]
        Remote["Remote microVM<br/>(E2B)"]
        Factory --> Native
        Factory --> Docker
        Factory --> Remote
    end

    subgraph Plugins["Extension Layer"]
        PluginProfiles["Plugin Profiles<br/>(YAML in plugins/*/profiles/)"]
        PluginTools["Plugin Tools<br/>(entry_points)"]
        PluginCLI["Plugin CLIs<br/>(standalone commands)"]
    end

    Plugins -.-> Core
```

## Core vs Extension Layer

Agent Forge follows a **domain-agnostic core** design. The core packages
(`agent_forge/*`) provide generic coding-agent capabilities. Any
domain-specific functionality (e.g., smart-contract auditing, security scanning)
lives in the **extension layer** and is never imported by core.

```
┌──────────────────────────────────────────────────────────────┐
│  CORE  (agent_forge/*)                                       │
│  Generic, domain-agnostic capabilities:                      │
│  LLM adapters, ReAct loop, sandbox, tools, profiles,         │
│  orchestration, observability, CLI, hosted service shell      │
├──────────────────────────────────────────────────────────────┤
│  EXTENSION LAYER  (plugins/, skills/, workflows/)            │
│  Domain-specific capabilities loaded at runtime:             │
│  - plugins/proof_of_audit/  → audit profiles, comparison     │
│    engine, challenge evidence CLI                            │
│  - plugins/<other-domain>/  → any future specialization      │
│  - --profiles-dir, entry_points, skill files, workflows      │
└──────────────────────────────────────────────────────────────┘
```

Extensions are discovered at runtime through:

- **Entry points** — Python's standard plugin mechanism (used for tools via
  the `agent_forge.tools` group)
- **`--profiles-dir`** — CLI flag pointing to directories of profile YAMLs
- **Config** — `agent-forge.toml` can declare extension paths

Extensions can be **separate installable packages** — they do not need to live
in this monorepo.

## Layer Responsibilities

### Interfaces and the core

Each feature is written once in the core. An interface reads input, shows output and speaks its own protocol ([ADR-063](adr/063-features-in-the-core-interfaces-stay-thin.md)).

```mermaid
graph TD
    CLI["Terminal<br/>agent_forge.cli"] --> Core
    ACP["Studio and editors<br/>agent_forge.acp"] --> Core
    SDK["Python SDK<br/>agent_forge.sdk"] --> Core
    REST["Hosted REST API<br/>agent_forge_cloud.service"] --> Core
    Core["Core: agent loop, settings, sessions, skills,<br/>hooks, tools, sandbox, orchestration"]
```

| Shared behavior | Where it lives |
| --- | --- |
| Run settings from the config file | `build_agent_config` in `agent/runner.py` |
| A turn: tools, hooks, approvals, budgets | `execute_agent_run` in `agent/runner.py` |
| Saved conversations | `SessionStore` in `agent/session.py` |
| Skills called as `/<skill>` | `skills/commands.py` |
| Error explanations | `error_catalog.py` |
| The last picked model | `model_preference.py` |
| Plans and their checks | `agent/session_plan.py` |
| Checkpoints, undo and rewind | `workspace_history/` |
| Access levels, "always allow" answers and the approval gate | `agent/access.py`, `agent/permission_levels.py` |
| Super-Agent turns, threads and swarms | `super_agent/` (terminal chat has no swarms) |

`agent_forge/acp/` also still holds staged mode, which is not specific to Studio. It moves to the core when a second interface needs it.

`scripts/check_boundaries.py` fails when the core imports an interface or one interface imports another. Only `cli/acp.py` and `cli/studio.py`, which start the server, and `eval/`, which measures it, are exempt.

### CLI Layer (`agent_forge/cli/`)

- Click-based commands, one module per command group (`runs.py`, `chat.py`, `studio.py`, `super_agent.py`, ...). `agent_forge/cli/__init__.py` holds the root group, which imports a group's module only when that command runs, so optional extras stay optional.
- `run_support.py` holds the helpers the run commands share: config overrides, provider, sandbox and output.
- Two execution modes for `run`:
  - **Direct mode** (default) — CLI creates an `EventBus` and calls `react_loop()` directly
  - **Queue mode** (`--queue memory|redis`) — CLI enqueues a `Task`, a `Worker` dequeues and runs it
- Wires configuration, API keys, LLM providers, and sandbox
- Rich terminal output (tables, panels, syntax-highlighted JSON)

### Agent Core (`agent_forge/agent/`)

| Module           | Purpose                                                                             |
| ---------------- | ----------------------------------------------------------------------------------- |
| `core.py`        | ReAct loop — the main Observe → Reason → Act cycle                                  |
| `tool_execution.py` | Tool calls for the loop: approval, hooks, retries, parallel read-only batches, replay |
| `loop_journal.py` | Journal and event helpers shared by the loop and tool execution                    |
| `models.py`      | Data classes: `AgentRun`, `AgentConfig`, `RunState`, `ToolInvocation`               |
| `state.py`       | State machine with valid transitions (PENDING → RUNNING → COMPLETED/FAILED/TIMEOUT) |
| `persistence.py` | Save/load runs to `~/.agent-forge/runs/<id>/` as JSON + JSONL                       |
| `prompts.py`     | System prompt builder with tool descriptions                                        |
| `guidelines.py`  | Behaviour rules every agent's system prompt shares ([text](features/agent-guidelines.md)) |

### Profile System (`agent_forge/profiles/`)

Configurable agent personas defined as YAML files:

| Module       | Purpose                                                     |
| ------------ | ----------------------------------------------------------- |
| `profile.py` | `AgentProfile` Pydantic model + `load_profiles()` loader    |
| `builtins/`  | Built-in profiles: `gemini.yaml`, `openai.yaml`, `thorough.yaml` |

Each profile configures: `prompt_scope`, `llm_provider`, `llm_model`,
`max_iterations`. Domain-specific profiles (e.g., audit detectors) live in
plugin directories and are loaded via `--profiles-dir` or auto-discovery from
`plugins/*/profiles/`.

### LLM Client Layer (`agent_forge/llm/`)

Unified interface `LLMProvider` with adapters for:

- **Gemini** — REST API via httpx, retry with exponential backoff
- **OpenAI** — Responses API (`/v1/responses`) & Chat Completions API
- **OpenRouter** — Multi-provider gateway (`/v1/chat/completions`) with routing/privacy preferences, `reasoning_details` continuity, and reported cost tracking
- **Anthropic** — messages API with tool_use blocks
- **DeepSeek, Moonshot (Kimi), Mistral** — Chat Completions with visible reasoning, sent back on every turn (`reasoning_chat.py`)

All adapters implement:

```python
class LLMProvider(ABC):
    async def complete(messages, tools, config) -> LLMResponse
    async def stream(messages, tools, config) -> AsyncIterator[LLMResponse]
```

The `factory.py` module provides `create_provider(name, api_key)` for
instantiating adapters by name. New providers are registered in the
`_PROVIDERS` dict.

### Tool System (`agent_forge/tools/`)

Built-in tools, each implementing the `Tool` ABC. The default coding set
leaves out `apply_patch`, `list_directory` and `search_codebase`; read-only
roles without a shell get the last two
([why](eval/harness-ablation-2026-12.md)):

| Tool              | Description                     |
| ----------------- | ------------------------------- |
| `read_file`       | Read file contents from sandbox |
| `write_file`      | Create/overwrite files          |
| `edit_file`       | Replace one exact, unique text block (or every match with `replace_all`) |
| `apply_patch`     | Atomic multi-file patch transactions |
| `list_directory`  | List files and directories      |
| `run_shell`       | Execute shell commands          |
| `search_codebase` | Ripgrep code search; skips `node_modules`, `.git` and `.claude/worktrees` |
| `git_diff`        | Inspect staged, unstaged, or ref-based diffs |
| `git_commit`      | Commit staged changes           |
| `git_create_branch` | Create and check out a branch |
| `create_pr`       | Open a GitHub pull request      |
| `report_problem`  | Report a task or environment problem; shown in the run receipt |

Tools are registered in `ToolRegistry` and their schemas are passed to the LLM
as function declarations. The system prompt does not list them again; each
description says what the tool returns and where it stops
([why](eval/prompt-tool-text-2026-12.md)). External tools can be loaded via **entry points** in
the `agent_forge.tools` group (see [Extending](extending.md)).

A tool call that fails never ends the run. A command timeout comes back as a
tool error (exit code 124) the model can act on. An unexpected exception inside
a tool becomes a tool error too, so only cancellation and Stop end a run from
inside a tool call.

A result with a nonzero exit code goes back flagged as an error where the
provider supports it: `is_error` on Anthropic, an `error` response on Gemini.
OpenAI has no such field, so the `[ERROR]` text line carries it. A command
that exits 0 but writes to stderr, such as `unittest`, is a success: its
stderr comes back under `[STDERR]`, and Studio, chat and benchmark tool-error
counts treat it as passed.

### Sandbox Runtime (`agent_forge/sandbox/`)

Agent Forge supports multiple sandbox backends, selected via the `factory.py`
module:

| Backend   | Module     | Description                                               |
| --------- | ---------- | --------------------------------------------------------- |
| `bwrap`   | `bwrap.py`  | Linux Bubblewrap — the OS sandbox on Linux and WSL 2: no daemon, fast startup |
| `seatbelt` | `seatbelt.py` | macOS Seatbelt — the OS sandbox on macOS |
| `docker`  | `docker.py` | Ephemeral Docker containers; `sandbox.runtime = "runsc"` runs them under gVisor |
| `remote`  | `remote.py` | A remote microVM from a provider such as E2B |
| `native`  | `factory.py` | The OS sandbox for this platform, or an error if it cannot run |
| `auto`    | `factory.py` | The default: the OS sandbox, else Docker ([ADR-039](adr/039-os-native-sandbox-default.md)) |

Common properties across backends:

- Workspace is bind-mounted read/write
- Configurable: CPU/memory limits, network access, timeout
- Container/namespace is created per-run and destroyed after
- Validated path security — all operations stay within `/workspace`

### Orchestration (`agent_forge/orchestration/`)

| Module           | Purpose                                                           |
| ---------------- | ----------------------------------------------------------------- |
| `queue.py`       | Task queue ABC + in-memory priority queue implementation          |
| `redis_queue.py` | Redis-backed task queue (requires `redis` extra)                  |
| `worker.py`      | Polls the queue, invokes the task runner, emits lifecycle events  |
| `events.py`      | In-process async pub/sub event bus (run started/completed/failed) |

The CLI wires these together: `CLI → TaskQueue.enqueue() → Worker.dequeue() → react_loop()`.

## Hosted Service Mode

Hosted mode reuses the same queue, worker, sandbox, and persistence layers, but
adds a FastAPI edge for machine clients plus client auth/policy enforcement. It
ships in the optional `agent-forge-cloud` package, which imports the core; the
core never imports it ([ADR-048](adr/048-core-and-cloud-package-split.md)).

- `packages/agent-forge-cloud/agent_forge_cloud/service/app.py` builds the FastAPI app and `HostedRunService`; `runs_router.py` holds the `/v1/runs` routes; `conversations.py` and `conversations_router.py` hold conversations with approvals
- `HostedRunService` is split by concern: `access.py` (authentication, authorization, quotas), `sources.py` (source materialization) and `execution.py` (leased run execution)
- `packages/agent-forge-cloud/agent_forge_cloud/service/security.py` loads client policy from the hosted client registry
- `packages/agent-forge-cloud/agent_forge_cloud/service/client.py` provides a typed Python client for the hosted API and control plane

The hosted service auto-discovers plugin profiles from `plugins/*/profiles/`
and merges them with core built-in profiles for the profile registry.

For deployment topology, trust boundaries, and rollout guidance, see the
[Hosted Service Guide](hosted-service.md).

## ReAct Loop Sequence

```mermaid
flowchart TD
    A["Build system prompt<br/>(task + tool defs + profile scope)"] --> B["Send user message to LLM"]
    B --> C["LLM returns response"]
    C --> D{"Tool calls?"}
    D -- No --> E["COMPLETED ✅"]
    D -- Yes --> F{"Max iterations?"}
    F -- Yes --> G["TIMEOUT ⏱️"]
    F -- No --> H{"Token budget<br/>exceeded?"}
    H -- Yes --> G
    H -- No --> I["Execute tool calls<br/>in sandbox"]
    I --> J["Append results<br/>to conversation"]
    J --> C
```

## State Transitions

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> RUNNING : start
    RUNNING --> COMPLETED : task done
    RUNNING --> TIMEOUT : max iterations / tokens
    RUNNING --> FAILED : unrecoverable error
    RUNNING --> CANCELLED : user cancel
```

The original design specification is [archived](archive/spec.md); this page and the [feature catalog](features/README.md) describe the system as it is now.
