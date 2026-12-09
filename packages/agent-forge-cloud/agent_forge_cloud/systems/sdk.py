"""Thin typed Python SDK for authoring declarative multi-agent systems."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from agent_forge_cloud.systems.schema import (
    AgentBudget,
    AgentRole,
    AgentSpec,
    ApprovalPolicy,
    EdgeKind,
    EdgeSpec,
    EvalContractSpec,
    MemoryBinding,
    ModelConfig,
    MultiAgentSystemSpec,
    SandboxPolicy,
    SecretRef,
    SystemBudget,
    SystemMetadata,
    ToolBindings,
    TriggerKind,
    TriggerSpec,
    dump_system_yaml,
)
from agent_forge_cloud.systems.validator import (
    SystemValidationError,
    ValidationReport,
    validate_system,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


class SystemBuilder:
    """Fluent typed builder producing validated :class:`MultiAgentSystemSpec` manifests."""

    def __init__(
        self,
        name: str,
        *,
        version: str = "0.1.0",
        description: str = "",
        owner: str = "",
        labels: dict[str, str] | None = None,
    ) -> None:
        self._metadata = SystemMetadata(
            name=name,
            version=version,
            description=description,
            owner=owner,
            labels=dict(labels or {}),
        )
        self._entry_agent: str = ""
        self._agents: list[AgentSpec] = []
        self._edges: list[EdgeSpec] = []
        self._triggers: list[TriggerSpec] = []
        self._mcp_servers: dict[str, dict[str, Any]] = {}
        self._memory_namespaces: list[str] = ["default"]
        self._budgets = SystemBudget()
        self._eval_contract = EvalContractSpec()

    def set_entry_agent(self, agent_id: str) -> SystemBuilder:
        """Select the root entry agent invoked by inbound runs."""
        self._entry_agent = agent_id
        return self

    def add_memory_namespace(self, namespace: str) -> SystemBuilder:
        """Register a named scoped memory namespace."""
        if namespace not in self._memory_namespaces:
            self._memory_namespaces.append(namespace)
        return self

    def add_mcp_server(self, name: str, config: dict[str, Any]) -> SystemBuilder:
        """Register an MCP server binding available to system agents."""
        self._mcp_servers[name] = dict(config)
        return self

    def set_budgets(self, budgets: SystemBudget) -> SystemBuilder:
        """Override system-wide token, cost, concurrency, and wall-clock limits."""
        self._budgets = budgets
        return self

    def set_eval_contract(self, eval_contract: EvalContractSpec) -> SystemBuilder:
        """Configure the verification and gating contract evaluated before promotion."""
        self._eval_contract = eval_contract
        return self

    def add_agent(
        self,
        agent_id: str,
        *,
        role: AgentRole,
        description: str = "",
        instructions: str = "",
        profile_id: str | None = None,
        model: ModelConfig | None = None,
        memory: MemoryBinding | None = None,
        tools: ToolBindings | None = None,
        sandbox: SandboxPolicy | None = None,
        secrets: Sequence[SecretRef] = (),
        approvals: ApprovalPolicy | None = None,
        budget: AgentBudget | None = None,
        scope_globs: Sequence[str] = (),
        verify_command: str = "",
        entry: bool = False,
    ) -> SystemBuilder:
        """Add an :class:`AgentSpec` node to this system."""
        spec = AgentSpec(
            id=agent_id,
            role=role,
            description=description,
            instructions=instructions,
            profile_id=profile_id,
            model=model or ModelConfig(),
            memory=memory or MemoryBinding(),
            tools=tools or ToolBindings(),
            sandbox=sandbox or SandboxPolicy(),
            secrets=list(secrets),
            approvals=approvals or ApprovalPolicy(),
            budget=budget or AgentBudget(),
            scope_globs=list(scope_globs),
            verify_command=verify_command,
        )
        self._agents.append(spec)
        if entry or not self._entry_agent:
            self._entry_agent = agent_id
        return self

    def add_edge(
        self,
        source: str,
        target: str,
        *,
        kind: EdgeKind = "handoff",
        condition: str = "",
        max_hops: int = 3,
    ) -> SystemBuilder:
        """Connect two agents via a directed handoff/delegation/verify edge."""
        self._edges.append(
            EdgeSpec(
                source=source,
                target=target,
                kind=kind,
                condition=condition,
                max_hops=max_hops,
            )
        )
        return self

    def add_trigger(
        self,
        trigger_id: str,
        *,
        kind: TriggerKind,
        entry_agent: str | None = None,
        enabled: bool = True,
        schedule_cron: str = "",
        events: Sequence[str] = (),
        webhook_path: str = "",
        secret_ref: str | None = None,
    ) -> SystemBuilder:
        """Attach an inbound CLI, ACP, webhook, GitHub event, or schedule trigger."""
        resolved_entry = entry_agent or self._entry_agent
        self._triggers.append(
            TriggerSpec(
                id=trigger_id,
                kind=kind,
                entry_agent=resolved_entry,
                enabled=enabled,
                schedule_cron=schedule_cron,
                events=list(events),
                webhook_path=webhook_path,
                secret_ref=secret_ref,
            )
        )
        return self

    def build(self, *, strict: bool = False) -> MultiAgentSystemSpec:
        """Build the immutable :class:`MultiAgentSystemSpec`, optionally validating first."""
        spec = MultiAgentSystemSpec(
            metadata=self._metadata,
            entry_agent=self._entry_agent,
            agents=list(self._agents),
            edges=list(self._edges),
            triggers=list(self._triggers),
            mcp_servers=dict(self._mcp_servers),
            memory_namespaces=list(self._memory_namespaces),
            budgets=self._budgets,
            eval_contract=self._eval_contract,
        )
        if strict:
            report = validate_system(spec)
            if not report.valid:
                raise SystemValidationError(report)
        return spec

    def validate(self) -> ValidationReport:
        """Build and statically validate the current system definition."""
        return validate_system(self.build(strict=False))

    def to_yaml(self) -> str:
        """Render the built specification as deterministic ``system.yaml`` text."""
        return dump_system_yaml(self.build(strict=False))


def single_agent_system(
    name: str,
    *,
    provider: str = "gemini",
    model: str = "gemini-4-hydrogen",
    verify_command: str = "",
    approval_mode: Literal["auto", "prompt", "deny"] = "prompt",
    instructions: str = "Complete bounded repository changes and verify locally.",
) -> MultiAgentSystemSpec:
    """Convenience SDK helper building a verified single-agent system manifest."""
    return (
        SystemBuilder(name, description=f"Single-agent system for {name}")
        .add_agent(
            "coder",
            role="worker",
            description="Primary sandboxed coding agent",
            instructions=instructions,
            model=ModelConfig(provider=provider, model=model),
            approvals=ApprovalPolicy(mode=approval_mode),
            scope_globs=["**"],
            verify_command=verify_command,
            entry=True,
        )
        .add_trigger("cli", kind="cli", entry_agent="coder")
        .add_trigger("acp", kind="acp", entry_agent="coder")
        .set_eval_contract(EvalContractSpec(verify_command=verify_command))
        .build(strict=True)
    )


__all__ = ["SystemBuilder", "single_agent_system"]
