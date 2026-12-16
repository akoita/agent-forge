"""Evaluate which decisions a fact change reopens and which approvals still hold.

The evaluator is deterministic: it reads validated inputs, never writes approval
records, and never authorizes a release. Output order follows stable IDs.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

    from plugins.software_factory.inputs import Decision, Fact, PilotInputs, PriorApproval


class FactChange(StrEnum):
    """How one fact differs between the baseline and the proposed facts."""

    UNCHANGED = "unchanged"
    CHANGED = "changed"
    ADDED = "added"
    REMOVED = "removed"
    UNAVAILABLE = "unavailable"


class DecisionReason(StrEnum):
    """Why a decision is open or closed, in priority order for open decisions."""

    APPROVED = "approved"
    SOURCE_UNAVAILABLE = "source_unavailable"
    FACT_ADDED_OR_REMOVED = "fact_added_or_removed"
    FACT_CHANGED = "fact_changed"
    APPROVAL_STALE = "approval_stale"
    NO_APPROVAL = "no_approval"


@dataclass(frozen=True)
class FactImpact:
    """One fact a decision depends on, with each side reported only if present."""

    fact_id: str
    change: FactChange
    old: Fact = None
    new: Fact = None
    note: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready mapping that omits an absent or unreadable side."""
        result: dict[str, Any] = {"fact_id": self.fact_id, "change": str(self.change)}
        if self.change not in {FactChange.ADDED, FactChange.UNAVAILABLE}:
            result["old"] = self.old
        if self.change not in {FactChange.REMOVED, FactChange.UNAVAILABLE}:
            result["new"] = self.new
        if self.note is not None:
            result["note"] = self.note
        return result


@dataclass(frozen=True)
class DecisionImpact:
    """The evaluated state of one decision."""

    decision_id: str
    reviewer_role: str
    open: bool
    reason: DecisionReason
    facts: tuple[FactImpact, ...]
    approval_id: str | None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready mapping."""
        return {
            "decision_id": self.decision_id,
            "status": "open" if self.open else "closed",
            "reason": str(self.reason),
            "reviewer_role": self.reviewer_role,
            "approval_id": self.approval_id,
            "facts": [fact.to_dict() for fact in self.facts],
        }


@dataclass(frozen=True)
class RequiredApproval:
    """A fresh approval that the decision's reviewer role must give."""

    decision_id: str
    reviewer_role: str

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready mapping."""
        return {"decision_id": self.decision_id, "reviewer_role": self.reviewer_role}


@dataclass(frozen=True)
class ImpactResult:
    """Decision impact and approval scope, derived from the inputs alone."""

    decisions: tuple[DecisionImpact, ...]
    approvals_required: tuple[RequiredApproval, ...]
    approvals_preserved: tuple[str, ...]
    approvals_stale: tuple[str, ...]

    @property
    def open_decision_ids(self) -> tuple[str, ...]:
        """Return the IDs of open decisions in stable order."""
        return tuple(d.decision_id for d in self.decisions if d.open)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready mapping with no timestamps or local paths."""
        return {
            "decisions": [d.to_dict() for d in self.decisions],
            "approvals": {
                "required": [a.to_dict() for a in self.approvals_required],
                "preserved": list(self.approvals_preserved),
                "stale": list(self.approvals_stale),
            },
        }


def same_fact(left: Fact, right: Fact) -> bool:
    """Compare two fact values by type and value, so ``1`` differs from ``True``."""
    return type(left) is type(right) and left == right


def _fact_impact(fact_id: str, inputs: PilotInputs, context: _Context) -> FactImpact:
    if fact_id in context.unavailable:
        return FactImpact(fact_id, FactChange.UNAVAILABLE, note=context.unavailable[fact_id])
    note = context.notes.get(fact_id)
    in_old, in_new = fact_id in inputs.baseline, fact_id in inputs.proposed
    old, new = inputs.baseline.get(fact_id), inputs.proposed.get(fact_id)
    if not in_old:
        return FactImpact(fact_id, FactChange.ADDED, new=new, note=note)
    if not in_new:
        return FactImpact(fact_id, FactChange.REMOVED, old=old, note=note)
    change = FactChange.UNCHANGED if same_fact(old, new) else FactChange.CHANGED
    return FactImpact(fact_id, change, old, new, note)


def _covers(approval: PriorApproval, inputs: PilotInputs) -> bool:
    """Return whether an approval's reviewed inputs equal every proposed value."""
    return all(
        fact_id in inputs.proposed and same_fact(value, inputs.proposed[fact_id])
        for fact_id, value in approval.reviewed_inputs.items()
    )


def _evaluate(
    decision: Decision, approvals: list[PriorApproval], inputs: PilotInputs, context: _Context
) -> DecisionImpact:
    facts = tuple(_fact_impact(fact_id, inputs, context) for fact_id in sorted(decision.fact_ids))
    changes = {fact.change for fact in facts}
    covering = sorted(a.id for a in approvals if _covers(a, inputs))

    if FactChange.UNAVAILABLE in changes:
        reason = DecisionReason.SOURCE_UNAVAILABLE
    elif changes & {FactChange.ADDED, FactChange.REMOVED}:
        reason = DecisionReason.FACT_ADDED_OR_REMOVED
    elif covering:
        reason = DecisionReason.APPROVED
    elif FactChange.CHANGED in changes:
        reason = DecisionReason.FACT_CHANGED
    elif approvals:
        reason = DecisionReason.APPROVAL_STALE
    else:
        reason = DecisionReason.NO_APPROVAL

    approved = reason is DecisionReason.APPROVED
    return DecisionImpact(
        decision_id=decision.id,
        reviewer_role=decision.reviewer_role,
        open=not approved,
        reason=reason,
        facts=facts,
        approval_id=covering[0] if approved else None,
    )


@dataclass(frozen=True)
class _Context:
    unavailable: Mapping[str, str]
    notes: Mapping[str, str]


def evaluate_impact(
    inputs: PilotInputs,
    *,
    unavailable: Mapping[str, str] | None = None,
    notes: Mapping[str, str] | None = None,
) -> ImpactResult:
    """Evaluate every decision against the proposed values of its facts.

    A decision is closed only when a prior approval for it reviewed inputs
    equal, by type and value, to the proposed values of its facts. A decision
    that depends on an added, removed or unreadable fact is open. The
    baseline only supplies the old value for the report.

    Args:
        inputs: Validated pilot inputs from ``load_inputs``, or the merged
            inputs from ``resolve_sources``.
        unavailable: Fact IDs that could not be read, with the reason.
        notes: Fact IDs with a note to report, such as where an absent side
            was looked for.

    Returns:
        The decision states and approval scopes, sorted by stable IDs.
    """
    context = _Context(unavailable or {}, notes or {})
    by_decision: dict[str, list[PriorApproval]] = {}
    for approval in inputs.prior_approvals:
        by_decision.setdefault(approval.decision_id, []).append(approval)

    decisions = tuple(
        _evaluate(decision, by_decision.get(decision.id, []), inputs, context)
        for decision in sorted(inputs.decisions, key=lambda d: d.id)
    )
    closed = {d.decision_id for d in decisions if not d.open}
    preserved = sorted(
        a.id for a in inputs.prior_approvals if a.decision_id in closed and _covers(a, inputs)
    )
    stale = sorted({a.id for a in inputs.prior_approvals} - set(preserved))
    required = tuple(RequiredApproval(d.decision_id, d.reviewer_role) for d in decisions if d.open)
    return ImpactResult(decisions, required, tuple(preserved), tuple(stale))
