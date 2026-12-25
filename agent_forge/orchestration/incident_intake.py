"""An incident issue becomes two tickets: a failing test, then a verified fix (#863).

An issue that carries the incident label is not planned like other issues. Its
first ticket writes a test that fails because of the incident, and changes
nothing else. Its second ticket fixes the code until that test and the folder's
whole check pass, without editing a test. So the fix is proven against a test
that was shown to fail before it.

Both rules are enforced by the independent check, not by the worker's prompt
(:mod:`agent_forge.orchestration.super_agent_guards`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from agent_forge.orchestration.super_agent import (
    ProjectContextSnapshot,
    ProjectInput,
    RiskLevel,
    TicketBudget,
    TicketDraft,
    TicketKind,
)
from agent_forge.orchestration.super_agent_guards import (
    CHECK_MODE_KEY,
    KEEP_TESTS,
    MUST_FAIL_FIRST,
)
from agent_forge.orchestration.super_agent_work import CHECK_COMMAND_KEY
from agent_forge.token_budget import DEFAULT_TICKET_STEPS, DEFAULT_TICKET_TOKENS

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from agent_forge.orchestration.issue_intake import Issue
    from agent_forge.orchestration.super_agent import RouteResult, SuperAgentRouter

INCIDENT_STEP_KEY = "incident_step"
"""Ticket metadata: ``"test"`` or ``"fix"``, the ticket's step for an incident."""

_TEST_GOAL = """\
An incident was reported. Write a test that reproduces it.

Rules for this step, which the check enforces:
- Add new test files only. Do not change or delete any existing file.
- Do not fix the fault. The next step does that.
- The new test must fail on the code as it is now, for the reason the incident
  describes. Every other test must still pass.

The incident:

{report}"""

_FIX_GOAL = """\
An incident was reported, and the previous step added a test that fails because
of it. Fix the fault.

Rules for this step, which the check enforces:
- The failing test and the folder's whole check must pass.
- Do not edit or delete any existing test, the new one included. You may add tests.

The incident:

{report}"""


def is_incident(issue: Issue, incident_label: str) -> bool:
    """Whether *issue* carries the incident label. An empty label turns the step off."""
    wanted = incident_label.strip()
    return bool(wanted) and wanted in issue.labels


def incident_drafts(title: str, report: str, verify_command: str) -> list[TicketDraft]:
    """Return the two tickets of an incident: the failing test, then the fix.

    Args:
        title: The incident in one line.
        report: The whole report, given to both workers.
        verify_command: The folder's check. The test step runs it with and
            without the new test; the fix step runs it as usual.
    """
    short = title[:60].rstrip() + ("..." if len(title) > 60 else "")
    budget = TicketBudget(max_iterations=DEFAULT_TICKET_STEPS, max_tokens=DEFAULT_TICKET_TOKENS)
    return [
        TicketDraft(
            title=f"Failing test: {short}",
            goal=_TEST_GOAL.format(report=report),
            kind=TicketKind.TEST,
            scope_globs=["**"],
            risk_level=RiskLevel.LOW,
            budget=budget,
            metadata={
                INCIDENT_STEP_KEY: "test",
                CHECK_MODE_KEY: MUST_FAIL_FIRST,
                CHECK_COMMAND_KEY: verify_command.strip(),
            },
        ),
        TicketDraft(
            title=f"Fix: {short}",
            goal=_FIX_GOAL.format(report=report),
            kind=TicketKind.FIX,
            depends_on_indices=[0],
            scope_globs=["**"],
            risk_level=RiskLevel.MEDIUM,
            budget=budget,
            metadata={INCIDENT_STEP_KEY: "fix", CHECK_MODE_KEY: KEEP_TESTS},
        ),
    ]


async def route_incident(
    router: SuperAgentRouter,
    issue: Issue,
    report: str,
    *,
    verify_command: str,
    metadata: dict[str, Any],
) -> RouteResult:
    """Route *issue* as an incident: the router admits the two tickets, no planner runs.

    Args:
        router: Admits the tickets into its ledger.
        issue: The incident's issue.
        report: The request text both workers read.
        verify_command: The folder's check; it must not be empty.
        metadata: Stored on the input, as for any issue.

    Raises:
        ValueError: No verify command is set, so a failing test could not be shown.
    """
    if not verify_command.strip():
        raise ValueError(
            f"Issue #{issue.number} is an incident, and an incident needs a verify command: "
            "its first step must show a test that fails. Set super_agent.verify_command, "
            "or remove the incident label to take it as an ordinary issue."
        )
    drafts = incident_drafts(issue.title, report, verify_command)

    async def _planned(
        _input: ProjectInput, _context: ProjectContextSnapshot, _limit: int
    ) -> Sequence[TicketDraft]:
        return drafts

    # The router plans through this hook. It is swapped for this one input, so
    # that admission, lanes and events stay the router's own.
    hook: Callable[..., Awaitable[Sequence[TicketDraft]]] | None = router._planner_fn
    router._planner_fn = _planned
    try:
        return await router.route_input(
            report,
            source="issue",
            idempotency_key=issue.key,
            metadata={**metadata, "incident": True},
        )
    finally:
        router._planner_fn = hook


__all__ = ["INCIDENT_STEP_KEY", "incident_drafts", "is_incident", "route_incident"]
