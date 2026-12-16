"""Run one Agent Forge task inside a Harbor environment through the runner contract.

This module does not import Harbor, so it can be unit-tested with a fake
environment. :mod:`plugins.harbor_adapter.agent` wraps it in a Harbor agent.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import agent_forge
from agent_forge.agent.models import AgentConfig
from agent_forge.agent.runner import run_agent_task
from agent_forge.config import load_config
from agent_forge.llm.base import LLMProvider, LLMResponse, TokenUsage, ToolCall
from agent_forge.observability.cost import _estimate_cost, pricing_override_from_per_million
from plugins.harbor_adapter.budget import Reservation, SpendLedger
from plugins.harbor_adapter.git_history import (
    HiddenHistory,
    hide_git_history,
    restore_git_objects,
)
from plugins.harbor_adapter.sandbox import HarborEnvironmentSandbox

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from agent_forge.agent.models import AgentRun
    from agent_forge.config import ForgeConfig, ModelProfileSettings
    from agent_forge.llm.base import LLMConfig, Message, ToolDefinition
    from agent_forge.sandbox.base import Sandbox, SandboxConfig
    from plugins.harbor_adapter.sandbox import HarborEnvironmentLike

ORACLE_MODEL = "agent-forge/oracle"
"""Model name that selects the deterministic oracle instead of a live model."""

ORACLE_SOLUTION_DIR = "/solution"
RESULT_FILENAME = "agent-forge-result.json"


@dataclass
class HarborRunSettings:
    """Budget and model selection for one Harbor trial.

    Attributes:
        model_name: An Agent Forge model profile from ``agent-forge.toml`` (for
            example ``gemini-4-hydrogen``), or :data:`ORACLE_MODEL`.
        max_iterations: ReAct turn budget.
        max_tokens: Token budget for the run.
        max_cost_usd: Optional spend cap for the run.
        max_duration_seconds: Optional wall-clock cap, usually Harbor's agent timeout.
        command_timeout_seconds: Cap for each shell command.
        network_enabled: Whether the task container allows network access.
            Only used to describe the sandbox to the model.
        environment_type: Harbor environment type, recorded in the result.
        spend_ledger: Optional ledger file shared by every trial of a budget.
            Requires ``max_cost_usd`` and ``spend_cap_usd`` for live models.
        spend_cap_usd: Total cap for every trial on ``spend_ledger``.
        isolate_git_history: Hide Git commits that ``HEAD`` cannot reach while
            the agent runs, and restore their objects for the verifier.
    """

    model_name: str
    max_iterations: int = 50
    max_tokens: int = 1_000_000
    max_cost_usd: float | None = None
    max_duration_seconds: float | None = None
    command_timeout_seconds: int = 600
    network_enabled: bool = False
    environment_type: str = "unknown"
    spend_ledger: str | None = None
    spend_cap_usd: float | None = None
    isolate_git_history: bool = False

    @property
    def is_oracle(self) -> bool:
        """Whether this run uses the deterministic oracle."""
        return self.model_name == ORACLE_MODEL


@dataclass
class HarborRunResult:
    """Outcome of one Agent Forge run inside a Harbor trial.

    Harbor's verifier, not this result, decides whether the task passed.
    """

    run_state: str
    iterations: int
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    cost_usd: float
    duration_seconds: float
    error: str | None
    metadata: dict[str, Any] = field(default_factory=dict)
    trajectory: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a JSON-compatible dict."""
        return asdict(self)


