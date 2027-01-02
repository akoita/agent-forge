"""A support triage agent, and how to score it on a file of cases.

    agent-forge score run examples/scoring/triage.py:triage examples/scoring/cases.yaml
    agent-forge score run examples/scoring/triage.py:scripted examples/scoring/cases.yaml

The second one needs no key: a scripted model answers, so CI runs it. It shows
that the cases and checks work, not how good a model is.
Guide: docs/features/score-your-agent.md
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

from agent_forge import Agent, RunResult

if TYPE_CHECKING:
    from agent_forge.scoring import Answer, Case


class Ticket(BaseModel):
    """What the support team needs to route a message."""

    area: Literal["billing", "login", "bug", "other"]
    urgent: bool
    summary: str


def triage(case: Case, **options: Any) -> RunResult:
    """What is scored: turn one customer message into a ticket."""
    agent = Agent(
        instructions=(
            "Triage one customer message. Urgent means that the customer cannot work or "
            "lost money. Write the summary in English, in one sentence."
        ),
        max_cost_usd=0.05,
        **options,
    )
    return agent.run_sync(case.input, output_type=Ticket)


def short_summary(answer: Answer) -> bool | str:
    """A check used by cases.yaml: return True, or the reason it fails."""
    words = len(answer.output.summary.split())
    return words <= 20 or f"the summary has {words} words, more than 20"


SCRIPT = {
    "charged-twice": ("billing", True, "The customer was charged twice."),
    "cannot-sign-in": ("login", True, "The customer cannot sign in since the update."),
    "french-question": ("other", False, "The customer asks for the opening hours."),
}


def scripted(case: Case) -> RunResult:
    """The same, with a scripted model and a test sandbox."""
    from agent_forge.testing import FolderSandbox, ScriptedModel, call, reply

    area, urgent, summary = SCRIPT[case.id]
    model = ScriptedModel(
        [call("submit_result", area=area, urgent=urgent, summary=summary), reply("Done.")]
    )
    return triage(
        case,
        provider_factory=model.factory,
        sandbox_factory=FolderSandbox.factory,
        api_key="unused",
    )
