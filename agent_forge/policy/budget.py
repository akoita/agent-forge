"""Measure a patch and check it against the change budget."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_forge.agent.contracts import ClauseResult, ContractClause, ContractContext

if TYPE_CHECKING:
    from agent_forge.policy.model import ChangeBudget

BUDGET_CLAUSE_ID = "change_budget"
_FILE_HEADER = re.compile(r"^diff --git ")


@dataclass(frozen=True)
class DiffStats:
    """The size of a unified diff."""

    files: int = 0
    added: int = 0
    deleted: int = 0

    @property
    def changed(self) -> int:
        """Added plus deleted lines."""
        return self.added + self.deleted


@dataclass(frozen=True)
class BudgetViolation:
    """One budget rule the change broke."""

    rule: str
    actual: int
    limit: int

    def __str__(self) -> str:
        return f"budget.{self.rule}: {self.actual}, limit {self.limit}"


def diff_stats(patch: str) -> DiffStats:
    """Count files and added and deleted lines in a ``git diff`` patch.

    Hunk header lines (``---``, ``+++``) are not counted. A binary or
    rename-only file counts as one file with no lines.
    """
    files = added = deleted = 0
    in_hunk = False
    for line in patch.splitlines():
        if _FILE_HEADER.match(line):
            files += 1
            in_hunk = False
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line.startswith("+"):
            added += 1
        elif in_hunk and line.startswith("-"):
            deleted += 1
    return DiffStats(files, added, deleted)


def check_budget(stats: DiffStats, budget: ChangeBudget) -> list[BudgetViolation]:
    """Return every rule of *budget* that *stats* exceeds, in a fixed order."""
    measured = {
        "max_files": stats.files,
        "max_added_lines": stats.added,
        "max_deleted_lines": stats.deleted,
        "max_changed_lines": stats.changed,
    }
    violations: list[BudgetViolation] = []
    for rule, actual in measured.items():
        limit = getattr(budget, rule)
        if limit is not None and actual > limit:
            violations.append(BudgetViolation(rule, actual, limit))
    return violations


class ChangeBudgetClause(ContractClause):
    """Require the run's patch to fit the change budget of the policy."""

    def __init__(self, budget: ChangeBudget) -> None:
        self._budget = budget

    @property
    def clause_id(self) -> str:
        return BUDGET_CLAUSE_ID

    @property
    def description(self) -> str:
        return "The change fits the policy's change budget"

    async def evaluate(self, context: ContractContext) -> ClauseResult:
        """Measure the verified patch; a run without one has nothing to measure."""
        verification = context.verification
        patch = verification.patch if verification is not None else ""
        stats = diff_stats(patch)
        violations = check_budget(stats, self._budget)
        if not violations:
            return ClauseResult(
                clause_id=self.clause_id,
                description=self.description,
                passed=True,
                detail=f"{stats.files} files, +{stats.added} -{stats.deleted} lines.",
            )
        return ClauseResult(
            clause_id=self.clause_id,
            description=self.description,
            passed=False,
            detail=(
                "The change is over the policy's budget ("
                + "; ".join(str(v) for v in violations)
                + "). Make a smaller change that still does the task, or split the task."
            ),
            error_code=f"budget.{violations[0].rule}",
        )
