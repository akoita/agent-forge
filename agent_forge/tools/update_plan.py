"""Let the agent write and update the session's plan document (#346)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from agent_forge.tools.base import Tool, ToolResult

if TYPE_CHECKING:
    from agent_forge.sandbox.base import Sandbox

#: Tool name the plan board and the receipt look for.
UPDATE_PLAN_TOOL = "update_plan"

_STATUSES = ("pending", "in_progress", "completed")
_MAX_STEPS = 30


class PlanBoard(Protocol):
    """Where the plan lives: the client shows it and the user edits and comments on it."""

    async def update_from_agent(self, steps: list[dict[str, Any]]) -> str:
        """Store the agent's steps and return the text the agent reads back."""
        ...


class UpdatePlanTool(Tool):
    """Write the plan, or move its steps along; returns the user's comments on them."""

    def __init__(self, board: PlanBoard) -> None:
        self._board = board

    @property
    def name(self) -> str:
        return UPDATE_PLAN_TOOL

    @property
    def description(self) -> str:
        return (
            "Write or update the plan the user sees and can edit. Send the whole list "
            "of steps each time, in order. Keep each step's id from the last result. "
            "Give each step a 'check': one shell command whose success proves the step "
            "is done (for example a test command). Mark a step in_progress before you "
            "start it: the result returns the user's comments on that step, and they "
            "come before your own idea of the step. Before you mark a step completed, "
            "run its check exactly as written, as a command of its own: only that run "
            "counts as proof."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "steps": {
                    "type": "array",
                    "maxItems": _MAX_STEPS,
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {
                                "type": "string",
                                "description": "Id from the last result; omit for a new step.",
                            },
                            "title": {"type": "string", "description": "What the step does."},
                            "check": {
                                "type": "string",
                                "description": "Shell command that passes once the step is done.",
                            },
                            "status": {"type": "string", "enum": list(_STATUSES)},
                        },
                        "required": ["title"],
                    },
                }
            },
            "required": ["steps"],
        }

    @property
    def side_effecting(self) -> bool:
        return False

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
        del sandbox
        raw = arguments.get("steps")
        if not isinstance(raw, list) or not raw:
            return ToolResult(output="", error="steps must be a non-empty list", exit_code=1)
        steps = [item for item in raw if isinstance(item, dict) and str(item.get("title", ""))]
        if not steps:
            return ToolResult(output="", error="every step needs a title", exit_code=1)
        return ToolResult(output=await self._board.update_from_agent(steps[:_MAX_STEPS]))
