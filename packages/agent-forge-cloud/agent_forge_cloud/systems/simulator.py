"""Topology planner and local dry-run simulator for declarative multi-agent systems."""

from __future__ import annotations

import asyncio
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.orchestration.super_agent import (
    AdmissionPolicy,
    AttentionBudget,
    ProjectInput,
    RiskLevel,
    Ticket,
    TicketBudget,
    TicketKind,
    TicketLedger,
    TicketState,
)
from agent_forge.orchestration.super_agent_dispatcher import (
    SuperAgentDispatcher,
    TicketExecutionContext,
    TicketVerificationResult,
    WorkerExecutionResult,
)
from agent_forge.orchestration.worktree import is_git_repo
from agent_forge_cloud.systems.validator import (
    SystemValidationError,
    ValidationReport,
    validate_system,
)

if TYPE_CHECKING:
    from agent_forge.orchestration.super_agent_dispatcher import TicketVerifierFn, TicketWorkerFn
    from agent_forge_cloud.systems.schema import AgentRole, AgentSpec, MultiAgentSystemSpec

_ROLE_TO_TICKET_KIND: dict[AgentRole, TicketKind] = {
    "router": TicketKind.RESEARCH,
    "worker": TicketKind.IMPLEMENT,
    "specialist": TicketKind.IMPLEMENT,
    "verifier": TicketKind.REVIEW,
}
_PLAN_EDGE_KINDS = frozenset({"handoff", "delegate", "verify"})

StepOutcome = Literal["verified", "simulated", "unverified"]
ReportOutcome = Literal["verified", "simulated", "failed"]
SIMULATION_NOTICE = (
    "Simulated run: the stub simulator completed these steps. "
    "No model was called and nothing was verified."
)


@dataclass(frozen=True)
class ExecutionStage:
    """Topological wave of agents eligible for concurrent execution."""

    stage_index: int
    agent_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize this execution stage into a JSON-compatible dict."""
        return {"stage_index": self.stage_index, "agent_ids": list(self.agent_ids)}


@dataclass(frozen=True)
class SystemExecutionPlan:
    """Validated execution plan derived from a declarative ``MultiAgentSystemSpec``."""

    system_name: str
    spec_digest: str
    stages: tuple[ExecutionStage, ...]
    max_effective_concurrency: int
    estimated_max_tokens: int
    mermaid_diagram: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize this execution plan into a JSON-compatible dict."""
        return {
            "system_name": self.system_name,
            "spec_digest": self.spec_digest,
            "max_effective_concurrency": self.max_effective_concurrency,
            "estimated_max_tokens": self.estimated_max_tokens,
            "stages": [stage.to_dict() for stage in self.stages],
            "mermaid_diagram": self.mermaid_diagram,
        }


@dataclass(frozen=True)
class DryRunStepResult:
    """Result recorded for a single simulated or executed agent node."""

    agent_id: str
    role: AgentRole
    ticket_id: str
    state: str
    admitted: bool
    reason: str
    verified: bool
    outcome: StepOutcome = "unverified"

    @property
    def simulated(self) -> bool:
        """Whether this step was completed by the stub simulator, not a real worker."""
        return self.outcome == "simulated"

    def to_dict(self) -> dict[str, Any]:
        """Serialize this step result into a JSON-compatible dict."""
        return {
            "agent_id": self.agent_id,
            "role": self.role,
            "ticket_id": self.ticket_id,
            "state": self.state,
            "admitted": self.admitted,
            "reason": self.reason,
            "verified": self.verified,
            "simulated": self.simulated,
            "outcome": self.outcome,
        }