class OracleLLM(LLMProvider):
    """Deterministic provider that runs the task's reference solution.

    It asks for one ``run_shell`` call of ``bash /solution/solve.sh`` and then
    stops. It exercises the adapter, sandbox, tools and Harbor verifier
    without calling a model.
    """

    MODEL_ID = "scripted-harbor-oracle"

    def __init__(self, solve_script: str = f"{ORACLE_SOLUTION_DIR}/solve.sh") -> None:
        self._turns = [
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="call_oracle_solve",
                        name="run_shell",
                        arguments={"command": f"bash {solve_script}"},
                    )
                ],
                usage=TokenUsage(prompt_tokens=100, completion_tokens=20, total_tokens=120),
                model=self.MODEL_ID,
                finish_reason="tool_calls",
                reported_model=self.MODEL_ID,
            ),
            LLMResponse(
                content="Ran the reference solution.",
                usage=TokenUsage(prompt_tokens=110, completion_tokens=10, total_tokens=120),
                model=self.MODEL_ID,
                finish_reason="stop",
                reported_model=self.MODEL_ID,
            ),
        ]
        self._cursor = 0

    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> LLMResponse:
        """Return the next scripted turn."""
        del messages, tools, config
        turn = self._turns[min(self._cursor, len(self._turns) - 1)]
        self._cursor += 1
        return turn

    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> AsyncIterator[LLMResponse]:
        """Yield the next scripted turn as a single chunk."""
        yield await self.complete(messages, tools=tools, config=config)


