"""Let the agent report a problem with its task or environment (#506).

In an unattended run nobody watches the transcript, so a broken environment
or an unclear task stays hidden. ``report_problem`` records a short report;
the run receipt, the CLI summary and Studio show it. The run goes on: the
agent decides whether to work around the problem or stop.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from agent_forge.tools.base import Tool, ToolResult

if TYPE_CHECKING:
    from collections.abc import Iterable

    from agent_forge.agent.journal import JournalEntry
    from agent_forge.sandbox.base import Sandbox

REPORT_PROBLEM_TOOL = "report_problem"

PROBLEM_KINDS = ("environment", "task", "tool", "other")
_MAX_DETAIL = 1000


def _clean_kind(raw: Any) -> str:
    kind = str(raw or "").strip().lower()
    return kind if kind in PROBLEM_KINDS else "other"


def _clean_detail(raw: Any) -> str:
    return " ".join(str(raw or "").split())[:_MAX_DETAIL]


class ReportProblemTool(Tool):
    """Record a problem the user should know about; changes nothing."""

    @property
    def name(self) -> str:
        return REPORT_PROBLEM_TOOL

    @property
    def description(self) -> str:
        return (
            "Tell the user about a problem with your task or environment that they need "
            "to fix or decide: for example a missing dependency or credential, a broken "
            "or flaky check, a tool that misbehaves, or a task that is unclear or "
            "contradicts the code. The report appears in the run's receipt. It does not "
            "stop the run: work around the problem if you can, or stop and explain."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": list(PROBLEM_KINDS),
                    "description": "What the problem is with.",
                },
                "detail": {
                    "type": "string",
                    "description": "What is wrong, what you saw, and what would fix it.",
                },
            },
            "required": ["kind", "detail"],
        }

    @property
    def side_effecting(self) -> bool:
        return False

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
        """Validate and record the report."""
        del sandbox
        detail = _clean_detail(arguments.get("detail"))
        if not detail:
            return ToolResult(output="", error="detail must say what is wrong", exit_code=1)
        kind = _clean_kind(arguments.get("kind"))
        return ToolResult(
            output="Reported. The user sees it in the run's receipt.",
            metadata={"problem": {"kind": kind, "detail": detail}},
        )


def problems_from_run(run: Any) -> list[dict[str, str]]:
    """Return the problems the agent reported during *run*, in order.

    Args:
        run: An agent run with ``tool_invocations``.

    Returns:
        One ``{"kind", "detail"}`` dict per successful ``report_problem`` call.
    """
    problems: list[dict[str, str]] = []
    for invocation in getattr(run, "tool_invocations", None) or []:
        meta = invocation.result.metadata
        if invocation.tool_name == REPORT_PROBLEM_TOOL and isinstance(meta, dict):
            problem = meta.get("problem")
            if isinstance(problem, dict):
                problems.append(
                    {"kind": str(problem.get("kind")), "detail": str(problem.get("detail"))}
                )
    return problems


def has_environment_problem(problems: Iterable[Any]) -> bool:
    """Whether any reported problem says the environment is broken.

    Args:
        problems: ``{"kind", "detail"}`` dicts, as ``problems_from_run`` returns.

    Returns:
        True when one of them has the kind ``environment``.
    """
    return any(isinstance(p, dict) and p.get("kind") == "environment" for p in problems)


def problems_from_journal(entries: Iterable[JournalEntry]) -> list[dict[str, str]]:
    """Return the problems a run reported, in order, from its journal.

    Args:
        entries: The run's journal entries.

    Returns:
        One ``{"kind", "detail"}`` dict per successful ``report_problem`` call.
    """
    problems: list[dict[str, str]] = []
    for entry in entries:
        if entry.kind != "action_result" or entry.data.get("tool_name") != REPORT_PROBLEM_TOOL:
            continue
        result = entry.data.get("result") or {}
        if result.get("error"):
            continue
        arguments = entry.data.get("arguments") or {}
        detail = _clean_detail(arguments.get("detail"))
        if detail:
            problems.append({"kind": _clean_kind(arguments.get("kind")), "detail": detail})
    return problems
