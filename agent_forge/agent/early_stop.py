"""Why a run ended before its work was done, for every interface to show."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_forge.agent.models import RunState
from agent_forge.agent.refusals import refusal_stop
from agent_forge.error_catalog import describe_error

if TYPE_CHECKING:
    from agent_forge.agent.models import AgentRun


def early_stop_reason(run: AgentRun) -> str:
    """Why agent-forge itself ended *run* early, or ``""`` when it did not.

    Covers refused actions and the step, token, cost and time limits. A run that
    failed, or that the user stopped, has its own message and gives ``""``.
    """
    if refused := refusal_stop(run):
        return refused
    if run.state not in (RunState.TIMEOUT, RunState.PAUSED) or not run.error:
        return ""
    # A budget may pause the run instead of ending it; so may the user.
    return run.error if describe_error(run.error).code == "budget" else ""
