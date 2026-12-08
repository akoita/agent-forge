"""Versioned Pydantic v2 schema for declarative multi-agent ``system.yaml`` specifications."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

SYSTEM_API_VERSION: Literal["agent-forge.io/v1alpha1"] = "agent-forge.io/v1alpha1"

AgentRole = Literal["router", "worker", "verifier", "specialist"]
EdgeKind = Literal["handoff", "delegate", "verify", "escalate"]
TriggerKind = Literal["cli", "acp", "webhook", "github_event", "schedule"]


class SystemMetadata(BaseModel):
    """Identifying metadata for a declarative multi-agent system."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")
    version: str = Field(default="0.1.0", min_length=1, max_length=64)
    description: str = ""
    owner: str = ""
    labels: dict[str, str] = Field(default_factory=dict)


class ModelConfig(BaseModel):
    """Per-agent model and inference configuration."""

    model_config = ConfigDict(extra="forbid")

    provider: str = Field(default="gemini", min_length=1, max_length=64)
    model: str = Field(default="gemini-4-hydrogen", min_length=1, max_length=128)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    reasoning_effort: str | None = None
    fallback_models: list[str] = Field(default_factory=list)


class MemoryBinding(BaseModel):
    """Scoped memory binding attached to an agent node."""

    model_config = ConfigDict(extra="forbid")

    scope: Literal["none", "session", "repo", "shared"] = "repo"
    namespace: str = Field(default="default", min_length=1, max_length=64)
    read_only: bool = False
    max_entries: int = Field(default=200, ge=1, le=5000)


class ToolBindings(BaseModel):
    """Built-in tool, MCP server, and extension pack bindings per agent."""

    model_config = ConfigDict(extra="forbid")

    builtin: list[str] = Field(default_factory=list)
    mcp_servers: list[str] = Field(default_factory=list)
    extensions: list[str] = Field(default_factory=list)
    allow_tools: list[str] = Field(default_factory=list)
    deny_tools: list[str] = Field(default_factory=list)


class SandboxPolicy(BaseModel):
    """Compute and egress isolation policy for an agent sandbox."""

    model_config = ConfigDict(extra="forbid")

    backend: Literal["docker", "bwrap", "native"] = "docker"
    image: str = Field(default="agent-forge-sandbox:latest", min_length=1)
    network_enabled: bool = False
    allowed_egress_domains: list[str] = Field(default_factory=list)
    cpu_limit: float = Field(default=1.0, gt=0.0, le=32.0)
    memory_limit: str = Field(default="512m", min_length=2)
    timeout_seconds: int = Field(default=300, ge=10, le=7200)


class SecretRef(BaseModel):
    """Reference to a host-brokered secret environment variable."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    env_var: str = Field(pattern=r"^[A-Z][A-Z0-9_]{1,63}$")
    required: bool = True
    scope: Literal["host_only", "mcp_auth"] = "host_only"


class ApprovalPolicy(BaseModel):
    """Human-in-the-loop approval and escalation policy."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["auto", "prompt", "deny"] = "prompt"
    require_approval_for: list[str] = Field(default_factory=list)
    escalate_to: str | None = None


class AgentBudget(BaseModel):
    """Per-agent execution limits enforced at runtime."""

    model_config = ConfigDict(extra="forbid")

    max_iterations: int = Field(default=12, ge=1, le=100)
    max_tokens: int = Field(default=80_000, ge=1_000)
    max_cost_usd: float | None = Field(default=None, ge=0.0)
    max_duration_seconds: float | None = Field(default=None, gt=0.0)


class SystemBudget(BaseModel):
    """Aggregate system-wide token, spend, concurrency, and runtime budgets."""

    model_config = ConfigDict(extra="forbid")

    max_total_tokens: int = Field(default=400_000, ge=1_000)
    max_total_cost_usd: float | None = Field(default=None, ge=0.0)
    max_concurrent_agents: int = Field(default=4, ge=1, le=64)
    max_wall_clock_seconds: float = Field(default=900.0, gt=0.0)


