"""Real agent execution for control-plane system runs (#299).

These tests deploy a system and dispatch a run that goes through the real
worker (``SubagentTicketWorker`` and the ReAct loop) and the real independent
verifier (``verify_patch_independently``). Only the model is scripted, and the
sandbox runs commands on the host in the directory it was started in.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from agent_forge.config import ForgeConfig
from agent_forge.llm.base import LLMProvider, LLMResponse, TokenUsage, ToolCall
from agent_forge.sandbox.base import ExecResult, Sandbox, SandboxConfig
from agent_forge_cloud.service.control_plane import ControlPlaneService
from agent_forge_cloud.service.control_plane_models import (
    SystemDeployRequest,
    SystemDispatchRequest,
)
from agent_forge_cloud.service.secrets_broker import HostSecretBroker
from agent_forge_cloud.service.security import TenantContext
from agent_forge_cloud.service.system_executor import (
    SystemExecutionError,
    SystemRunExecutor,
    agent_tool_registry,
)
from agent_forge_cloud.systems import parse_system_yaml

_TENANT = TenantContext(
    tenant_id="tenant-real",
    principal_id="tester",
    roles=frozenset({"admin"}),
)


class _HostSandbox(Sandbox):
    """Runs commands on the host inside the folder it was started in."""

    def __init__(self) -> None:
        self.root = Path()
        self.configs: list[SandboxConfig] = []

    def _host(self, path: str) -> Path:
        rel = path.removeprefix("/workspace").lstrip("/")
        return self.root / rel

    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        self.root = Path(repo_path)
        if config is not None:
            self.configs.append(config)

    async def exec(self, command: str, *, timeout_seconds: int = 30) -> ExecResult:
        proc = await asyncio.to_thread(  # noqa: S604 — a test double for a sandbox shell
            subprocess.run,
            command.replace("/workspace", str(self.root)),
            shell=True,
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        return ExecResult(exit_code=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)

    async def read_file(self, path: str) -> str:
        return self._host(path).read_text(encoding="utf-8")

    async def write_file(self, path: str, content: str) -> None:
        target = self._host(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    async def stop(self) -> None:
        return None

    async def is_alive(self) -> bool:
        return True


class _ScriptedLLM(LLMProvider):
    """First turn writes greet.py, second turn says it is done."""

    def __init__(self, content: str, *, delay: float = 0.0) -> None:
        self._content = content
        self._delay = delay
        self._turn = 0

    async def complete(self, messages, tools=None, config=None) -> LLMResponse:  # type: ignore[override]
        if self._delay:
            await asyncio.sleep(self._delay)
        self._turn += 1
        usage = TokenUsage(prompt_tokens=400, completion_tokens=100, total_tokens=500)
        model = config.model if config else ""
        if self._turn == 1:
            call = ToolCall(
                id="call-1",
                name="write_file",
                arguments={"path": "greet.py", "content": self._content},
            )
            return LLMResponse(
                content="", tool_calls=[call], usage=usage, model=model, finish_reason="tool_calls"
            )
        return LLMResponse(
            content="Wrote greet.py.", usage=usage, model=model, finish_reason="stop"
        )

    async def stream(self, messages, tools=None, config=None):  # type: ignore[override]
        yield await self.complete(messages, tools, config)


def _spec_yaml(
    *, verify: str, max_total_tokens: int = 40_000, max_cost: float = 1.0, extra_agent: str = ""
) -> str:
    return f"""
api_version: agent-forge.io/v1alpha1
kind: AgentSystem
metadata:
  name: real-sys
entry_agent: coder
agents:
  - id: coder
    role: worker
    instructions: Create greet.py with a greet() function that returns "hi".
    model:
      provider: anthropic
      model: claude-haiku-5-5
    secrets:
      - name: anthropic
        env_var: ANTHROPIC_API_KEY
    approvals:
      mode: auto
    budget:
      max_iterations: 4
      max_tokens: 10000
{extra_agent}
budgets:
  max_total_tokens: {max_total_tokens}
  max_total_cost_usd: {max_cost}
eval_contract:
  verify_command: "{verify}"
  min_verified_rate: 1.0