@dataclass(frozen=True)
class DryRunReport:
    """Structured outcome from locally simulating or running a system spec.

    When ``simulated`` is true, no real worker or verifier ran: the stub
    simulator completed every admitted step. Such a report never claims
    verification. ``verified_rate`` is ``0.0``, ``contract_passed`` is
    ``False`` and ``outcome`` is ``"simulated"``. The topology result lives in
    ``simulated_rate`` and ``simulation_passed`` instead.
    """

    valid: bool
    contract_passed: bool
    verified_rate: float
    human_interrupts: int
    orphan_worktrees: int
    plan: SystemExecutionPlan
    validation: ValidationReport
    steps: tuple[DryRunStepResult, ...]
    summary: str
    simulated: bool = False
    simulated_rate: float = 0.0
    simulation_passed: bool = False

    @property
    def outcome(self) -> ReportOutcome:
        """Return ``simulated``, ``verified`` or ``failed`` for this report."""
        if self.simulated:
            return "simulated"
        return "verified" if self.contract_passed else "failed"

    @property
    def passed(self) -> bool:
        """Whether the run met its gate: the real contract, or the simulation check."""
        return self.simulation_passed if self.simulated else self.contract_passed

    def to_dict(self) -> dict[str, Any]:
        """Serialize this dry-run report into a JSON-compatible dict."""
        return {
            "valid": self.valid,
            "simulated": self.simulated,
            "outcome": self.outcome,
            "contract_passed": self.contract_passed,
            "verified_rate": self.verified_rate,
            "simulated_rate": self.simulated_rate,
            "simulation_passed": self.simulation_passed,
            "human_interrupts": self.human_interrupts,
            "orphan_worktrees": self.orphan_worktrees,
            "summary": self.summary,
            "plan": self.plan.to_dict(),
            "validation": self.validation.to_dict(),
            "steps": [step.to_dict() for step in self.steps],
        }


def render_topology_mermaid(spec: MultiAgentSystemSpec) -> str:
    """Render the declared agent topology and edges as a Mermaid ``flowchart LR`` diagram."""
    lines = ["flowchart LR"]
    for agent in spec.agents:
        lines.append(f'    {agent.id}["{agent.id} ({agent.role})"]')
    for edge in spec.edges:
        label = f"{edge.kind}: {edge.condition}" if edge.condition else edge.kind
        lines.append(f'    {edge.source} -->|"{label}"| {edge.target}')
    return "\n".join(lines)


def _compute_execution_stages(spec: MultiAgentSystemSpec) -> tuple[ExecutionStage, ...]:
    agents = {agent.id: agent for agent in spec.agents}
    in_degree: dict[str, int] = dict.fromkeys(agents, 0)
    dependents: dict[str, list[str]] = {aid: [] for aid in agents}
    for edge in spec.edges:
        if edge.kind in _PLAN_EDGE_KINDS and edge.source in agents and edge.target in agents:
            dependents[edge.source].append(edge.target)
            in_degree[edge.target] += 1

    frontier = [aid for aid, deg in in_degree.items() if deg == 0]
    stages: list[ExecutionStage] = []
    stage_idx = 0
    while frontier:
        batch = tuple(frontier)
        stages.append(ExecutionStage(stage_index=stage_idx, agent_ids=batch))
        stage_idx += 1
        next_frontier: list[str] = []
        for aid in batch:
            for nxt in dependents[aid]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    next_frontier.append(nxt)
        frontier = next_frontier
    return tuple(stages)


def build_execution_plan(spec: MultiAgentSystemSpec) -> SystemExecutionPlan:
    """Validate *spec* and compute parallel topological stages and resource estimates."""
    report = validate_system(spec)
    if not report.valid:
        raise SystemValidationError(report)
    stages = _compute_execution_stages(spec)
    max_width = max((len(s.agent_ids) for s in stages), default=1)
    effective_concurrency = min(spec.budgets.max_concurrent_agents, max_width)
    raw_sum = sum(agent.budget.max_tokens for agent in spec.agents)
    est_tokens = min(spec.budgets.max_total_tokens, raw_sum)
    return SystemExecutionPlan(
        system_name=spec.metadata.name,
        spec_digest=report.spec_digest,
        stages=stages,
        max_effective_concurrency=effective_concurrency,
        estimated_max_tokens=est_tokens,
        mermaid_diagram=render_topology_mermaid(spec),
    )


