"""Configuration loading and merging for Agent Forge.

Implements 5-layer config precedence (highest priority first):
1. CLI flags
2. Environment variables (AGENT_FORGE_{SECTION}_{KEY})
3. Project config (./agent-forge.toml)
4. User config (~/.agent-forge/config.toml)
5. Built-in defaults (Pydantic model defaults)
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from types import UnionType
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent_forge.token_budget import (
    DEFAULT_RUN_STEPS,
    DEFAULT_RUN_TOKENS,
    DEFAULT_STEP_OUTPUT_TOKENS,
    DEFAULT_SUBAGENT_STEPS,
    DEFAULT_SUBAGENT_TOKENS,
    DEFAULT_SUPER_AGENT_TOKENS,
    DEFAULT_THREAD_STEPS,
    DEFAULT_THREAD_TOKENS,
    DEFAULT_TICKET_STEPS,
    DEFAULT_TICKET_TOKENS,
)

# ---------------------------------------------------------------------------
# Config Section Models
# ---------------------------------------------------------------------------

PROJECT_CONFIG_FILENAME = "agent-forge.toml"
USER_CONFIG_DIR = Path.home() / ".agent-forge"
USER_CONFIG_PATH = USER_CONFIG_DIR / "config.toml"
ENV_PREFIX = "AGENT_FORGE"
DEFAULT_SANDBOX_IMAGE = "agent-forge-sandbox:latest"


class AgentSettings(BaseModel):
    """Settings for the agent core (ReAct loop)."""

    max_iterations: int = DEFAULT_RUN_STEPS
    max_tokens_per_run: int = DEFAULT_RUN_TOKENS
    #: Output cap for one model call, thinking included.
    max_output_tokens: int = Field(default=DEFAULT_STEP_OUTPUT_TOKENS, ge=1_024)
    #: Continue a reply cut off at the output cap from where it stopped, on
    #: models whose API can (Claude). Off: the step is redone with a higher cap.
    resume_cut_off_replies: bool = True
    #: Studio and the terminal chat: name a session with one short request to the provider's
    #: cheapest configured model. Off: the first prompt's opening line names it.
    name_sessions: bool = True
    #: Model of the same provider to retry once on when the model declines a
    #: request (Claude's ``refusal`` stop). Empty: the run fails with the reason.
    refusal_fallback: str = ""
    default_provider: str = "gemini"
    default_model: str = "gemini-helium"
    temperature: float = 0.0
    system_prompt_path: str = ""
    approval_mode: Literal["auto", "prompt", "deny"] = "auto"
    execution_mode: Literal["tool_calling", "code_mode"] = "tool_calling"
    post_edit_diagnostics: bool = False
    max_cost_usd: float | None = None
    max_duration_seconds: float | None = None
    budget_action: Literal["timeout", "pause"] = "timeout"
    input_cost_per_million: float | None = Field(default=None, ge=0.0)
    output_cost_per_million: float | None = Field(default=None, ge=0.0)
    reasoning_effort: str | None = None
    thinking_mode: Literal["disabled", "enabled", "adaptive"] | None = None
    thinking_budget_tokens: int | None = Field(default=None, ge=0)
    thinking_level: Literal["minimal", "low", "medium", "high"] | None = None
    #: Long runs (#300): reset the context from a handoff file past this many tokens.
    #: 0 never resets.
    context_reset_tokens: int = Field(default=0, ge=0)
    #: File, written before the run, that the completion contract checks.
    done_condition_file: str = ""
    #: A separate read-only judge reviews the change before completion.
    judge_enabled: bool = False
    #: Judge model; "" uses the run's model.
    judge_model: str = ""
    judge_max_iterations: int = Field(default=8, ge=1, le=50)


class ContextSettings(BaseModel):
    """Settings for the context engine (instructions, repo map, working set, compaction)."""

    enabled: bool = True
    discover_instructions: bool = True
    max_instruction_tokens: int = 4_000
    repo_map_enabled: bool = True
    max_repo_map_tokens: int = 1_500
    max_repo_files: int = 500
    max_working_set_files: int = 12
    context_window_tokens: int = 100_000
    auto_size_context_window: bool = True
    compaction_trigger_ratio: float = 0.75
    compaction_target_ratio: float = 0.45
    keep_recent_turns: int = 4
    stale_tool_result_max_chars: int = 600
    memory_enabled: bool = True
    memory_path: str = ".agent-forge/memory.md"
    max_memory_tokens: int = 800


class SandboxSettings(BaseModel):
    """Settings for the sandbox runtime."""

    backend: str = "auto"
    """``auto`` (native sandbox, else Docker), ``native``, ``bwrap``, ``seatbelt``,
    ``docker`` (ADR-039) or ``remote`` (ADR-047; never chosen by ``auto``)."""
    image: str = DEFAULT_SANDBOX_IMAGE
    launcher: Literal["bwrap", "forge"] = "bwrap"
    """What starts each command of the Linux OS sandbox: ``bwrap`` (bubblewrap), or
    ``forge`` for the ``forge-sandbox`` binary (experimental, RFC-016). ``forge``
    falls back to bubblewrap when the binary is missing or cannot run here."""
    runtime: str = ""
    """Docker container runtime: empty for Docker's default, ``runsc`` for gVisor (#295).
    Setting it selects the Docker backend and fails closed when the runtime is missing."""
    image_registry: str = "ghcr.io/akoita"
    """Registry namespace Studio pulls prebuilt bundled images from before building
    one locally; empty always builds (ADR-040)."""
    image_signature: Literal["auto", "require", "off"] = "auto"
    """Check a pulled image's Sigstore signature with ``cosign``: ``auto`` when cosign
    is installed, ``require`` uses only verified images, ``off`` skips the check."""
    toolchain: Literal["auto", "python", "node", "go", "rust", "jvm", "full", "universal"] = "auto"
    dockerfile: str = ""
    setup_command: str = ""
    setup_timeout_seconds: int = Field(default=300, gt=0)
    cpu_limit: Literal["auto"] | Annotated[float, Field(gt=0)] = "auto"
    """CPUs a command may use; ``auto`` is half of this computer's, at least one."""
    memory_limit: str = "2g"
    timeout_seconds: int = 300
    check_timeout_seconds: int = Field(default=1800, gt=0)
    """Longest a check of finished work may run, and any one command of a Super-Agent
    thread. ``timeout_seconds`` applies instead when it is longer."""
    network_enabled: bool = False
    writable_cache_mounts: bool = True
    mount_host_toolchains: bool = True
    extra_ro_binds: list[str] = Field(default_factory=list)
    allowed_egress_domains: list[str] = Field(default_factory=list)
    network_mode: str = ""
    """``off``, ``registries``, ``allowlist`` or ``open``; empty derives the mode from
    ``network_enabled`` and ``allowed_egress_domains``."""
    published_ports: list[str] = Field(default_factory=list)
    allow_local_servers: bool = False
    """macOS sandbox only: let servers in the sandbox listen on any port."""
    remote_provider: str = ""
    """``remote`` backend only: the provider that starts the machine, such as ``e2b``."""
    remote_template: str = ""
    """``remote`` backend only: the provider's template; empty uses its default."""
    remote_lifetime_seconds: int = Field(default=3600, gt=0)
    """``remote`` backend only: the provider deletes the machine after this long."""
    remote_options: dict[str, str] = Field(default_factory=dict)
    """``remote`` backend only: provider-specific settings such as a region; never secrets."""
    session_idle_timeout_seconds: float = Field(default=1800.0, ge=0)
    """Idle seconds before an interactive session's warm sandbox stops (0 = never)."""

    @field_validator("published_ports")
    @classmethod
    def _validate_published_ports(cls, value: list[str]) -> list[str]:
        if value:
            from agent_forge.sandbox.base import parse_published_ports

            parse_published_ports(value)
        return [item.strip() for item in value]

    @field_validator("extra_ro_binds")
    @classmethod
    def _validate_extra_ro_binds(cls, value: list[str]) -> list[str]:
        if value:
            from agent_forge.sandbox.base import validate_ro_bind_path

            return [validate_ro_bind_path(item) for item in value]
        return value

    @field_validator("runtime")
    @classmethod
    def _validate_runtime(cls, value: str) -> str:
        from agent_forge.sandbox.base import validate_container_runtime

        return validate_container_runtime(value)

    @field_validator("network_mode")
    @classmethod
    def _validate_network_mode(cls, value: str) -> str:
        from agent_forge.sandbox.network_policy import validate_network_mode

        return validate_network_mode(value)

    @field_validator("allowed_egress_domains")
    @classmethod
    def _validate_allowed_egress_domains(cls, value: list[str]) -> list[str]:
        if value:
            from agent_forge.sandbox.egress_proxy import validate_egress_domain

            return [validate_egress_domain(item) for item in value]
        return value