class AgentSpec(BaseModel):
    """Single agent node within a multi-agent system topology."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")
    role: AgentRole
    description: str = ""
    instructions: str = ""
    profile_id: str | None = None
    model: ModelConfig = Field(default_factory=ModelConfig)
    memory: MemoryBinding = Field(default_factory=MemoryBinding)
    tools: ToolBindings = Field(default_factory=ToolBindings)
    sandbox: SandboxPolicy = Field(default_factory=SandboxPolicy)
    secrets: list[SecretRef] = Field(default_factory=list)
    approvals: ApprovalPolicy = Field(default_factory=ApprovalPolicy)
    budget: AgentBudget = Field(default_factory=AgentBudget)
    scope_globs: list[str] = Field(default_factory=list)
    verify_command: str = ""


class EdgeSpec(BaseModel):
    """Directed handoff, delegation, verification, or escalation edge."""

    model_config = ConfigDict(extra="forbid")

    source: str = Field(min_length=1)
    target: str = Field(min_length=1)
    kind: EdgeKind = "handoff"
    condition: str = ""
    max_hops: int = Field(default=3, ge=1, le=20)


class TriggerSpec(BaseModel):
    """Inbound event or schedule binding that activates the topology."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")
    kind: TriggerKind
    entry_agent: str = Field(min_length=1)
    enabled: bool = True
    schedule_cron: str = ""
    events: list[str] = Field(default_factory=list)
    webhook_path: str = ""
    secret_ref: str | None = None


class EvalContractSpec(BaseModel):
    """Minimum verification and safety contract checked before promotion."""

    model_config = ConfigDict(extra="forbid")

    verify_command: str = ""
    min_verified_rate: float = Field(default=1.0, ge=0.0, le=1.0)
    max_human_interrupts: int = Field(default=3, ge=0)
    require_clean_worktrees: bool = True


class MultiAgentSystemSpec(BaseModel):
    """Root specification parsed from a declarative ``system.yaml`` manifest."""

    model_config = ConfigDict(extra="forbid")

    api_version: Literal["agent-forge.io/v1alpha1"] = SYSTEM_API_VERSION
    kind: Literal["AgentSystem"] = "AgentSystem"
    metadata: SystemMetadata
    entry_agent: str = Field(min_length=1)
    agents: list[AgentSpec] = Field(min_length=1)
    edges: list[EdgeSpec] = Field(default_factory=list)
    triggers: list[TriggerSpec] = Field(default_factory=list)
    mcp_servers: dict[str, dict[str, Any]] = Field(default_factory=dict)
    memory_namespaces: list[str] = Field(default_factory=lambda: ["default"])
    budgets: SystemBudget = Field(default_factory=SystemBudget)
    eval_contract: EvalContractSpec = Field(default_factory=EvalContractSpec)


def parse_system_yaml(raw_yaml: str) -> MultiAgentSystemSpec:
    """Parse raw YAML text into a validated :class:`MultiAgentSystemSpec`."""
    data = yaml.safe_load(raw_yaml)
    if not isinstance(data, dict):
        msg = "system.yaml must contain a top-level YAML mapping"
        raise ValueError(msg)
    return MultiAgentSystemSpec.model_validate(data)


def load_system_spec(path: str | Path) -> MultiAgentSystemSpec:
    """Load and parse a ``system.yaml`` file from *path*."""
    file_path = Path(path)
    if not file_path.is_file():
        msg = f"System specification file not found: {file_path}"
        raise FileNotFoundError(msg)
    return parse_system_yaml(file_path.read_text(encoding="utf-8"))


def dump_system_yaml(spec: MultiAgentSystemSpec) -> str:
    """Serialize *spec* deterministically to YAML."""
    payload = spec.model_dump(mode="json")
    return yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)


def spec_digest(spec: MultiAgentSystemSpec) -> str:
    """Return a canonical SHA-256 hex digest for *spec*."""
    canonical = json.dumps(spec.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


__all__ = [
    "SYSTEM_API_VERSION",
    "AgentBudget",
    "AgentRole",
    "AgentSpec",
    "ApprovalPolicy",
    "EdgeKind",
    "EdgeSpec",
    "EvalContractSpec",
    "MemoryBinding",
    "ModelConfig",
    "MultiAgentSystemSpec",
    "SandboxPolicy",
    "SecretRef",
    "SystemBudget",
    "SystemMetadata",
    "ToolBindings",
    "TriggerKind",
    "TriggerSpec",
    "dump_system_yaml",
    "load_system_spec",
    "parse_system_yaml",
    "spec_digest",
]