def _agent_risk_level(agent: AgentSpec) -> RiskLevel:
    if agent.sandbox.network_enabled:
        return RiskLevel.HIGH
    if agent.role in {"worker", "specialist"}:
        return RiskLevel.MEDIUM
    return RiskLevel.LOW


def _populate_system_ledger(
    spec: MultiAgentSystemSpec,
    ledger: TicketLedger,
    goal: str,
    repo_root: Path,
) -> tuple[dict[str, str], dict[str, AgentSpec]]:
    proj_in = ledger.record_input(
        ProjectInput(source="cli", raw_text=goal, repo_path=str(repo_root))
    )
    agents_by_id = {agent.id: agent for agent in spec.agents}
    deps_by_target: dict[str, list[str]] = {agent.id: [] for agent in spec.agents}
    for edge in spec.edges:
        if edge.kind in _PLAN_EDGE_KINDS and edge.source not in deps_by_target[edge.target]:
            deps_by_target[edge.target].append(edge.source)

    ticket_ids: dict[str, str] = {}
    for agent in spec.agents:
        ticket_id = f"sys-{agent.id}"
        ticket_ids[agent.id] = ticket_id
        ticket = Ticket(
            ticket_id=ticket_id,
            parent_input_id=proj_in.input_id,
            title=f"{agent.id} ({agent.role})",
            goal=agent.instructions or goal,
            kind=_ROLE_TO_TICKET_KIND[agent.role],
            depends_on=[],
            scope_globs=list(agent.scope_globs) or ["**"],
            risk_level=_agent_risk_level(agent),
            requires_external_action=bool(agent.sandbox.network_enabled),
            budget=TicketBudget(
                max_iterations=agent.budget.max_iterations,
                max_tokens=agent.budget.max_tokens,
                max_cost_usd=agent.budget.max_cost_usd,
                max_duration_seconds=agent.budget.max_duration_seconds,
            ),
            metadata={"agent_id": agent.id, "role": agent.role},
        )
        ledger.add_ticket(ticket)

    for agent_id, dep_agents in deps_by_target.items():
        if dep_agents:
            tid = ticket_ids[agent_id]
            current = ledger.get_ticket(tid)
            updated = current.model_copy(update={"depends_on": [ticket_ids[d] for d in dep_agents]})
            ledger._tickets[tid] = updated
    return ticket_ids, agents_by_id


def _admit_system_tickets(
    spec: MultiAgentSystemSpec,
    ledger: TicketLedger,
    agents_by_id: dict[str, AgentSpec],
) -> tuple[dict[str, bool], dict[str, str]]:
    attention = AttentionBudget()
    admitted_map: dict[str, bool] = {}
    reason_map: dict[str, str] = {}
    policy = AdmissionPolicy(mode="guarded", max_total_tokens=spec.budgets.max_total_tokens)

    for ticket in ledger.topological_order():
        agent = agents_by_id[ticket.metadata["agent_id"]]
        ledger.transition_ticket(ticket.ticket_id, TicketState.TRIAGED)
        auto_cats = (
            ("high_risk", "external_or_destructive") if agent.approvals.mode == "auto" else ()
        )
        local_policy = AdmissionPolicy(
            mode="strict" if agent.approvals.mode == "deny" else policy.mode,
            max_total_tokens=spec.budgets.max_total_tokens,
            auto_approve_categories=auto_cats,
        )
        decision = local_policy.evaluate(
            ledger.get_ticket(ticket.ticket_id),
            allocated_tokens=ledger.allocated_active_tokens() - ticket.budget.max_tokens,
        )
        admitted_map[agent.id] = decision.admitted
        reason_map[agent.id] = decision.reason
        if decision.admitted:
            ledger.transition_ticket(ticket.ticket_id, TicketState.ADMITTED)
        else:
            ledger.transition_ticket(
                ticket.ticket_id, TicketState.BLOCKED_ON_HUMAN, blocked_reason=decision.reason
            )
            attention.enqueue_escalation(
                ledger,
                kind=decision.inbox_kind or "approval",
                ticket_ids=[ticket.ticket_id],
                summary=f"{agent.id}: {decision.reason}",
            )
    return admitted_map, reason_map