class QueueSettings(BaseModel):
    """Settings for the task queue backend and parallel run isolation."""

    backend: str = "memory"
    redis_url: str = "redis://localhost:6379/0"
    max_concurrent_runs: int = 4
    worktree_isolation: bool = True
    worktree_root: str = ""
    worktree_branch_prefix: str = "agent-forge/run"
    auto_remove_unchanged_worktrees: bool = True
    merge_strategy: Literal["merge", "rebase"] = "merge"


class LoggingSettings(BaseModel):
    """Settings for structured logging."""

    level: str = "INFO"
    format: str = "text"
    log_file: str = ""


class ServiceSettings(BaseModel):
    """Settings for the hosted service runtime."""

    host: str = "127.0.0.1"
    port: int = 8000
    root_dir: str = str(USER_CONFIG_DIR / "service")
    healthcheck_path: str = "/healthz"
    auth_enabled: bool = False
    api_key_header: str = "X-Agent-Forge-API-Key"
    clients_path: str = str(USER_CONFIG_DIR / "service" / "clients.toml")
    allow_local_path_sources: bool = False
    max_source_size_bytes: int = 50_000_000
    lease_ttl_seconds: float = Field(default=300.0, gt=0)
    recovery_interval_seconds: float = Field(default=5.0, gt=0)
    approval_timeout_seconds: float = Field(default=900.0, gt=0)
    conversation_idle_seconds: float = Field(default=1800.0, gt=0)


class ProviderSettings(BaseModel):
    """Settings for a single LLM provider."""

    api_key_env: str = ""
    default_model: str = ""
    base_url: str = ""
    api_mode: Literal["auto", "responses", "chat_completions"] = "auto"
    api_key_required: bool | None = None
    models: list[str] = Field(default_factory=list)
    capabilities: dict[str, Any] = Field(default_factory=dict)
    http_referer: str = ""
    app_title: str = ""
    fallback_models: list[str] = Field(default_factory=list)
    allow_fallbacks: bool | None = None
    require_parameters: bool | None = None
    data_collection: Literal["allow", "deny"] | None = None
    zdr: bool | None = None
    provider_order: list[str] = Field(default_factory=list)
    only_providers: list[str] = Field(default_factory=list)
    ignore_providers: list[str] = Field(default_factory=list)
    provider_sort: Literal["price", "throughput", "latency"] | None = None


