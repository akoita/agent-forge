"""Stop a run that keeps asking for actions that are refused.

A model that is refused can ask again, in the same or other words. Each refusal costs the
person a question, or the run a step, so the run ends after a few of them.
Nothing here ever approves an action.
"""

from __future__ import annotations

from dataclasses import dataclass, field

MAX_REFUSALS_IN_A_ROW = 3
MAX_REFUSALS_IN_A_RUN = 20

#: Who refused: a person, deny mode, or nobody being there to answer. A read-only
#: mode and a request that could not work are not counted, or planning would stop.
COUNTED_DECIDERS = frozenset({"human", "policy:deny", "policy:no_approver"})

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

    def refused(self, category: str, *, step: int) -> None:
        """Count a refusal. One model step counts once, however many calls it holds."""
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

    def last_chance(self) -> bool:
        """Whether the next refused step ends the run."""
        return self.in_a_row == MAX_REFUSALS_IN_A_ROW - 1 or self.total == MAX_REFUSALS_IN_A_RUN - 1

    def stop_reason(self) -> str:
        """Why the run should end now, or ``""``."""
        if self.in_a_row >= MAX_REFUSALS_IN_A_ROW:
            count = f"{self.in_a_row} refused actions in a row"
        elif self.total >= MAX_REFUSALS_IN_A_RUN:
            count = f"{self.total} refused actions in this run"
        else:
            return ""
        kinds = ", ".join(dict.fromkeys(self._categories[-MAX_REFUSALS_IN_A_ROW:]))
        return f"Stopped after {count} (last: {kinds}). Send a message to go on."


def refusal_stop(run: object) -> str:
    """Why *run* ended for its refused actions, or ``""`` when it did not."""
    refusals = getattr(run, "refusals", None)
    return refusals.stop_reason() if isinstance(refusals, Refusals) else ""