def _resolve_dry_run_review_bundles(ledger: TicketLedger) -> None:
    for item in ledger.list_inbox(unresolved_only=True):
        if item.kind == "review_bundle":
            ledger.add_or_update_inbox_item(
                item.model_copy(
                    update={"resolved": True, "resolution": "Dry-run virtual integration"}
                )
            )


async def _run_git_dry_run_dispatch(
    spec: MultiAgentSystemSpec,
    repo_root: Path,
    ledger: TicketLedger,
    worker_fn: TicketWorkerFn | None,
    verifier_fn: TicketVerifierFn | None,
    worktree_root: str | Path | None,
    *,
    dry_run: bool,
) -> int:
    async def _default_sim_worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
        if ctx.worktree_path.resolve() != repo_root:
            marker = ctx.worktree_path / f".af-dryrun-{ctx.ticket.ticket_id}.tmp"
            marker.write_text(f"dry-run: {ctx.ticket.title}\n", encoding="utf-8")
        return WorkerExecutionResult(success=True, summary=f"Simulated {ctx.ticket.title}")

    async def _default_sim_verifier(
        _ticket: Ticket,
        _verifier_dir: Path,
        _patch: str,
        _base: str,
    ) -> TicketVerificationResult:
        return TicketVerificationResult(
            passed=True,
            summary="Simulated: stub verifier ran no checks",
            reason="simulated",
        )

    tmp_wts = tempfile.TemporaryDirectory(prefix="af-system-wt-")
    try:
        wt_dir = Path(worktree_root) if worktree_root is not None else Path(tmp_wts.name)
        dispatcher = SuperAgentDispatcher(
            repo_path=repo_root,
            ledger=ledger,
            worker_fn=worker_fn or _default_sim_worker,
            verifier_fn=verifier_fn
            or (None if worker_fn and spec.eval_contract.verify_command else _default_sim_verifier),
            verify_command=spec.eval_contract.verify_command,
            max_concurrent_workers=spec.budgets.max_concurrent_agents,
            worktree_root=wt_dir,
            worktree_branch_prefix="agent-forge/system-dryrun",
            auto_integrate=False,
        )
        for _wave in range(len(spec.agents) + 1):
            await dispatcher.run_until_idle()
            if not dry_run:
                break
            admitted_pending = ledger.list_tickets(state=TicketState.ADMITTED)
            ready_upstream = [
                ticket
                for ticket in ledger.list_tickets(state=TicketState.READY_FOR_REVIEW)
                if any(ticket.ticket_id in pending.depends_on for pending in admitted_pending)
            ]
            _resolve_dry_run_review_bundles(ledger)
            if not ready_upstream:
                break
            for ready_ticket in ready_upstream:
                ledger.transition_ticket(ready_ticket.ticket_id, TicketState.INTEGRATED)

        leases = await dispatcher.worktree_manager.list_worktrees()
        # Clean up dry-run branches so the target repository stays completely spotless.
        cleaned = await dispatcher.worktree_manager.cleanup_orphans(remove_branches=True)
        for ticket in ledger.list_tickets():
            if ticket.branch:
                dispatcher._delete_branch_safely(None, ticket.branch)
        remaining = await dispatcher.worktree_manager.list_worktrees()
        _ = leases, cleaned
        return max(0, len(remaining) - 1)
    finally:
        tmp_wts.cleanup()


def _advance_non_git_simulation(ledger: TicketLedger) -> None:
    for ticket in ledger.topological_order():
        if ticket.state == TicketState.ADMITTED:
            ledger.transition_ticket(ticket.ticket_id, TicketState.DISPATCHED, attempts=1)
            ledger.transition_ticket(ticket.ticket_id, TicketState.VERIFYING)
            ledger.transition_ticket(
                ticket.ticket_id,
                TicketState.READY_FOR_REVIEW,
                verification_summary="Simulated: stub simulator ran no checks.",
            )