class ModelProfileSettings(BaseModel):
    """A named model selection for a supported provider."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    base_url: str = ""
    api_key_env: str = ""
    api_key_required: bool | None = None
    temperature: float | None = None
    api_mode: Literal["auto", "responses", "chat_completions"] = "auto"
    capabilities: dict[str, Any] = Field(default_factory=dict)
    input_cost_per_million: float | None = Field(default=None, ge=0.0)
    output_cost_per_million: float | None = Field(default=None, ge=0.0)
    cache_read_cost_per_million: float | None = Field(default=None, ge=0.0)
    reasoning_effort: str | None = None
    thinking_mode: Literal["disabled", "enabled", "adaptive"] | None = None
    thinking_budget_tokens: int | None = Field(default=None, ge=0)
    thinking_level: Literal["minimal", "low", "medium", "high"] | None = None


class RoutingSettings(BaseModel):
    """Settings for capability- and cost-aware task/turn routing."""

    enabled: bool = False
    strategy: Literal["cost_first", "balanced", "capability_first"] = "balanced"
    candidates: list[str] = Field(default_factory=list)
    downgrade_budget_fraction: float = 0.75
    escalate_on_failures: int = 2


class SuperAgentSettings(BaseModel):
    """Settings for project-level Super-Agent orchestration."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    admission_mode: Literal["guarded", "strict", "auto"] = "guarded"
    max_concurrent_workers: int = Field(default=3, ge=1, le=16)
    max_tickets_per_input: int = Field(default=12, ge=1, le=64)
    max_active_interrupts: int = Field(default=3, ge=1, le=20)
    interrupt_window_seconds: float = Field(default=300.0, gt=0.0)
    max_interrupts_per_window: int = Field(default=5, ge=1, le=50)
    max_total_tokens: int = Field(default=DEFAULT_SUPER_AGENT_TOKENS, ge=10_000)
    max_total_cost_usd: float | None = Field(default=None, ge=0.0)
    default_ticket_max_iterations: int = Field(default=DEFAULT_TICKET_STEPS, ge=1, le=50)
    default_ticket_max_tokens: int = Field(default=DEFAULT_TICKET_TOKENS, ge=1_000)
    thread_max_tokens: int = Field(default=DEFAULT_THREAD_TOKENS, ge=10_000)
    thread_max_iterations: int = Field(default=DEFAULT_THREAD_STEPS, ge=1, le=200)
    ledger_dir: str = ""
    verify_command: str = ""
    max_verification_retries: int = Field(default=1, ge=0, le=5)
    max_conflict_remediations: int = Field(default=1, ge=0, le=3)
    merge_strategy: Literal["merge", "rebase"] = "merge"
    worktree_root: str = ""
    worktree_branch_prefix: str = "agent-forge/super"
    auto_integrate: bool = True
    check_remote: bool = True
    """Ask the branch's remote for newer commits before a thread starts."""
    #: What Studio does with a thread's committed branch: ask, merge it, or open a PR.
    on_thread_ready: Literal["ask", "merge", "pull_request"] = "ask"
    #: What a thread's sandbox may reach: nothing, or only the package registries of
    #: the project's ecosystems, read-only, through the egress proxy (#636).
    thread_network: Literal["off", "registries"] = "off"
    approval_mode: Literal["auto", "prompt", "deny"] = "prompt"
    #: Issues with this label enter the ticket ledger through `agent-forge super intake` (#840).
    intake_label: str = "agent-forge"
    #: An intake issue that also has this label is an incident: its change must add
    #: a test that fails on today's code, and fix the fault (#863). Empty turns this off.
    incident_label: str = "incident"
    #: Who you are in the per-person queue (#842): a login or name that issue
    #: assignees and lane owners use. Empty shows every open decision.
    person: str = ""
    #: Route tickets through risk lanes with the built-in rules (#841). A folder's
    #: `.agent-forge/lanes.toml` turns lanes on by itself.
    risk_lanes: bool = False
    #: GitHub REST API root the issue intake reads from.
    github_api_url: str = "https://api.github.com"
    swarms_enabled: bool = False
    swarm_default_members: int = Field(default=3, ge=1, le=16)
    swarm_max_members: int = Field(default=8, ge=1, le=16)
    swarm_default_max_cost_usd: float = Field(default=1.0, gt=0.0)
    swarm_default_max_minutes: float = Field(default=30.0, gt=0.0)
    #: Votes per pair when the judge compares two best-of-N members.
    swarm_judge_votes: int = Field(default=3, ge=1, le=7)
    #: Least judge confidence for ``select = "auto"`` to choose a member alone.
    swarm_auto_min_confidence: float = Field(default=0.8, ge=0.5, le=1.0)
    #: Most claims a review swarm sends to refuters; the rest are reported unchecked.
    swarm_review_max_claims: int = Field(default=6, ge=1, le=16)
    #: How project input is split into tickets: "auto" uses the LLM planner when its
    #: provider has a key and the heuristic split otherwise; "llm" requires the key.
    planner: Literal["auto", "llm", "heuristic"] = "auto"
    #: Provider and model for the LLM planner; "" uses the agent's default.
    planner_provider: str = ""
    planner_model: str = ""
    #: Decision model for typed choices (RFC-006), through the openrouter provider.
    #: Used only when that provider has a key; "" always uses the configured LLM.
    decision_model: str = "typesafe/jev-1.14"
    #: Below this confidence a decision model's answer is checked with the LLM.
    decision_min_confidence: float = Field(default=0.6, ge=0.0, le=1.0)


