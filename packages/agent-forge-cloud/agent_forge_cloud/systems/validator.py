"""Static topology, binding, budget, and security validator for ``MultiAgentSystemSpec``."""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.orchestration.super_agent import is_scope_glob_safe
from agent_forge.sandbox.egress_proxy import validate_egress_domain
from agent_forge_cloud.systems.schema import spec_digest

if TYPE_CHECKING:
    from agent_forge_cloud.systems.schema import (
        AgentSpec,
        EdgeSpec,
        MultiAgentSystemSpec,
        TriggerSpec,
    )

_SECRET_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
)
_CREDENTIAL_KEY_RE = re.compile(
    r"(?:api_key|secret|token|password|private_key)",
    re.IGNORECASE,
)
_ENV_PLACEHOLDER_RE = re.compile(r"^\$\{[A-Z][A-Z0-9_]*\}$")
_NON_ESCALATION_EDGES = frozenset({"handoff", "delegate", "verify"})


@dataclass(frozen=True)
class ValidationIssue:
    """Single validation diagnostic emitted by the static system validator."""

    code: str
    level: Literal["error", "warning"]
    path: str
    message: str

    def to_dict(self) -> dict[str, str]:
        """Serialize this issue into a JSON-compatible dict."""
        return {
            "code": self.code,
            "level": self.level,
            "path": self.path,
            "message": self.message,
        }


@dataclass(frozen=True)
class ValidationReport:
    """Complete static validation result for a ``MultiAgentSystemSpec``."""

    valid: bool
    issues: tuple[ValidationIssue, ...]
    topological_order: tuple[str, ...]
    reachable_agents: tuple[str, ...]
    spec_digest: str

    @property
    def errors(self) -> tuple[ValidationIssue, ...]:
        """Return all error-level issues."""
        return tuple(item for item in self.issues if item.level == "error")

    @property
    def warnings(self) -> tuple[ValidationIssue, ...]:
        """Return all warning-level issues."""
        return tuple(item for item in self.issues if item.level == "warning")

    def to_dict(self) -> dict[str, Any]:
        """Serialize this validation report into a JSON-compatible dict."""
        return {
            "valid": self.valid,
            "spec_digest": self.spec_digest,
            "topological_order": list(self.topological_order),
            "reachable_agents": list(self.reachable_agents),
            "issues": [item.to_dict() for item in self.issues],
        }


class SystemValidationError(ValueError):
    """Raised when a system specification fails static validation."""

    def __init__(self, report: ValidationReport) -> None:
        self.report = report
        summary = "; ".join(f"{err.code}: {err.message}" for err in report.errors[:5])
        super().__init__(f"System specification failed validation: {summary}")


def _check_unique_ids(
    spec: MultiAgentSystemSpec,
    issues: list[ValidationIssue],
) -> dict[str, AgentSpec]:
    agents_by_id: dict[str, AgentSpec] = {}
    for idx, agent in enumerate(spec.agents):
        if agent.id in agents_by_id:
            issues.append(
                ValidationIssue(
                    code="DUPLICATE_AGENT_ID",
                    level="error",
                    path=f"agents[{idx}].id",
                    message=f"Duplicate agent id '{agent.id}'.",
                )
            )
        else:
            agents_by_id[agent.id] = agent

    seen_triggers: set[str] = set()
    for idx, trigger in enumerate(spec.triggers):
        if trigger.id in seen_triggers:
            issues.append(
                ValidationIssue(
                    code="DUPLICATE_TRIGGER_ID",
                    level="error",
                    path=f"triggers[{idx}].id",
                    message=f"Duplicate trigger id '{trigger.id}'.",
                )
            )
        seen_triggers.add(trigger.id)

    if spec.entry_agent not in agents_by_id:
        issues.append(
            ValidationIssue(
                code="UNKNOWN_ENTRY_AGENT",
                level="error",
                path="entry_agent",
                message=f"entry_agent '{spec.entry_agent}' does not reference a defined agent.",
            )
        )
    return agents_by_id


