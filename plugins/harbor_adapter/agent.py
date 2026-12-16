"""Harbor agent that runs Agent Forge in a benchmark's task container.

Use it with Harbor's import-path agent option::

    harbor run -p <task-or-dataset> \
        --agent plugins.harbor_adapter.agent:AgentForgeHarborAgent \
        --model gemini-4-hydrogen

The model is an Agent Forge model profile from ``agent-forge.toml``. Pass
``--model agent-forge/oracle --ak oracle_task_dir=<task dir>`` to run the
deterministic oracle instead of a live model. See ``plugins/harbor_adapter/README.md``.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from harbor.agents.base import BaseAgent

import agent_forge
from plugins.harbor_adapter.run import HarborRunSettings, run_in_environment

if TYPE_CHECKING:
    from harbor.environments.base import BaseEnvironment
    from harbor.models.agent.context import AgentContext


def _network_enabled(environment: BaseEnvironment) -> bool:
    try:
        mode = environment.network_policy.network_mode
    except Exception:  # noqa: BLE001 - description only; default to the safe value
        return False
    return str(getattr(mode, "value", mode)) != "no-network"


def _environment_type(environment: BaseEnvironment) -> str:
    try:
        env_type = environment.type()
    except Exception:  # noqa: BLE001 - recorded metadata only
        return type(environment).__name__
    return str(getattr(env_type, "value", env_type))


class AgentForgeHarborAgent(BaseAgent):
    """Run one Agent Forge task per Harbor trial and report tokens, cost and trajectory.

    Agent kwargs (``--ak key=value``):
        max_iterations: ReAct turn budget (default 50).
        max_tokens: Token budget (default 1,000,000).
        max_cost_usd: Optional spend cap for the trial.
        command_timeout_seconds: Cap for each shell command (default 600).
        oracle_task_dir: Task directory for ``--model agent-forge/oracle``.
        spend_ledger: Ledger file that caps total spend across trials and jobs.
        spend_cap_usd: Total cap for the ledger. Needs ``max_cost_usd`` per trial.
        isolate_git_history: ``true`` hides Git commits that ``HEAD`` cannot
            reach while the agent runs.
    """

    def __init__(
        self,
        logs_dir: Path,
        model_name: str | None = None,
        *,
        max_iterations: int | str = 50,
        max_tokens: int | str = 1_000_000,
        max_cost_usd: float | str | None = None,
        command_timeout_seconds: int | str = 600,
        oracle_task_dir: str | None = None,
        spend_ledger: str | None = None,
        spend_cap_usd: float | str | None = None,
        isolate_git_history: bool | str = False,
        agent_timeout_sec: float | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(logs_dir=logs_dir, model_name=model_name, **kwargs)
        self._max_iterations = int(max_iterations)
        self._max_tokens = int(max_tokens)
        self._max_cost_usd = float(max_cost_usd) if max_cost_usd not in (None, "") else None
        self._command_timeout = int(command_timeout_seconds)
        self._oracle_task_dir = Path(oracle_task_dir).expanduser() if oracle_task_dir else None
        self._agent_timeout_sec = agent_timeout_sec
        self._spend_ledger = spend_ledger or None
        self._spend_cap_usd = float(spend_cap_usd) if spend_cap_usd not in (None, "") else None
        self._isolate_git_history = str(isolate_git_history).lower() in {"1", "true", "yes"}

    @staticmethod
    def name() -> str:
        """Return the agent name shown in Harbor results."""
        return "agent-forge"

    def version(self) -> str:
        """Return the installed Agent Forge version."""
        return agent_forge.__version__

    async def setup(self, environment: BaseEnvironment) -> None:
        """Nothing to install: Agent Forge runs in the Harbor process on the host."""
        del environment

    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        """Run Agent Forge on *instruction* and fill *context* with usage and metadata."""
        if not self.model_name:
            msg = "Pass --model <agent-forge profile> or --model agent-forge/oracle."
            raise ValueError(msg)
        settings = HarborRunSettings(
            model_name=self.model_name,
            max_iterations=self._max_iterations,
            max_tokens=self._max_tokens,
            max_cost_usd=self._max_cost_usd,
            max_duration_seconds=self._agent_timeout_sec,
            command_timeout_seconds=self._command_timeout,
            network_enabled=_network_enabled(environment),
            environment_type=_environment_type(environment),
            spend_ledger=self._spend_ledger,
            spend_cap_usd=self._spend_cap_usd,
            isolate_git_history=self._isolate_git_history,
        )
        oracle_solution = self._oracle_task_dir / "solution" if self._oracle_task_dir else None
        result = await run_in_environment(
            instruction,
            environment,
            settings,
            logs_dir=self.logs_dir,
            oracle_solution_dir=oracle_solution,
        )
        context.n_input_tokens = result.input_tokens
        context.n_cache_tokens = result.cached_input_tokens
        context.n_output_tokens = result.output_tokens
        context.cost_usd = result.cost_usd
        context.metadata = {
            **result.metadata,
            "run_state": result.run_state,
            "iterations": result.iterations,
            "duration_seconds": result.duration_seconds,
            "error": result.error,
            "tool_calls": len(result.trajectory),
        }


__all__ = ["AgentForgeHarborAgent"]