def harness_commit() -> str:
    """Return the git commit of the installed Agent Forge checkout, or ``unknown``."""
    package_dir = Path(agent_forge.__file__).resolve().parent
    try:
        res = subprocess.run(  # noqa: S603 - fixed git argv, no user input
            ["git", "-C", str(package_dir), "rev-parse", "HEAD"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except OSError:
        return "unknown"
    return res.stdout.strip() if res.returncode == 0 and res.stdout.strip() else "unknown"


def _resolve_live_profile(cfg: ForgeConfig, name: str) -> tuple[ModelProfileSettings, str]:
    from agent_forge.llm.qualification import resolve_model_profile, resolve_profile_credentials

    profile = resolve_model_profile(cfg, name)
    key_env, api_key, key_required = resolve_profile_credentials(cfg, profile)
    if key_required and not api_key:
        msg = f"Missing credential variable {key_env} for model profile '{name}'."
        raise ValueError(msg)
    return profile, api_key


def _agent_config(
    settings: HarborRunSettings, profile: ModelProfileSettings | None, cfg: ForgeConfig
) -> AgentConfig:
    agent_cfg = AgentConfig(
        max_iterations=settings.max_iterations,
        max_tokens_per_run=settings.max_tokens,
        max_cost_usd=settings.max_cost_usd,
        max_duration_seconds=settings.max_duration_seconds,
        context_enabled=False,
    )
    if profile is None:
        agent_cfg.provider = "deterministic"
        agent_cfg.model = OracleLLM.MODEL_ID
        return agent_cfg
    agent_cfg.provider = profile.provider
    agent_cfg.model = profile.model
    agent_cfg.temperature = (
        profile.temperature if profile.temperature is not None else cfg.agent.temperature
    )
    agent_cfg.reasoning_effort = profile.reasoning_effort
    agent_cfg.thinking_mode = profile.thinking_mode
    agent_cfg.thinking_budget_tokens = profile.thinking_budget_tokens
    agent_cfg.thinking_level = profile.thinking_level
    return agent_cfg


def estimate_profile_cost(usage: TokenUsage, profile: ModelProfileSettings) -> float:
    """Estimate USD cost from profile rates, else the vendored pricing table."""
    rates = pricing_override_from_per_million(
        profile.input_cost_per_million,
        profile.output_cost_per_million,
        cache_read_cost_per_million=profile.cache_read_cost_per_million,
    )
    overrides = {profile.model: rates} if rates is not None else None
    return _estimate_cost(usage, profile.model, pricing_overrides=overrides)


def _trajectory(run: AgentRun) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for inv in run.tool_invocations:
        result = inv.result
        steps.append(
            {
                "tool": inv.tool_name,
                "arguments": inv.arguments,
                "exit_code": getattr(result, "exit_code", None),
                "success": getattr(result, "error", None) is None
                and getattr(result, "exit_code", 0) == 0,
                "output": str(getattr(result, "output", ""))[:4000],
                "error": getattr(result, "error", None),
            }
        )
    return steps


def build_metadata(
    settings: HarborRunSettings,
    agent_cfg: AgentConfig,
    *,
    profile_name: str | None,
    workdir: str | None,
) -> dict[str, Any]:
    """Record what another person needs to reproduce this run."""
    return {
        "harness": "agent-forge",
        "harness_version": agent_forge.__version__,
        "harness_commit": harness_commit(),
        "model_profile": profile_name,
        "provider": agent_cfg.provider,
        "model_id": agent_cfg.model,
        "deterministic_oracle": settings.is_oracle,
        "temperature": agent_cfg.temperature,
        "reasoning": {
            "reasoning_effort": agent_cfg.reasoning_effort,
            "thinking_mode": agent_cfg.thinking_mode,
            "thinking_budget_tokens": agent_cfg.thinking_budget_tokens,
            "thinking_level": agent_cfg.thinking_level,
        },
        "sandbox": {
            "backend": "harbor",
            "environment_type": settings.environment_type,
            "workdir": workdir,
            "network_enabled": settings.network_enabled,
            "command_timeout_seconds": settings.command_timeout_seconds,
            "isolate_git_history": settings.isolate_git_history,
        },
        "budget": {
            "max_iterations": settings.max_iterations,
            "max_tokens": settings.max_tokens,
            "max_cost_usd": settings.max_cost_usd,
            "max_duration_seconds": settings.max_duration_seconds,
            "spend_cap_usd": settings.spend_cap_usd if settings.spend_ledger else None,
        },
    }


async def _upload_oracle_solution(
    environment: HarborEnvironmentLike, oracle_solution_dir: Path | None
) -> None:
    if oracle_solution_dir is None or not (oracle_solution_dir / "solve.sh").is_file():
        msg = "The deterministic oracle needs oracle_task_dir with solution/solve.sh."
        raise ValueError(msg)
    await environment.exec(f"mkdir -p {ORACLE_SOLUTION_DIR}", timeout_sec=30)
    for path in sorted(oracle_solution_dir.rglob("*")):
        if path.is_file():
            rel = path.relative_to(oracle_solution_dir).as_posix()
            target = f"{ORACLE_SOLUTION_DIR}/{rel}"
            parent = shlex.quote(Path(target).parent.as_posix())
            await environment.exec(f"mkdir -p {parent}", timeout_sec=30)
            await environment.upload_file(path, target)


def _reserve_budget(
    settings: HarborRunSettings, *, live: bool
) -> tuple[SpendLedger | None, Reservation | None]:
    """Reserve this trial's cap on the shared ledger and lower the cap to the grant."""
    if not live or not settings.spend_ledger:
        return None, None
    if settings.spend_cap_usd is None or settings.max_cost_usd is None:
        msg = "A spend ledger needs both spend_cap_usd and max_cost_usd."
        raise ValueError(msg)
    ledger = SpendLedger(settings.spend_ledger, settings.spend_cap_usd)
    reservation = ledger.reserve(settings.max_cost_usd, label=settings.model_name)
    settings.max_cost_usd = reservation.granted_usd
    return ledger, reservation


async def _hide_history(
    settings: HarborRunSettings, environment: HarborEnvironmentLike, host_dir: Path
) -> tuple[HiddenHistory | None, dict[str, Any]]:
    if not settings.isolate_git_history:
        return None, {}
    hidden = await hide_git_history(environment, host_dir)
    return hidden, {
        "repository": hidden.repo_root if hidden else None,
        "commits_before": hidden.commits_before if hidden else None,
        "commits_visible": hidden.commits_after if hidden else None,
    }


async def run_in_environment(
    instruction: str,
    environment: HarborEnvironmentLike,
    settings: HarborRunSettings,
    *,
    logs_dir: Path | None = None,
    oracle_solution_dir: Path | None = None,
    cfg: ForgeConfig | None = None,
) -> HarborRunResult:
    """Run *instruction* in a Harbor environment with Agent Forge's runner contract.

    Args:
        instruction: Task instruction from Harbor.
        environment: A started Harbor environment (or a compatible fake).
        settings: Model selection and budget.
        logs_dir: Host directory for ``agent-forge-result.json``. Skipped when None.
        oracle_solution_dir: Host path of the task's ``solution/`` directory.
            Required when ``settings.is_oracle``; uploaded to ``/solution``.
        cfg: Agent Forge config. Defaults to :func:`agent_forge.config.load_config`.

    Returns:
        The run outcome. Harbor's verifier grades the task separately.
    """
    cfg = cfg or load_config()
    cfg.context.enabled = False
    cfg.subagents.enabled = False
    cfg.sandbox.backend = "harbor"
    cfg.sandbox.image = f"harbor:{settings.environment_type}"
    cfg.sandbox.network_enabled = settings.network_enabled
    cfg.sandbox.timeout_seconds = settings.command_timeout_seconds

    profile: ModelProfileSettings | None = None
    profile_name: str | None = None
    api_key = ""
    if settings.is_oracle:
        await _upload_oracle_solution(environment, oracle_solution_dir)
    else:
        profile_name = settings.model_name
        profile, api_key = _resolve_live_profile(cfg, profile_name)

    ledger, reservation = _reserve_budget(settings, live=profile is not None)

    agent_cfg = _agent_config(settings, profile, cfg)
    sandbox = HarborEnvironmentSandbox(environment)

    def _sandbox_factory(_cfg: SandboxConfig) -> Sandbox:
        return sandbox

    def _provider_factory(_provider: str, _key: str) -> LLMProvider:
        if profile is None:
            return OracleLLM()
        from agent_forge.llm.qualification import _create_profile_provider

        return _create_profile_provider(cfg, profile, api_key)

    def _tools_factory() -> Any:
        from agent_forge.tools import create_default_registry

        return create_default_registry(load_plugins=False)

    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="af-harbor-repo-") as host_repo:
        hidden, git_meta = await _hide_history(
            settings, environment, Path(host_repo) / "git-backup"
        )
        try:
            # If the run raises, an open reservation keeps counting its full grant.
            run = await run_agent_task(
                instruction,
                host_repo,
                cfg,
                agent_cfg,
                agent_cfg.provider,
                api_key,
                discover_extensions=False,
                tools_factory=_tools_factory,
                sandbox_factory=_sandbox_factory,
                provider_factory=_provider_factory,
            )
        finally:
            if hidden is not None:
                await restore_git_objects(environment, hidden)
    usage = run.total_tokens
    cost = 0.0 if profile is None else estimate_profile_cost(usage, profile)
    if ledger is not None and reservation is not None:
        ledger.settle(reservation, cost)
    result = HarborRunResult(
        run_state=run.state.value,
        iterations=run.iterations,
        input_tokens=usage.prompt_tokens,
        cached_input_tokens=usage.cached_prompt_tokens,
        output_tokens=usage.completion_tokens,
        cost_usd=cost,
        duration_seconds=round(time.monotonic() - started, 3),
        error=run.error,
        metadata={
            **build_metadata(
                settings, agent_cfg, profile_name=profile_name, workdir=sandbox.workdir
            ),
            **({"git_history": git_meta} if git_meta else {}),
        },
        trajectory=_trajectory(run),
    )
    if logs_dir is not None:
        logs_dir.mkdir(parents=True, exist_ok=True)
        (logs_dir / RESULT_FILENAME).write_text(
            json.dumps(result.to_dict(), indent=2, default=str), encoding="utf-8"
        )
    return result


__all__ = [
    "ORACLE_MODEL",
    "RESULT_FILENAME",
    "HarborRunResult",
    "HarborRunSettings",
    "OracleLLM",
    "build_metadata",
    "estimate_profile_cost",
    "harness_commit",
    "run_in_environment",
]