def _check_edge_refs(
    edges: list[EdgeSpec],
    agents_by_id: dict[str, AgentSpec],
    issues: list[ValidationIssue],
) -> None:
    for idx, edge in enumerate(edges):
        if edge.source == edge.target:
            issues.append(
                ValidationIssue(
                    code="SELF_LOOP_EDGE",
                    level="error",
                    path=f"edges[{idx}]",
                    message=f"Edge '{edge.source} -> {edge.target}' cannot target itself.",
                )
            )
        if edge.source not in agents_by_id:
            issues.append(
                ValidationIssue(
                    code="UNKNOWN_EDGE_SOURCE",
                    level="error",
                    path=f"edges[{idx}].source",
                    message=f"Edge source '{edge.source}' is not a defined agent.",
                )
            )
        if edge.target not in agents_by_id:
            issues.append(
                ValidationIssue(
                    code="UNKNOWN_EDGE_TARGET",
                    level="error",
                    path=f"edges[{idx}].target",
                    message=f"Edge target '{edge.target}' is not a defined agent.",
                )
            )


def _topological_sort(
    edges: tuple[EdgeSpec, ...] | list[EdgeSpec],
    agents_by_id: dict[str, AgentSpec],
) -> tuple[list[str], dict[str, list[str]]]:
    in_degree: dict[str, int] = dict.fromkeys(agents_by_id, 0)
    adj_dag: dict[str, list[str]] = {aid: [] for aid in agents_by_id}
    adj_reach: dict[str, list[str]] = {aid: [] for aid in agents_by_id}

    for edge in edges:
        if edge.source not in agents_by_id or edge.target not in agents_by_id:
            continue
        adj_reach[edge.source].append(edge.target)
        if edge.kind in _NON_ESCALATION_EDGES and edge.source != edge.target:
            adj_dag[edge.source].append(edge.target)
            in_degree[edge.target] += 1

    queue = deque(aid for aid, deg in in_degree.items() if deg == 0)
    topo: list[str] = []
    while queue:
        curr = queue.popleft()
        topo.append(curr)
        for nxt in adj_dag[curr]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)
    return topo, adj_reach


def _find_reachable_agents(
    spec: MultiAgentSystemSpec,
    agents_by_id: dict[str, AgentSpec],
    adj_reach: dict[str, list[str]],
) -> set[str]:
    seeds = [spec.entry_agent] if spec.entry_agent in agents_by_id else []
    for trig in spec.triggers:
        if trig.enabled and trig.entry_agent in agents_by_id and trig.entry_agent not in seeds:
            seeds.append(trig.entry_agent)

    reachable: set[str] = set()
    bfs = deque(seeds)
    while bfs:
        node = bfs.popleft()
        if node in reachable:
            continue
        reachable.add(node)
        bfs.extend(adj_reach.get(node, ()))
        escalate_target = agents_by_id[node].approvals.escalate_to
        if escalate_target and escalate_target in agents_by_id:
            bfs.append(escalate_target)
    return reachable