"""


def _service(
    tmp_path: Path, content: str, *, delay: float = 0.0
) -> tuple[ControlPlaneService, list[tuple[str, str]], _HostSandbox]:
    broker = HostSecretBroker()
    seen: list[tuple[str, str]] = []
    sandbox = _HostSandbox()

    def _provider(name: str, key: str, _model: str) -> LLMProvider:
        seen.append((name, key))
        return _ScriptedLLM(content, delay=delay)

    executor = SystemRunExecutor(
        broker=broker,
        config=ForgeConfig(),
        provider_factory=_provider,
        sandbox_factory=lambda _cfg: sandbox,
        max_verification_retries=0,
    )
    service = ControlPlaneService(
        service_root=tmp_path / "root",
        secret_broker=broker,
        executor_fn=executor,
        start_worker=False,
        lease_ttl_seconds=0.6,
    )
    service.store.initialize()
    return service, seen, sandbox


_CHECK = "python3 -c 'import greet, sys; sys.exit(greet.greet() != chr(104) + chr(105))'"
_GOOD = 'def greet() -> str:\n    return "hi"\n'


async def _dispatch(service: ControlPlaneService, spec: str, goal: str = "Add greet") -> str:
    service.deploy_system(_TENANT, SystemDeployRequest(spec_yaml=spec))
    exe = await service.dispatch_execution(
        _TENANT, "real-sys", SystemDispatchRequest(goal=goal, dry_run=False)
    )
    return exe.execution_id


@pytest.fixture(autouse=True)
def _host_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "brokered-test-key")


class TestRealExecution:
    async def test_dispatch_runs_real_worker_and_verifier(self, tmp_path: Path) -> None:
        service, seen, sandbox = _service(tmp_path, _GOOD)
        exe_id = await _dispatch(service, _spec_yaml(verify=_CHECK))

        assert await service.execute_once(exe_id) is True

        rec = service.store.get_execution(exe_id)
        assert rec is not None and rec.status == "completed"
        result = json.loads(rec.result_json or "{}")
        assert result["simulated"] is False
        assert result["outcome"] == "verified"
        assert result["steps"][0]["verified"] is True
        assert "+def greet()" in result["patch"]
        # The verified patch merged into the run's workspace.
        assert (rec.workspace_dir / "greet.py").read_text(encoding="utf-8") == _GOOD
        # The provider key came from the broker's lease, and the lease is gone.
        assert seen == [("anthropic", "brokered-test-key")]
        assert service.secret_broker.active_lease_count() == 0
        # Workers and checks started offline with no host environment.
        assert all(not c.network_enabled and not c.env_vars for c in sandbox.configs)
        # Real usage replaced the reservation in the tenant's quota.
        assert result["usage"]["tokens"] == 1000
        assert rec.used_tokens == 1000
        usage = service.store.get_tenant_usage(
            _TENANT.tenant_id, since=rec.created_at.replace(year=2000)
        )
        assert usage.daily_tokens == 1000

    async def test_a_file_named_like_the_check_is_in_the_patch_and_named_in_its_step(
        self, tmp_path: Path
    ) -> None:
        # Nobody answers an inbox in a hosted run, so such a change is not held.
        service, _seen, _sb = _service(tmp_path, _GOOD)
        exe_id = await _dispatch(service, _spec_yaml(verify=_CHECK))

        await service.execute_once(exe_id)

        rec = service.store.get_execution(exe_id)
        assert rec is not None and rec.status == "completed"
        result = json.loads(rec.result_json or "{}")
        assert "+def greet()" in result["patch"]
        summary = result["steps"][0]["verification_summary"]
        assert "named like a word of the check command: `greet.py`" in summary

    async def test_failed_check_is_not_verified(self, tmp_path: Path) -> None:
        service, _seen, _sb = _service(tmp_path, 'def greet() -> str:\n    return "bye"\n')
        exe_id = await _dispatch(service, _spec_yaml(verify=_CHECK))

        await service.execute_once(exe_id)

        rec = service.store.get_execution(exe_id)
        assert rec is not None
        result = json.loads(rec.result_json or "{}")
        assert result["outcome"] == "failed"
        assert result["steps"][0]["verified"] is False
        assert not (rec.workspace_dir / "greet.py").exists()

    async def test_dry_run_still_simulates(self, tmp_path: Path) -> None:
        service, seen, _sb = _service(tmp_path, _GOOD)
        service.deploy_system(_TENANT, SystemDeployRequest(spec_yaml=_spec_yaml(verify=_CHECK)))
        exe = await service.dispatch_execution(
            _TENANT, "real-sys", SystemDispatchRequest(goal="Add greet", dry_run=True)
        )
        await service.execute_once(exe.execution_id)
        rec = service.store.get_execution(exe.execution_id)
        assert rec is not None
        result = json.loads(rec.result_json or "{}")
        assert result["simulated"] is True
        assert seen == []

    async def test_cost_budget_stops_further_work(self, tmp_path: Path) -> None:
        second = """
  - id: tester
    role: worker
    instructions: Add a test for greet.
    model:
      provider: anthropic
      model: claude-haiku-5-5
    secrets:
      - name: anthropic
        env_var: ANTHROPIC_API_KEY
    approvals:
      mode: auto
    budget:
      max_iterations: 4
      max_tokens: 10000