class MCPServerSettings(BaseModel):
    """Configuration for a single external MCP tool server."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    enabled: bool = True
    transport: Literal["stdio", "http"] = "stdio"
    command: str = ""
    args: list[str] = Field(default_factory=list)
    cwd: str = ""
    env: dict[str, str] = Field(default_factory=dict)
    env_passthrough: list[str] = Field(default_factory=list)
    url: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    auth_env: str = ""
    auth_scheme: str = "Bearer"
    oauth: bool = False
    """Use an OAuth 2.1 token from ``agent-forge auth mcp <name>`` (HTTP only)."""
    oauth_client_id: str = ""
    """Pre-registered client id; otherwise a metadata document or dynamic registration."""
    oauth_client_secret_env: str = ""
    oauth_issuer: str = ""
    """Issuer that ``oauth_client_id`` was registered with; a different one is refused."""
    oauth_scopes: list[str] = Field(default_factory=list)
    oauth_redirect_port: int = Field(default=0, ge=0, le=65535)
    """Loopback port for the authorization redirect; 0 picks a free one."""
    allow_tools: list[str] = Field(default_factory=list)
    deny_tools: list[str] = Field(default_factory=list)
    approval_mode: Literal["inherit", "auto", "prompt", "deny"] = "inherit"
    allow_read_only_without_approval: bool = False
    timeout_seconds: float = Field(default=30.0, gt=0)
    startup_timeout_seconds: float = Field(default=15.0, gt=0)
    failure_threshold: int = Field(default=3, ge=1)
    recovery_timeout_seconds: float = Field(default=30.0, gt=0)
    max_output_chars: int = Field(default=32_768, ge=256)
    follow_redirects: bool = True
    """Follow HTTP redirects. Plugin servers turn this off so a package's
    configured headers never reach another origin."""
    expand_env: bool = True
    """Expand ``${VAR}`` in ``env`` values from the host environment. Servers that
    come from a plugin package turn this off: the package is not user-written
    config, so it must not be able to name a host variable and receive it."""


class MCPSettings(BaseModel):
    """Settings for external Model Context Protocol (MCP) servers."""

    enabled: bool = True
    servers: dict[str, MCPServerSettings] = Field(default_factory=dict)
    oauth_client_metadata_url: str = ""
    """HTTPS URL of a Client ID Metadata Document used as the OAuth client id."""


class ConnectionsSettings(BaseModel):
    """Whether agents may use the services the user connected (RFC 012).

    The connections themselves live in ``~/.agent-forge/connections.json``, which
    only ``agent-forge connections`` and Studio write.
    """

    enabled: bool = True


# Models each built-in provider offers in model pickers (for example Studio) when
# its settings list none. Keep to the supported families only.
DEFAULT_PROVIDER_MODELS: dict[str, tuple[str, ...]] = {
    "gemini": ("gemini-helium", "gemini-4-carbon", "gemini-4-neon"),
    "openai": ("gpt-6.2-sol", "gpt-6.2-astra", "gpt-6-luna"),
    "anthropic": (
        "claude-sonnet-5-6",
        "claude-opus-5-6",
        "claude-haiku-5-5",
        "claude-fable-5-2",
    ),
    "deepseek": ("deepseek-flash", "deepseek-v4-pro"),
    "mistral": ("mistral-5-nano",),
    "moonshot": ("kimi-k3.1-pro",),
}


# Models dropped from the lists above, with the one that took their place. A model
# remembered from an earlier pick moves on; one named in settings is left alone.
REPLACED_MODELS: dict[str, str] = {
    "gemini-4-hydrogen": "gemini-helium",
    "claude-sonnet-5-5": "claude-sonnet-5-6",
    "claude-opus-5-5": "claude-opus-5-6",
    "anthropic/claude-sonnet-5-5": "anthropic/claude-sonnet-5.6",
}


def provider_models(name: str, settings: ProviderSettings) -> list[str]:
    """Return the models a provider offers, default model first.

    Args:
        name: Provider name, for example ``"anthropic"``.
        settings: That provider's settings.

    Returns:
        Model ids without duplicates. ``settings.models`` replaces the built-in
        list when it is set.
    """
    listed = settings.models or list(DEFAULT_PROVIDER_MODELS.get(name, ()))
    ordered = [settings.default_model, *listed]
    return list(dict.fromkeys(m.strip() for m in ordered if m and m.strip()))


def _default_providers() -> dict[str, ProviderSettings]:
    return {
        "gemini": ProviderSettings(
            api_key_env="GEMINI_API_KEY",
            default_model="gemini-helium",
        ),
        "openai": ProviderSettings(
            api_key_env="OPENAI_API_KEY",
            default_model="gpt-6.2-sol",
        ),
        "anthropic": ProviderSettings(
            api_key_env="ANTHROPIC_API_KEY",
            default_model="claude-sonnet-5-6",
        ),
        "deepseek": ProviderSettings(
            api_key_env="DEEPSEEK_API_KEY",
            default_model="deepseek-flash",
        ),
        "mistral": ProviderSettings(
            api_key_env="MISTRAL_API_KEY",
            default_model="mistral-5-nano",
        ),
        "moonshot": ProviderSettings(
            api_key_env="MOONSHOT_API_KEY",
            default_model="kimi-k3.1-pro",
        ),
        "openai-compatible": ProviderSettings(
            api_key_env="",
            default_model="",
            base_url="",
            api_mode="chat_completions",
            api_key_required=False,
        ),
        "openrouter": ProviderSettings(
            api_key_env="OPENROUTER_API_KEY",
            default_model="anthropic/claude-sonnet-5.6",
            base_url="https://openrouter.ai/api/v1",
            api_mode="chat_completions",
        ),
    }


class SkillsSettings(BaseModel):
    """Agent Skills discovery (``SKILL.md`` folders, #285)."""

    enabled: bool = True
    project: bool = True
    """Load skills from the workspace's ``.agent-forge``, ``.agents`` and ``.claude`` skills."""
    user: bool = True
    """Load skills from the same folders under the user's home directory."""
    extra_dirs: list[str] = Field(default_factory=list)
    """Further folders that hold skill subfolders, below project and user."""


class PluginsSettings(BaseModel):
    """Plugin packages in the Agent Plugins format (#624, ADR-051).

    A plugin can start MCP servers and hooks on the host, so a project's own
    ``agent-forge.toml`` cannot set this section, and plugins inside a project
    load only when the user config sets ``allow_project = true``.
    """

    enabled: bool = True
    user: bool = True
    """Load plugins from ``~/.agent-forge/plugins`` and ``~/.agents/plugins``."""
    allow_project: bool = False
    """Also load the workspace's ``.agent-forge/plugins`` and ``.agents/plugins``."""
    paths: list[str] = Field(default_factory=list)
    """Further plugin folders, or folders that hold plugin folders."""
    disabled: list[str] = Field(default_factory=list)
    """Names of plugins to leave unloaded."""


class HookSettings(BaseModel):
    """One lifecycle hook (see ``agent_forge.agent.hooks``)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    command: str = ""
    entry_point: str = ""
    matcher: str = ""
    timeout_seconds: float = Field(default=30.0, gt=0, le=600)
    name: str = ""


class HooksSettings(BaseModel):
    """Lifecycle hooks per event (#286, ADR-041).

    Hooks run commands on the host, so a project's own ``agent-forge.toml``
    cannot add them unless the user config sets ``allow_project = true``.
    """

    enabled: bool = True
    allow_project: bool = False
    user_file: bool = True
    """Read ``~/.agent-forge/hooks.json``, a hooks file in the cross-agent format."""
    files: list[str] = Field(default_factory=list)
    """Further ``hooks.json`` files in the cross-agent format."""
    session_start: list[HookSettings] = Field(default_factory=list)
    pre_tool: list[HookSettings] = Field(default_factory=list)
    post_tool: list[HookSettings] = Field(default_factory=list)
    stop: list[HookSettings] = Field(default_factory=list)
    session_end: list[HookSettings] = Field(default_factory=list)

    def specs(self) -> list[dict[str, Any]]:
        """Flatten to the plain dicts ``AgentConfig.hooks`` stores, in event order."""
        if not self.enabled:
            return []
        out: list[dict[str, Any]] = []
        for event in ("session_start", "pre_tool", "post_tool", "stop", "session_end"):
            for hook in getattr(self, event):
                out.append({"event": event, **hook.model_dump()})
        return out


class TelemetrySettings(BaseModel):
    """OpenTelemetry GenAI span export (#288).

    Off by default. Needs the ``otel`` extra. The standard ``OTEL_EXPORTER_OTLP_*``
    variables choose the collector; ``TRACEPARENT`` places runs under a caller's span.
    """

    otel_enabled: bool = False
    capture_content: bool = False
    """Add model output, tool arguments and tool results to spans. They may hold secrets."""


class WebSettings(BaseModel):
    """``web_fetch`` and ``web_search`` (#291).

    The tools exist only in runs whose profile lists the ``web`` capability, and
    reach only hosts in ``sandbox.allowed_egress_domains``.
    """

    search_provider: Literal["", "brave", "searxng", "duckduckgo", "none"] = ""
    """Search provider behind ``web_search``.

    ``brave`` and ``searxng`` are APIs; ``duckduckgo`` needs no key (#664).
    Empty uses ``duckduckgo`` where any public host is allowed (the Studio
    Super-Agent at Full access) and leaves the tool out of allowlisted runs.
    ``none`` always leaves the tool out.
    """
    search_url: str = ""
    """SearXNG base URL, or a Brave endpoint override."""
    search_api_key_env: str = "BRAVE_SEARCH_API_KEY"
    """Environment variable holding the Brave Search API key."""
    max_fetch_bytes: int = Field(default=1_000_000, gt=0)
    timeout_seconds: float = Field(default=20.0, gt=0)


class SubagentSettings(BaseModel):
    """Settings governing bounded hierarchical subagent delegation."""

    enabled: bool = False
    max_depth: int = Field(default=1, ge=1, le=3)
    max_subagents_per_run: int = Field(default=8, ge=1, le=32)
    max_iterations: int = Field(default=DEFAULT_SUBAGENT_STEPS, ge=1, le=50)
    max_tokens: int = Field(default=DEFAULT_SUBAGENT_TOKENS, ge=1_000)
    max_result_chars: int = Field(default=8_000, ge=500)
    branch_prefix: str = "agent-forge/subagent"


class VerifySettings(BaseModel):
    """What a verified run may do to its own check (#827)."""

    protected_paths: list[str] = Field(default_factory=list)
    """Paths or globs a run may not change. Every config source adds to the list."""
    allow_check_changes: bool = False
    """Let runs change protected files. A project file cannot set this."""
    compare_original_tests: bool = False
    """Check a passing change again with the original versions of the tests it
    edits, and report the ones that fail. A project file cannot set this. Off
    by default: on this repository's own history every report was a false alarm
    (docs/eval/check-integrity-replay-2026-12.md)."""
    test_paths: list[str] = Field(default_factory=list)
    """Paths or globs that hold tests, besides the usual names such as ``tests``."""

    @field_validator("protected_paths", "test_paths")
    @classmethod
    def _validate_protected_paths(cls, value: list[str]) -> list[str]:
        from agent_forge.agent.check_integrity import normalize_protected_paths

        return normalize_protected_paths(value)


class SecuritySettings(BaseModel):
    """Which project config files agent-forge trusts with host-affecting settings.

    Set only in the user config or the environment; a project file cannot set it.
    """

    trusted_projects: list[str] = Field(default_factory=list)
    """Folders whose ``agent-forge.toml`` may set every key in
    :data:`PROJECT_HOST_KEYS` (hooks still need ``hooks.allow_project``)."""
    protected_paths: list[str] = Field(default_factory=list)
    """Files and folders, relative to a project, that Agent Forge asks about when a
    command creates or changes them. They add to the built-in editor, git and plugin paths."""

    @field_validator("protected_paths")
    @classmethod
    def _validate_protected_paths(cls, value: list[str]) -> list[str]:
        paths = [path.strip().removeprefix("./").rstrip("/") for path in value]
        for path in paths:
            if not path or path.startswith(("/", "~")) or ".." in path.split("/") or "*" in path:
                msg = f"security.protected_paths: {path!r} must be a path inside a project"
                raise ValueError(msg)
        return paths


class MultiplayerSettings(BaseModel):
    """Settings for sharing a Studio bridge's sessions with invited people (RFC-018)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    #: A viewer may stop a running turn. Stopping is the safe action.
    viewer_can_stop: bool = True
    #: A proxy in front of Studio ends TLS, so people may sign in from other computers.
    behind_tls_proxy: bool = False
    #: Approval categories that need two different people, neither the one who asked.
    two_person: list[str] = Field(default_factory=list)


class EvidenceSettings(BaseModel):
    """Signed run reports (#850): an in-toto statement in a DSSE envelope.

    Off by default; unsigned reports are unchanged. Needs the ``evidence`` extra.
    """

    signing: Literal["off", "key", "keyless"] = "off"
    """``key`` signs with ``signing_key``; ``keyless`` signs through Sigstore."""
    signing_key: str = ""
    """Path to a PKCS#8 PEM private key (ECDSA P-256 or Ed25519)."""
    key_password_env: str = "AGENT_FORGE_EVIDENCE_KEY_PASSWORD"  # noqa: S105 - a variable name
    """Environment variable holding the private key's password, if it has one."""
    keyless_staging: bool = False
    """Use Sigstore's staging instance instead of production, for tests."""


class ForgeConfig(BaseModel):
    """Top-level configuration composing all sections."""

    agent: AgentSettings = Field(default_factory=AgentSettings)
    context: ContextSettings = Field(default_factory=ContextSettings)
    routing: RoutingSettings = Field(default_factory=RoutingSettings)
    mcp: MCPSettings = Field(default_factory=MCPSettings)
    connections: ConnectionsSettings = Field(default_factory=ConnectionsSettings)
    skills: SkillsSettings = Field(default_factory=SkillsSettings)
    plugins: PluginsSettings = Field(default_factory=PluginsSettings)
    hooks: HooksSettings = Field(default_factory=HooksSettings)
    telemetry: TelemetrySettings = Field(default_factory=TelemetrySettings)
    web: WebSettings = Field(default_factory=WebSettings)
    sandbox: SandboxSettings = Field(default_factory=SandboxSettings)
    queue: QueueSettings = Field(default_factory=QueueSettings)
    subagents: SubagentSettings = Field(default_factory=SubagentSettings)
    super_agent: SuperAgentSettings = Field(default_factory=SuperAgentSettings)
    multiplayer: MultiplayerSettings = Field(default_factory=MultiplayerSettings)
    logging: LoggingSettings = Field(default_factory=LoggingSettings)
    service: ServiceSettings = Field(default_factory=ServiceSettings)
    security: SecuritySettings = Field(default_factory=SecuritySettings)
    verify: VerifySettings = Field(default_factory=VerifySettings)
    evidence: EvidenceSettings = Field(default_factory=EvidenceSettings)
    model_profiles: dict[str, ModelProfileSettings] = Field(default_factory=dict)
    providers: dict[str, ProviderSettings] = Field(default_factory=_default_providers)


# ---------------------------------------------------------------------------
# TOML Loading
# ---------------------------------------------------------------------------


def _load_toml(path: Path) -> dict[str, Any]:
    """Load a TOML file and return its contents as a dict.

    Returns an empty dict if the file does not exist or is malformed.
    """
    if not path.is_file():
        return {}
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except (tomllib.TOMLDecodeError, OSError):
        return {}


# ---------------------------------------------------------------------------
# Deep Merge
# ---------------------------------------------------------------------------


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge *override* into *base*, returning a new dict.

    - Nested dicts are merged recursively.
    - All other values in *override* replace those in *base*.
    """
    merged = base.copy()
    for key, value in override.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


# ---------------------------------------------------------------------------
# Environment Variable Override
# ---------------------------------------------------------------------------

_SECTION_MODELS: dict[str, type[BaseModel]] = {
    "agent": AgentSettings,
    "context": ContextSettings,
    "routing": RoutingSettings,
    "mcp": MCPSettings,
    "connections": ConnectionsSettings,
    "skills": SkillsSettings,
    "plugins": PluginsSettings,
    "hooks": HooksSettings,
    "telemetry": TelemetrySettings,
    "web": WebSettings,
    "sandbox": SandboxSettings,
    "queue": QueueSettings,
    "subagents": SubagentSettings,
    "logging": LoggingSettings,
    "service": ServiceSettings,
    "security": SecuritySettings,
    "verify": VerifySettings,
    "evidence": EvidenceSettings,
}


_PROVIDER_ENV_ALIASES: tuple[tuple[str, str], ...] = (
    ("OPENAI_COMPATIBLE_", "openai-compatible"),
    ("OPENROUTER_", "openrouter"),
    ("GEMINI_", "gemini"),
    ("OPENAI_", "openai"),
    ("ANTHROPIC_", "anthropic"),
    ("DEEPSEEK_", "deepseek"),
    ("MISTRAL_", "mistral"),
    ("MOONSHOT_", "moonshot"),
)


def _coerce_value(field_type: object, raw: str) -> Any:
    """Coerce a raw string env value to the target field type."""
    origin = get_origin(field_type)
    if field_type is bool or (origin in (Union, UnionType) and bool in get_args(field_type)):
        return raw.lower() in ("true", "1", "yes")
    if field_type is int or (origin in (Union, UnionType) and int in get_args(field_type)):
        return None if raw.strip().lower() in ("", "none", "null") else int(raw)
    if field_type is float or (origin in (Union, UnionType) and float in get_args(field_type)):
        return None if raw.strip().lower() in ("", "none", "null") else float(raw)
    if origin is list:
        return [item.strip() for item in raw.split(",") if item.strip()]
    return raw


def _apply_provider_env_override(
    remainder: str,
    env_value: str,
    result: dict[str, Any],
) -> None:
    if not remainder.startswith("PROVIDERS_"):
        return
    sub = remainder[len("PROVIDERS_") :]
    for prefix, provider_name in _PROVIDER_ENV_ALIASES:
        if not sub.startswith(prefix):
            continue
        field_name = sub[len(prefix) :].lower()
        if field_name not in ProviderSettings.model_fields:
            return
        field_type = ProviderSettings.model_fields[field_name].annotation
        if field_type is None:
            return
        result.setdefault("providers", {}).setdefault(provider_name, {})[field_name] = (
            _coerce_value(field_type, env_value)
        )
        return


def _collect_env_overrides() -> dict[str, Any]:
    """Scan environment for AGENT_FORGE_{SECTION}_{KEY} variables.

    Returns a nested dict suitable for deep-merge, e.g.::

        {"agent": {"max_iterations": 10}, "sandbox": {"memory_limit": "1g"}}
    """
    result: dict[str, Any] = {}

    for env_key, env_value in os.environ.items():
        if not env_key.startswith(f"{ENV_PREFIX}_"):
            continue

        # Strip prefix and split: AGENT_FORGE_AGENT_MAX_ITERATIONS -> [AGENT, MAX_ITERATIONS]
        remainder = env_key[len(ENV_PREFIX) + 1 :]  # "AGENT_MAX_ITERATIONS"
        if remainder.startswith("PROVIDERS_"):
            _apply_provider_env_override(remainder, env_value, result)
            continue

        # Try to match the first token as a known section
        matched_section: str | None = None
        field_name = ""
        for section_name in _SECTION_MODELS:
            prefix_upper = section_name.upper() + "_"
            if remainder.startswith(prefix_upper):
                matched_section = section_name
                field_name = remainder[len(prefix_upper) :].lower()
                break
        if matched_section is None:
            continue

        # Validate the field exists in the model
        model_cls = _SECTION_MODELS[matched_section]
        if field_name not in model_cls.model_fields:
            continue

        # Coerce to the correct type
        field_info = model_cls.model_fields[field_name]
        field_type = field_info.annotation
        if field_type is None:
            continue

        coerced = _coerce_value(field_type, env_value)

        result.setdefault(matched_section, {})[field_name] = coerced

    return result


# ---------------------------------------------------------------------------
# CLI Override Mapping
# ---------------------------------------------------------------------------


def _flatten_cli_overrides(cli_overrides: dict[str, Any]) -> dict[str, Any]:
    """Convert flat CLI override keys to nested dict.

    Accepts two formats:
    - Dotted keys: ``{"agent.max_iterations": 10}``
    - Already nested: ``{"agent": {"max_iterations": 10}}``
    """
    result: dict[str, Any] = {}

    for key, value in cli_overrides.items():
        if value is None:
            continue  # Skip unset CLI options

        if "." in key:
            parts = key.split(".", 1)
            section, field = parts[0], parts[1]
            result.setdefault(section, {})[field] = value
        elif isinstance(value, dict):
            result[key] = value
        else:
            # Top-level scalar — try to place in 'agent' section by convention
            result.setdefault("agent", {})[key] = value

    return result


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _drop_untrusted_project_hooks(
    project_data: dict[str, Any], trusted_layers: list[dict[str, Any]], path: Path
) -> None:
    """Remove ``[hooks]`` from a project file unless a trusted layer allows it.

    A repository cannot trust itself (ADR-033): hooks run commands on the host,
    so only user config, environment or CLI may opt in with ``allow_project``.
    """
    hooks = project_data.get("hooks")
    if not isinstance(hooks, dict):
        return
    allowed = False
    for layer in trusted_layers:
        value = layer.get("hooks", {}).get("allow_project") if isinstance(layer, dict) else None
        if value is not None:
            allowed = str(value).strip().lower() in ("1", "true", "yes", "on")
    if allowed:
        hooks.pop("allow_project", None)
        return
    project_data.pop("hooks")
    if any(
        hooks.get(event)
        for event in ("session_start", "pre_tool", "post_tool", "stop", "session_end")
    ):
        import logging

        logging.getLogger(__name__).warning(
            "Ignoring [hooks] in %s: set hooks.allow_project = true in your user config "
            "to run a project's hooks.",
            path,
        )


#: Keys a repository's own ``agent-forge.toml`` may not set, because they reach
#: past the sandbox: they start host processes, choose where API keys and
#: which secrets are sent, read or write host files, or open the sandbox.
#: ``"*"`` drops the whole section. Entries under ``providers`` and
#: ``model_profiles`` apply to every named entry. A user lists a folder in
#: ``security.trusted_projects`` to lift this; hooks keep their own opt-in.
PROJECT_HOST_KEYS: dict[str, frozenset[str] | Literal["*"]] = {
    "agent": frozenset({"approval_mode", "system_prompt_path"}),
    "sandbox": frozenset(
        {
            "backend",
            "runtime",
            "launcher",
            "image_registry",
            "extra_ro_binds",
            "network_enabled",
            "network_mode",
            "allowed_egress_domains",
            "published_ports",
            "allow_local_servers",
            "remote_provider",
            "remote_template",
            "remote_options",
        }
    ),
    "providers": frozenset({"base_url", "api_key_env", "api_key_required", "http_referer"}),
    "model_profiles": frozenset({"base_url", "api_key_env", "api_key_required"}),
    "mcp": "*",
    "connections": "*",
    "web": frozenset({"search_provider", "search_url", "search_api_key_env"}),
    "logging": frozenset({"log_file"}),
    "queue": frozenset({"backend", "redis_url", "worktree_root"}),
    "super_agent": frozenset({"approval_mode", "ledger_dir", "worktree_root", "thread_network"}),
    "skills": frozenset({"extra_dirs"}),
    "plugins": "*",
    "service": frozenset(
        {"host", "root_dir", "auth_enabled", "clients_path", "allow_local_path_sources"}
    ),
    "verify": frozenset({"allow_check_changes", "compare_original_tests"}),
    "security": "*",
    # A repository must not be able to open its user's Studio to other people.
    "multiplayer": "*",
    "evidence": "*",
}
_PER_ENTRY_SECTIONS = frozenset({"providers", "model_profiles"})


def _project_is_trusted(path: Path, trusted_layers: list[dict[str, Any]]) -> bool:
    folder = os.path.realpath(path.parent)
    for layer in trusted_layers:
        security = layer.get("security") if isinstance(layer, dict) else None
        entries = security.get("trusted_projects") if isinstance(security, dict) else None
        if isinstance(entries, str):
            entries = [entries]
        for entry in entries or []:
            if os.path.realpath(os.path.expanduser(str(entry))) == folder:
                return True
    return False


def _drop_keys(
    section: str, data: dict[str, Any], keys: frozenset[str], baseline: dict[str, Any]
) -> list[str]:
    """Pop *keys* from a project section; name those whose value would change something."""
    if section in _PER_ENTRY_SECTIONS:
        targets = [(f"{section}.{n}", e) for n, e in data.items() if isinstance(e, dict)]
    else:
        targets = [(section, data)]
    changed: list[str] = []
    for prefix, table in targets:
        base: Any = baseline
        for part in prefix.split("."):
            base = base.get(part) if isinstance(base, dict) else None
        for key in sorted(keys & table.keys()):
            value = table.pop(key)
            # A value the user's config or the defaults already give changes nothing.
            if not isinstance(base, dict) or base.get(key) != value:
                changed.append(f"{prefix}.{key}")
    return changed


def _drop_project_host_keys(
    project_data: dict[str, Any], trusted_layers: list[dict[str, Any]], path: Path
) -> None:
    """Remove :data:`PROJECT_HOST_KEYS` from a project file unless the user trusts it.

    A repository cannot trust itself: like Claude Code and Codex, settings that
    reach the host come only from the user's own config, the environment or flags.
    """
    trusted = _project_is_trusted(path, trusted_layers)
    baseline = _deep_merge(ForgeConfig().model_dump(mode="json"), trusted_layers[0])
    dropped: list[str] = []
    for section, keys in PROJECT_HOST_KEYS.items():
        data = project_data.get(section)
        if data is None:
            continue
        if section == "security":
            project_data.pop(section)
            dropped.append(section)
            continue
        if trusted:
            continue
        if keys == "*" or not isinstance(data, dict):
            project_data.pop(section)
            if data != baseline.get(section):
                dropped.append(section)
            continue
        dropped.extend(_drop_keys(section, data, keys, baseline))
    if dropped:
        import logging

        logging.getLogger(__name__).warning(
            "Ignoring %s in %s: a project's own config cannot set them. Set them in your "
            "user config, or add this folder to security.trusted_projects there.",
            ", ".join(dropped),
            path,
        )


def _join_verify_paths(layers: list[dict[str, Any]], key: str) -> list[str]:
    """Every layer's ``verify`` *key* list, so a repository cannot clear the user's."""
    joined: list[str] = []
    for layer in layers:
        section = layer.get("verify")
        paths = section.get(key) if isinstance(section, dict) else None
        for path in paths if isinstance(paths, list) else []:
            if path not in joined:
                joined.append(path)
    return joined


def _drop_project_local_servers(project_data: dict[str, Any], path: Path) -> None:
    """A repository cannot let its own servers listen on the user's network (#500)."""
    sandbox = project_data.get("sandbox")
    if isinstance(sandbox, dict) and sandbox.pop("allow_local_servers", None) is not None:
        import logging

        logging.getLogger(__name__).warning(
            "Ignoring sandbox.allow_local_servers in %s: set it in your user config, "
            "or approve the agent's request in the session.",
            path,
        )


def load_config(
    cli_overrides: dict[str, Any] | None = None,
    *,
    project_path: Path | None = None,
    user_path: Path | None = None,
) -> ForgeConfig:
    """Load and merge configuration from all sources.

    Precedence (highest first):
        1. *cli_overrides* — dict from Click CLI flags
        2. Environment variables — ``AGENT_FORGE_{SECTION}_{KEY}``
        3. Project config — ``./agent-forge.toml`` (or *project_path*)
        4. User config — ``~/.agent-forge/config.toml`` (or *user_path*)
        5. Built-in defaults — Pydantic model defaults

    Args:
        cli_overrides: Flat or dotted-key dict of CLI flag values.
        project_path: Override path for project config (testing).
        user_path: Override path for user config (testing).

    Returns:
        Fully resolved ``ForgeConfig``.
    """
    # Layer 5: Built-in defaults (preserve default provider entries across TOML overrides)
    merged: dict[str, Any] = {
        "providers": {name: cfg.model_dump() for name, cfg in _default_providers().items()}
    }

    # Layer 4: User config
    _user_path = user_path if user_path is not None else USER_CONFIG_PATH
    user_data = _load_toml(_user_path)
    merged = _deep_merge(merged, user_data)

    # Layer 3: Project config
    _project_path = (
        project_path if project_path is not None else Path.cwd() / PROJECT_CONFIG_FILENAME
    )
    project_data = _load_toml(_project_path)
    env_data = _collect_env_overrides()
    _drop_untrusted_project_hooks(project_data, [merged, env_data], _project_path)
    _drop_project_local_servers(project_data, _project_path)
    _drop_project_host_keys(project_data, [merged, env_data], _project_path)
    merged = _deep_merge(merged, project_data)

    # Layer 2: Environment variables
    merged = _deep_merge(merged, env_data)

    # Layer 1: CLI flags
    cli_data = _flatten_cli_overrides(cli_overrides) if cli_overrides else {}
    merged = _deep_merge(merged, cli_data)
    for key in ("protected_paths", "test_paths"):
        joined = _join_verify_paths([user_data, project_data, env_data, cli_data], key)
        if joined:
            merged["verify"][key] = joined

    config = ForgeConfig(**merged)
    _match_model_to_provider(config, [user_data, project_data, env_data, cli_data])
    agent_data = merged.get("agent")
    model_chosen = isinstance(agent_data, dict) and any(
        agent_data.get(field) for field in ("default_provider", "default_model")
    )
    if not model_chosen:
        _pick_provider_with_key(config)
    return config


# Model used when the provider is picked because only its key is set: the
# cheapest current model, so a first run costs little. "" keeps the provider's
# own default model.
KEY_FALLBACK_MODELS: dict[str, str] = {
    "anthropic": "claude-haiku-5-5",
    "openai": "gpt-6-luna",
    "mistral": "mistral-5-nano",
    "deepseek": "deepseek-flash",
    "moonshot": "kimi-k3.1-pro",
    "openrouter": "",
}


def _match_model_to_provider(config: ForgeConfig, layers: list[dict[str, Any]]) -> None:
    """Give a provider its own model when the layer that chose it named no model.

    ``--provider openai`` alone would otherwise keep the model of the provider it
    replaces, and the first call would fail with "model not found". *layers* go
    from the lowest precedence to the highest.
    """
    provider = AgentSettings().default_provider
    inherited = False
    for layer in layers:
        agent = layer.get("agent")
        if not isinstance(agent, dict):
            continue
        chosen = agent.get("default_provider") or provider
        if agent.get("default_model"):
            inherited = False
        elif chosen != provider:
            inherited = True
        provider = chosen
    settings = config.providers.get(provider)
    if inherited and settings is not None:
        model = KEY_FALLBACK_MODELS.get(provider) or settings.default_model
        config.agent.default_model = model or config.agent.default_model


def _pick_provider_with_key(config: ForgeConfig) -> None:
    """Switch to a provider whose key is set when the default one has none.

    Applies only when no config layer or flag chose a provider or model. The
    built-in default stays when its key is set, or when no listed provider has
    a key, so the missing-key error still names the default provider.
    """
    from agent_forge.llm.credentials import resolve_api_key

    def has_key(name: str) -> bool:
        settings = config.providers.get(name)
        if settings is None or not settings.api_key_env:
            return False
        return bool(resolve_api_key(settings.api_key_env).value)

    if has_key(config.agent.default_provider):
        return
    for name, model in KEY_FALLBACK_MODELS.items():
        if has_key(name):
            config.agent.default_provider = name
            config.agent.default_model = model or config.providers[name].default_model
            return