def _check_topology_graph(
    spec: MultiAgentSystemSpec,
    agents_by_id: dict[str, AgentSpec],
    issues: list[ValidationIssue],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    topo, adj_reach = _topological_sort(spec.edges, agents_by_id)
    if len(topo) != len(agents_by_id):
        issues.append(
            ValidationIssue(
                code="TOPOLOGY_CYCLE",
                level="error",
                path="edges",
                message="Agent handoff/delegation graph contains a directed cycle.",
            )
        )

    reachable = _find_reachable_agents(spec, agents_by_id, adj_reach)
    for aid in agents_by_id:
        if aid not in reachable:
            issues.append(
                ValidationIssue(
                    code="UNREACHABLE_AGENT",
                    level="error",
                    path=f"agents.{aid}",
                    message=f"Agent '{aid}' is unreachable from entry_agent and enabled triggers.",
                )
            )
    ordered_reach = tuple(aid for aid in agents_by_id if aid in reachable)
    return tuple(topo), ordered_reach


def _check_trigger_item(
    idx: int,
    trig: TriggerSpec,
    agents_by_id: dict[str, AgentSpec],
    issues: list[ValidationIssue],
) -> None:
    if trig.entry_agent not in agents_by_id:
        issues.append(
            ValidationIssue(
                code="UNKNOWN_TRIGGER_ENTRY",
                level="error",
                path=f"triggers[{idx}].entry_agent",
                message=f"Trigger '{trig.id}' references unknown agent '{trig.entry_agent}'.",
            )
        )
    if trig.kind == "schedule" and len(trig.schedule_cron.split()) != 5:
        issues.append(
            ValidationIssue(
                code="INVALID_SCHEDULE_TRIGGER",
                level="error",
                path=f"triggers[{idx}].schedule_cron",
                message=f"Schedule trigger '{trig.id}' requires a 5-field cron expression.",
            )
        )
    if trig.kind == "webhook" and not trig.webhook_path.startswith("/"):
        issues.append(
            ValidationIssue(
                code="INVALID_WEBHOOK_TRIGGER",
                level="error",
                path=f"triggers[{idx}].webhook_path",
                message=f"Webhook trigger '{trig.id}' requires a webhook_path starting with '/'.",
            )
        )
    if trig.kind == "github_event" and not trig.events:
        issues.append(
            ValidationIssue(
                code="INVALID_EVENT_TRIGGER",
                level="error",
                path=f"triggers[{idx}].events",
                message=f"github_event trigger '{trig.id}' must list at least one event name.",
            )
        )


def _check_bindings(
    spec: MultiAgentSystemSpec,
    agents_by_id: dict[str, AgentSpec],
    issues: list[ValidationIssue],
) -> None:
    namespaces = set(spec.memory_namespaces)
    servers = set(spec.mcp_servers)
    for idx, agent in enumerate(spec.agents):
        if agent.memory.scope != "none" and agent.memory.namespace not in namespaces:
            issues.append(
                ValidationIssue(
                    code="MISSING_MEMORY_NAMESPACE",
                    level="error",
                    path=f"agents[{idx}].memory.namespace",
                    message=(
                        f"Agent '{agent.id}' references undeclared memory namespace "
                        f"'{agent.memory.namespace}'."
                    ),
                )
            )
        for srv in agent.tools.mcp_servers:
            if srv not in servers:
                issues.append(
                    ValidationIssue(
                        code="MISSING_MCP_BINDING",
                        level="error",
                        path=f"agents[{idx}].tools.mcp_servers",
                        message=f"Agent '{agent.id}' binds undeclared MCP server '{srv}'.",
                    )
                )
        overlap = set(agent.tools.allow_tools) & set(agent.tools.deny_tools)
        if overlap:
            issues.append(
                ValidationIssue(
                    code="CONFLICTING_TOOL_POLICY",
                    level="error",
                    path=f"agents[{idx}].tools",
                    message=f"Agent '{agent.id}' both allows and denies tools: {sorted(overlap)}.",
                )
            )
        esc = agent.approvals.escalate_to
        if esc is not None and esc not in agents_by_id:
            issues.append(
                ValidationIssue(
                    code="UNKNOWN_ESCALATION_TARGET",
                    level="error",
                    path=f"agents[{idx}].approvals.escalate_to",
                    message=f"Agent '{agent.id}' escalates to unknown agent '{esc}'.",
                )
            )
    for idx, trig in enumerate(spec.triggers):
        _check_trigger_item(idx, trig, agents_by_id, issues)


def _has_secret_literal(value: str) -> bool:
    return any(pattern.search(value) for pattern in _SECRET_VALUE_PATTERNS)


def _check_mapping_secrets(
    mapping: dict[str, Any],
    path_prefix: str,
    issues: list[ValidationIssue],
) -> None:
    for key, raw_val in mapping.items():
        if isinstance(raw_val, dict):
            _check_mapping_secrets(raw_val, f"{path_prefix}.{key}", issues)
        elif isinstance(raw_val, str):
            looks_secret_key = bool(_CREDENTIAL_KEY_RE.search(key))
            non_placeholder = bool(raw_val.strip()) and not _ENV_PLACEHOLDER_RE.match(
                raw_val.strip()
            )
            if _has_secret_literal(raw_val) or (looks_secret_key and non_placeholder):
                issues.append(
                    ValidationIssue(
                        code="HARDCODED_SECRET",
                        level="error",
                        path=f"{path_prefix}.{key}",
                        message=(
                            "Hardcoded credential literal detected; "
                            "reference secrets via env vars or ${ENV_VAR}."
                        ),
                    )
                )


def _check_agent_security(
    idx: int,
    agent: AgentSpec,
    issues: list[ValidationIssue],
) -> None:
    if _has_secret_literal(agent.instructions):
        issues.append(
            ValidationIssue(
                code="HARDCODED_SECRET",
                level="error",
                path=f"agents[{idx}].instructions",
                message=f"Agent '{agent.id}' instructions contain a credential-like literal.",
            )
        )
    for g_idx, glob in enumerate(agent.scope_globs):
        if not is_scope_glob_safe(glob):
            issues.append(
                ValidationIssue(
                    code="UNSAFE_SCOPE_GLOB",
                    level="error",
                    path=f"agents[{idx}].scope_globs[{g_idx}]",
                    message=f"Scope glob '{glob}' escapes the repository workspace boundary.",
                )
            )
    for d_idx, domain in enumerate(agent.sandbox.allowed_egress_domains):
        try:
            validate_egress_domain(domain)
        except ValueError as exc:
            issues.append(
                ValidationIssue(
                    code="INVALID_EGRESS_DOMAIN",
                    level="error",
                    path=f"agents[{idx}].sandbox.allowed_egress_domains[{d_idx}]",
                    message=str(exc),
                )
            )
    if agent.sandbox.allowed_egress_domains and not agent.sandbox.network_enabled:
        issues.append(
            ValidationIssue(
                code="CONFLICTING_EGRESS_POLICY",
                level="error",
                path=f"agents[{idx}].sandbox",
                message=(
                    f"Agent '{agent.id}' sets allowed_egress_domains with network_enabled=False."
                ),
            )
        )
    if (
        agent.sandbox.network_enabled
        and not agent.sandbox.allowed_egress_domains
        and agent.approvals.mode == "auto"
    ):
        issues.append(
            ValidationIssue(
                code="UNSAFE_EGRESS_APPROVAL",
                level="error",
                path=f"agents[{idx}]",
                message=(
                    f"Agent '{agent.id}' enables unrestricted outbound network "
                    "with approvals.mode='auto'."
                ),
            )
        )


def _check_security_policies(spec: MultiAgentSystemSpec, issues: list[ValidationIssue]) -> None:
    _check_mapping_secrets(spec.metadata.labels, "metadata.labels", issues)
    for srv_name, srv_cfg in spec.mcp_servers.items():
        _check_mapping_secrets(srv_cfg, f"mcp_servers.{srv_name}", issues)
    for idx, agent in enumerate(spec.agents):
        _check_agent_security(idx, agent, issues)


def _check_budgets(spec: MultiAgentSystemSpec, issues: list[ValidationIssue]) -> None:
    sys_b = spec.budgets
    has_worker = False
    has_verifier = bool(spec.eval_contract.verify_command.strip())
    for idx, agent in enumerate(spec.agents):
        if agent.role == "worker":
            has_worker = True
        if agent.role == "verifier" or agent.verify_command.strip():
            has_verifier = True
        if agent.budget.max_tokens > sys_b.max_total_tokens:
            issues.append(
                ValidationIssue(
                    code="BUDGET_EXCEEDS_SYSTEM",
                    level="error",
                    path=f"agents[{idx}].budget.max_tokens",
                    message=f"Agent '{agent.id}' max_tokens exceeds system max_total_tokens.",
                )
            )
        if (
            sys_b.max_total_cost_usd is not None
            and agent.budget.max_cost_usd is not None
            and agent.budget.max_cost_usd > sys_b.max_total_cost_usd
        ):
            issues.append(
                ValidationIssue(
                    code="BUDGET_EXCEEDS_SYSTEM",
                    level="error",
                    path=f"agents[{idx}].budget.max_cost_usd",
                    message=f"Agent '{agent.id}' max_cost_usd exceeds system max_total_cost_usd.",
                )
            )
        if (
            agent.budget.max_duration_seconds is not None
            and agent.budget.max_duration_seconds > sys_b.max_wall_clock_seconds
        ):
            issues.append(
                ValidationIssue(
                    code="BUDGET_EXCEEDS_SYSTEM",
                    level="error",
                    path=f"agents[{idx}].budget.max_duration_seconds",
                    message=f"Agent '{agent.id}' duration exceeds system max_wall_clock_seconds.",
                )
            )
    if has_worker and not has_verifier:
        issues.append(
            ValidationIssue(
                code="MISSING_VERIFICATION",
                level="warning",
                path="eval_contract.verify_command",
                message=(
                    "System includes mutating workers without a verifier agent or verify_command."
                ),
            )
        )


def validate_system(spec: MultiAgentSystemSpec) -> ValidationReport:
    """Run all static topology, binding, budget, and security checks on *spec*."""
    issues: list[ValidationIssue] = []
    agents_by_id = _check_unique_ids(spec, issues)
    _check_edge_refs(spec.edges, agents_by_id, issues)
    topo_order, reachable = _check_topology_graph(spec, agents_by_id, issues)
    _check_bindings(spec, agents_by_id, issues)
    _check_security_policies(spec, issues)
    _check_budgets(spec, issues)
    is_valid = all(item.level != "error" for item in issues)
    return ValidationReport(
        valid=is_valid,
        issues=tuple(issues),
        topological_order=topo_order if is_valid else (),
        reachable_agents=reachable,
        spec_digest=spec_digest(spec),
    )


__all__ = [
    "SystemValidationError",
    "ValidationIssue",
    "ValidationReport",
    "validate_system",
]
