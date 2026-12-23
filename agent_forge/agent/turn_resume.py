"""When a model reply that was cut off may be continued by one more request."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from agent_forge.agent.budget import BudgetPolicy
from agent_forge.token_budget import MAX_STEP_OUTPUT_TOKENS, MAX_STEP_RESUMES

if TYPE_CHECKING:
    from agent_forge.agent.journal import RunJournal
    from agent_forge.agent.models import AgentRun
    from agent_forge.llm.base import LLMConfig, TokenUsage
    from agent_forge.observability import CostTracker


def run_budget_policy(run: AgentRun) -> BudgetPolicy:
    """Return the run's token, cost and time limits as one policy."""
    return BudgetPolicy(
        max_tokens=run.config.max_tokens_per_run,
        max_cost_usd=run.config.max_cost_usd,
        max_duration_seconds=run.config.max_duration_seconds,
        on_exceed=run.config.budget_action,
    )


class TurnResumes:
    """Decide, for one step, whether the provider may continue a cut-off reply.

    An instance is the step's :attr:`LLMConfig.allow_resume`. It agrees while
    the step stays under its output ceiling and its count of extra requests,
    and the run stays within its limits, the step's own usage included.
    """

    def __init__(
        self,
        run: AgentRun,
        llm_config: LLMConfig,
        tracker: CostTracker,
        journal: RunJournal,
        *,
        loop_started: float,
    ) -> None:
        self._run = run
        self._llm_config = llm_config
        self._tracker = tracker
        self._journal = journal
        self._loop_started = loop_started
        self.count = 0

    def __call__(self, usage: TokenUsage) -> bool:
        """Return whether to send one more request, given the step's usage so far."""
        if self.count >= MAX_STEP_RESUMES or usage.completion_tokens >= MAX_STEP_OUTPUT_TOKENS:
            return False
        spent = run_budget_policy(self._run).evaluate(
            total_tokens=(self._run.total_tokens + usage).budget_tokens,
            total_cost_usd=self._tracker.total_cost()
            + self._tracker.estimate(usage, self._llm_config.model),
            elapsed_seconds=time.monotonic() - self._loop_started,
        )
        if spent.exceeded:
            return False
        self.count += 1
        self._journal.append(
            "reply_resumed",
            {"resume": self.count, "completion_tokens": usage.completion_tokens},
            iteration=self._run.iterations,
        )
        return True