"""
        spec = _spec_yaml(verify=_CHECK, max_cost=0.0001, extra_agent=second)
        spec = spec.replace(
            "budgets:\n", "edges:\n  - source: coder\n    target: tester\nbudgets:\n"
        )
        service, seen, _sb = _service(tmp_path, _GOOD)
        exe_id = await _dispatch(service, spec)
        # The first agent's two Haiku calls cost $0.00018, over the $0.0001 budget.
        await service.execute_once(exe_id)
        rec = service.store.get_execution(exe_id)
        assert rec is not None
        result = json.loads(rec.result_json or "{}")
        assert len(seen) == 1
        assert result["usage"]["tokens"] == 1000
        tester = next(s for s in result["steps"] if s["agent_id"] == "tester")
        assert tester["verified"] is False

    async def test_cancel_stops_a_running_execution(self, tmp_path: Path) -> None:
        service, _seen, _sb = _service(tmp_path, _GOOD, delay=5.0)
        exe_id = await _dispatch(service, _spec_yaml(verify=_CHECK))

        task = asyncio.create_task(service.execute_once(exe_id))
        await asyncio.sleep(0.4)
        service.cancel_execution(_TENANT, exe_id)
        finished = await asyncio.wait_for(task, timeout=5.0)

        assert finished is False
        rec = service.store.get_execution(exe_id)
        assert rec is not None and rec.status == "cancelled"
        assert service.secret_broker.active_lease_count() == 0

    async def test_expired_lease_is_recovered_and_runs_for_real(self, tmp_path: Path) -> None:
        service, seen, _sb = _service(tmp_path, _GOOD)
        exe_id = await _dispatch(service, _spec_yaml(verify=_CHECK))
        # A worker claimed the run and died: its lease expires.
        dead = service.store.try_claim_lease(exe_id, worker_id="dead", lease_ttl_seconds=-5.0)
        assert dead is not None

        recovered = await service.recover_executions()
        assert recovered == [exe_id]
        assert await service.execute_once(exe_id) is True

        rec = service.store.get_execution(exe_id)
        assert rec is not None and rec.status == "completed" and rec.attempt >= 2
        assert json.loads(rec.result_json or "{}")["outcome"] == "verified"
        assert len(seen) == 1


class TestPolicyResolution:
    async def test_missing_key_secret_fails_the_run(self, tmp_path: Path) -> None:
        spec = _spec_yaml(verify=_CHECK).replace(
            "    secrets:\n      - name: anthropic\n        env_var: ANTHROPIC_API_KEY\n", ""
        )
        service, seen, _sb = _service(tmp_path, _GOOD)
        exe_id = await _dispatch(service, spec)

        assert await service.execute_once(exe_id) is False

        rec = service.store.get_execution(exe_id)
        assert rec is not None and rec.status == "failed"
        assert "declares no secret for ANTHROPIC_API_KEY" in (rec.error_json or "")
        assert seen == []

    def test_tool_bindings_filter_and_refuse_mcp(self) -> None:
        from agent_forge.tools import create_default_registry

        spec = parse_system_yaml(
            _spec_yaml(verify="true").replace(
                "    approvals:\n",
                "    tools:\n      builtin: [read_file, write_file, run_shell]\n"
                "      deny_tools: [run_shell]\n    approvals:\n",
                1,
            )
        )
        tools = agent_tool_registry(spec.agents[0], create_default_registry())
        assert {d.name for d in tools.list_definitions()} == {"read_file", "write_file"}

        with_mcp = spec.agents[0].model_copy(
            update={"tools": spec.agents[0].tools.model_copy(update={"mcp_servers": ["x"]})}
        )
        with pytest.raises(SystemExecutionError, match="built-in tools only"):
            agent_tool_registry(with_mcp, create_default_registry())


def test_usage_meter_starts_a_run_only_when_its_budget_fits() -> None:
    from agent_forge_cloud.service.system_executor import UsageMeter

    meter = UsageMeter(max_tokens=100, max_cost_usd=0.5, tokens=60, cost_usd=0.1)
    assert meter.exhausted(40) == ""
    assert "token budget" in meter.exhausted(41)
    meter.cost_usd = 0.5
    assert "cost budget" in meter.exhausted(0)


def test_usage_meter_counts_a_worker_the_way_its_own_budget_does() -> None:
    from agent_forge.orchestration.super_agent_work import WorkerExecutionResult
    from agent_forge_cloud.service.system_executor import UsageMeter

    meter = UsageMeter(max_tokens=1_000)
    # Mostly cached input: 5,000 tokens that used 700 of the worker's budget.
    meter.add(
        WorkerExecutionResult(success=True, tokens_used=5_000, metadata={"budget_tokens": 700})
    )
    assert meter.tokens == 700
    meter.add(WorkerExecutionResult(success=True, tokens_used=300))
    assert meter.tokens == 1_000