async def simulate_system(
    spec: MultiAgentSystemSpec,
    *,
    goal: str,
    repo_path: str | Path,
    dry_run: bool = True,
    worker_fn: TicketWorkerFn | None = None,
    verifier_fn: TicketVerifierFn | None = None,
    worktree_root: str | Path | None = None,
) -> DryRunReport:
    """Validate *spec* and execute a local topology dry-run or live run."""
    report = validate_system(spec)
    if not report.valid:
        raise SystemValidationError(report)
    plan = build_execution_plan(spec)
    repo_root = Path(repo_path).resolve()
    ledger = TicketLedger()
    ticket_ids, agents_by_id = _populate_system_ledger(spec, ledger, goal, repo_root)
    admitted_map, reason_map = _admit_system_tickets(spec, ledger, agents_by_id)

    git_dispatch = is_git_repo(repo_root) and (dry_run or worker_fn is not None)
    # The stub worker or the stub verifier decides the outcome unless a real
    # worker runs and a real check (verifier_fn or verify_command) judges it.
    real_verifier = verifier_fn is not None or bool(spec.eval_contract.verify_command)
    simulated = not (git_dispatch and worker_fn is not None and real_verifier)

    orphan_worktrees = 0
    if git_dispatch:
        orphan_worktrees = await _run_git_dry_run_dispatch(
            spec,
            repo_root,
            ledger,
            worker_fn,
            verifier_fn,
            worktree_root,
            dry_run=dry_run,
        )
    else:
        await asyncio.to_thread(_advance_non_git_simulation, ledger)

    steps: list[DryRunStepResult] = []
    completed_states = {TicketState.READY_FOR_REVIEW, TicketState.INTEGRATED}
    completed_count = 0
    for agent in spec.agents:
        ticket = ledger.get_ticket(ticket_ids[agent.id])
        completed = ticket.state in completed_states
        if completed:
            completed_count += 1
        outcome: StepOutcome = "unverified"
        if completed:
            outcome = "simulated" if simulated else "verified"
        steps.append(
            DryRunStepResult(
                agent_id=agent.id,
                role=agent.role,
                ticket_id=ticket.ticket_id,
                state=ticket.state.value,
                admitted=admitted_map[agent.id],
                reason=reason_map[agent.id],
                verified=completed and not simulated,
                outcome=outcome,
            )
        )

    total = len(spec.agents)
    completed_rate = completed_count / total if total else 0.0
    interrupts = len(ledger.list_inbox(unresolved_only=True))
    contract = spec.eval_contract
    gate_met = (
        completed_rate >= contract.min_verified_rate
        and interrupts <= contract.max_human_interrupts
        and (not contract.require_clean_worktrees or orphan_worktrees == 0)
    )
    if simulated:
        summary = (
            f"System '{spec.metadata.name}' simulated {total} agent(s): "
            f"{completed_count}/{total} completed by the stub simulator (not verified), "
            f"{interrupts} inbox item(s), {orphan_worktrees} orphan worktree(s)."
        )
    else:
        summary = (
            f"System '{spec.metadata.name}' ran {total} agent(s): "
            f"{completed_count}/{total} verified, {interrupts} inbox item(s), "
            f"{orphan_worktrees} orphan worktree(s)."
        )
    return DryRunReport(
        valid=report.valid,
        contract_passed=gate_met and not simulated,
        verified_rate=0.0 if simulated else completed_rate,
        human_interrupts=interrupts,
        orphan_worktrees=orphan_worktrees,
        plan=plan,
        validation=report,
        steps=tuple(steps),
        summary=summary,
        simulated=simulated,
        simulated_rate=completed_rate if simulated else 0.0,
        simulation_passed=gate_met and simulated,
    )


__all__ = [
    "SIMULATION_NOTICE",
    "DryRunReport",
    "DryRunStepResult",
    "ExecutionStage",
    "SystemExecutionPlan",
    "build_execution_plan",
    "render_topology_mermaid",
    "simulate_system",
]
