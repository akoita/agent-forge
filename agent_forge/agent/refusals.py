"""Stop a run that keeps asking for actions that are refused.

A model that is refused can ask again, in the same or other words. Each refusal costs the
person a question, or the run a step, so the run ends after a few of them.
Nothing here ever approves an action.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_forge.agent.approvals import ApprovalDecision
    from agent_forge.tools.base import ToolResult

MAX_REFUSALS_IN_A_ROW = 3
MAX_REFUSALS_IN_A_RUN = 20

#: Who refused: a person, deny mode, or nobody being there to answer. A read-only
#: mode and a request that could not work are not counted, or planning would stop.
COUNTED_DECIDERS = frozenset({"human", "policy:deny", "policy:no_approver"})

#: Result metadata of a subagent tool: why the subagent stopped for refusals.
CHILD_STOP_KEY = "stopped_on_refusals"

#: Result metadata of a subagent tool: how many refused actions it had.
CHILD_COUNT_KEY = "refused_actions"

#: What the model is told when one more refused action would end the run.
LAST_CHANCE_NOTE = (
    "If one more action is refused, the run ends. Go on without it, or report that you could not."
)


@dataclass
class Refusals:
    """The refused actions of one run."""

    in_a_row: int = 0
    total: int = 0
    _step: int = -1
    _categories: list[str] = field(default_factory=list)
    _child: str = ""

    def refused(self, category: str, *, step: int | None) -> None:
        """Count a refusal. One model step counts once, however many calls it holds.

        ``None`` counts on its own: a script in Code Mode makes its calls one
        after another, so each refused one is a new try.
        """
        if step is not None:
            if step == self._step:
                self.in_a_row = max(self.in_a_row, 1)
                return
            self._step = step
        self.in_a_row += 1
        self.total += 1
        self._categories.append(category)

    def approved(self) -> None:
        """A person's yes starts the count in a row over."""
        self.in_a_row = 0

    def count(self, category: str, decision: ApprovalDecision, *, step: int | None) -> str:
        """Count a gate's decision.

        Returns:
            What to add to a denial that leaves one refusal before the run ends.
        """
        if decision.approved:
            if decision.decided_by == "human" and not decision.by_rule:
                self.approved()
            return ""
        if decision.decided_by not in COUNTED_DECIDERS:
            return ""
        self.refused(category, step=step)
        return f" {LAST_CHANCE_NOTE}" if self.last_chance() else ""

    def inherit(self, result: ToolResult) -> None:
        """Add what a subagent was refused, and end this run too when that stopped it.

        Its refusals count in this run's total, so work split over several
        subagents does not get a new limit with each of them.
        """
        metadata = getattr(result, "metadata", None)
        if not isinstance(metadata, dict):
            return
        reason = metadata.get(CHILD_STOP_KEY)
        if isinstance(reason, str) and reason:
            self._child = reason
        count = metadata.get(CHILD_COUNT_KEY)
        if isinstance(count, int) and count > 0:
            self.total += count
            self._categories.append("in a subagent")

    def last_chance(self) -> bool:
        """Whether the next refused step ends the run."""
        return self.in_a_row == MAX_REFUSALS_IN_A_ROW - 1 or self.total == MAX_REFUSALS_IN_A_RUN - 1

    def to_record(self) -> dict[str, object]:
        """The counts as plain JSON, so that a run that resumes keeps them."""
        return {"in_a_row": self.in_a_row, "total": self.total, "categories": self._categories[-3:]}

    @classmethod
    def from_record(cls, data: object) -> Refusals:
        """Restore :meth:`to_record`; anything else starts at zero."""
        if not isinstance(data, dict):
            return cls()
        return cls(
            in_a_row=int(data.get("in_a_row", 0)),
            total=int(data.get("total", 0)),
            _categories=[str(item) for item in data.get("categories", [])],
        )

    def stop_reason(self) -> str:
        """Why the run should end now, or ``""``."""
        if self._child:
            return f"A subagent stopped. {self._child}"
        if self.in_a_row >= MAX_REFUSALS_IN_A_ROW:
            count = f"{self.in_a_row} refused actions in a row"
        elif self.total >= MAX_REFUSALS_IN_A_RUN:
            count = f"{self.total} refused actions in this run"
        else:
            return ""
        kinds = ", ".join(dict.fromkeys(self._categories[-MAX_REFUSALS_IN_A_ROW:]))
        return f"Stopped after {count} (last: {kinds}). Send a message to go on."


def refused_count(run: object) -> int:
    """How many actions of *run* were refused, its subagents' included."""
    refusals = getattr(run, "refusals", None)
    return refusals.total if isinstance(refusals, Refusals) else 0


def refusal_stop(run: object) -> str:
    """Why *run* ended for its refused actions, or ``""`` when it did not."""
    refusals = getattr(run, "refusals", None)
    return refusals.stop_reason() if isinstance(refusals, Refusals) else ""
