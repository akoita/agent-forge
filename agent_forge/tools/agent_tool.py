"""Let one agent call another as a tool.

Build one with :meth:`agent_forge.Agent.as_tool`::

    fixer = Agent(instructions="You fix bugs.").as_tool(
        "fix_bug", "Fix a described bug.", repo="path/to/repo", verify_command="make test"
    )
    lead = Agent(tools=[fixer])

The calling agent writes the task and reads the answer. Whether the work
passed its check is decided by the check, not by either model.
"""

from __future__ import annotations

import copy
import json
import time
from typing import TYPE_CHECKING, Any

from pydantic_core import to_jsonable_python

from agent_forge.agent.refusals import CHILD_STOP_KEY, refusal_stop
from agent_forge.outside_text import METADATA_KEY
from agent_forge.tools.base import Tool, ToolResult
from agent_forge.tools.function_tool import check_tool_name

if TYPE_CHECKING:
    from agent_forge.sandbox.base import Sandbox
    from agent_forge.sdk import Agent, RunResult

__all__ = ["AgentTool"]

MAX_PATCH_CHARS = 8_000


class AgentTool(Tool):
    """A tool that gives its task to another :class:`agent_forge.Agent`.

    The called agent never edits the folder it was given: it works on a copy.
    Only its answer, its checked patch and its output files come back, so the
    call itself needs no approval. Calls in one step may run at the same time.
    """

    def __init__(self, agent: Agent, name: str, description: str, **run_options: Any) -> None:
        """Wrap *agent*; use :meth:`agent_forge.Agent.as_tool` instead."""
        self.agent = agent
        self._name = check_tool_name(name)
        self._description = description.strip()
        self._run_options = run_options

    def for_caller(self, caller: Agent) -> AgentTool:
        """This tool, asking the person *caller* asks when its agent names nobody."""
        bound = copy.copy(self)
        bound.agent = self.agent._asking_as(caller)
        return bound

    @property
    def name(self) -> str:
        """Tool name the calling model sees."""
        return self._name

    @property
    def description(self) -> str:
        """Tool description the calling model sees."""
        return self._description

    @property
    def parameters(self) -> dict[str, Any]:
        """One argument: the task."""
        return {
            "type": "object",
            "properties": {
                "task": {
                    "type": "string",
                    "description": (
                        "What the other agent should do. It does not see this conversation, "
                        "so include every fact it needs."
                    ),
                }
            },
            "required": ["task"],
            "additionalProperties": False,
        }

    @property
    def side_effecting(self) -> bool:
        """The call changes nothing by itself; the agent's own tools are gated in its run."""
        return False

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
        """Run the agent on the task and report how it ended."""
        del sandbox  # the called agent has its own
        started = time.monotonic()
        task = arguments.get("task")
        if not isinstance(task, str) or not task.strip():
            return ToolResult(output="", error="Missing required argument: task", exit_code=2)
        try:
            result = await self.agent._run_on_copy(task, **self._run_options)
        except Exception as exc:  # noqa: BLE001 - the calling model decides what to do next
            return ToolResult(
                output="",
                error=f"{self._name} could not run: {exc}",
                exit_code=1,
                execution_time_ms=_ms_since(started),
            )
        return ToolResult(
            output=_report(result),
            error=None if result.ok else f"{self._name} ended as {result.state}.",
            exit_code=0 if result.ok else 1,
            execution_time_ms=_ms_since(started),
            metadata={
                "run_id": result.run_id,
                "state": result.state,
                METADATA_KEY: result.run.outside_text,
                CHILD_STOP_KEY: refusal_stop(result.run),
            },
        )


def _ms_since(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _report(result: RunResult) -> str:
    """What the calling model reads: the outcome first, then the answer."""
    report: dict[str, Any] = {"state": result.state}
    if result.run.verification is not None:
        report["check_passed"] = result.verified
    if result.error:
        report["reason"] = result.error
    if result.output is not None:
        report["output"] = to_jsonable_python(result.output)
    if result.message:
        report["message"] = result.message
    if result.artifacts:
        report["files"] = sorted(result.artifacts)
    if result.patch:
        patch = result.patch
        if len(patch) > MAX_PATCH_CHARS:
            patch = patch[:MAX_PATCH_CHARS] + "\n... [patch cut here]"
        report["patch"] = patch
    return json.dumps(report, ensure_ascii=False)
