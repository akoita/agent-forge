"""Stop a run that keeps asking for actions that are refused.

A model that is refused can ask again in other words. Each refusal costs the
person a question, or the run a step, so the run ends after a few of them.
Nothing here ever approves an action.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

MAX_REFUSALS_IN_A_ROW = 3
MAX_REFUSALS_IN_A_RUN = 20

#: Who refused: a person, deny mode, or nobody being there to answer. A read-only
#: mode and a request that could not work are not counted, or planning would stop.
COUNTED_DECIDERS = frozenset({"human", "policy:deny", "policy:no_approver"})

#: The same arguments can mean another action each time, so each one is asked.
_DEPENDS_ON_EARLIER_CALLS = frozenset({"shell_write"})


def _key(tool_name: str, arguments: dict[str, Any]) -> str:
    return f"{tool_name} {json.dumps(arguments, sort_keys=True, default=str)}"


@dataclass
class Refusals:
    """The refused actions of one run."""

    in_a_row: int = 0
    total: int = 0
    _step: int = -1
    _refused: dict[str, str] = field(default_factory=dict)
    _categories: list[str] = field(default_factory=list)

    def earlier(self, tool_name: str, arguments: dict[str, Any]) -> str:
        """The category under which this exact call was already refused, or ``""``."""
        return self._refused.get(_key(tool_name, arguments), "")

    def refused(
        self, tool_name: str, arguments: dict[str, Any], category: str, *, step: int
    ) -> None:
        """Count a refusal. One model step counts once, however many calls it holds."""
        if tool_name not in _DEPENDS_ON_EARLIER_CALLS:
            self._refused[_key(tool_name, arguments)] = category
        if step == self._step:
            self.in_a_row = max(self.in_a_row, 1)
            return
        self._step = step
        self.in_a_row += 1
        self.total += 1
        self._categories.append(category)

    def approved(self) -> None:
        """An approval ends the run of refusals."""
        self.in_a_row = 0

    def stop_reason(self) -> str:
        """Why the run should end now, or ``""``."""
        if self.in_a_row >= MAX_REFUSALS_IN_A_ROW:
            count = f"{self.in_a_row} refused actions in a row"
        elif self.total >= MAX_REFUSALS_IN_A_RUN:
            count = f"{self.total} refused actions in this run"
        else:
            return ""
        kinds = ", ".join(dict.fromkeys(self._categories[-MAX_REFUSALS_IN_A_ROW:]))
        return f"Stopped after {count} (last: {kinds})"
