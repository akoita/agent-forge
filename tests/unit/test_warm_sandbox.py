"""Warm sandboxes for interactive sessions keep one sandbox across turns (#356)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, ClassVar
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.runner import run_agent_task
from agent_forge.config import ForgeConfig
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.warm import WarmSandbox, WarmSandboxPool
from agent_forge.tools.base import ToolRegistry

if TYPE_CHECKING:
    from pathlib import Path


class _FakeSandbox:
    """Records lifecycle calls; enough of the Sandbox interface for the warm pool."""

    instances: ClassVar[list[_FakeSandbox]] = []

    def __init__(self, config: SandboxConfig) -> None:
        self.config = config
        self.started_with: str | None = None
        self.stopped = False
        self.sessions_closed = False
        self.alive = True
        _FakeSandbox.instances.append(self)

    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        self.started_with = repo_path

    async def stop(self) -> None:
        self.stopped = True
        self.alive = False

    async def is_alive(self) -> bool:
        return self.alive

    async def close_all_sessions(self) -> None:
        self.sessions_closed = True


@pytest.fixture(autouse=True)
def _reset_instances() -> None:
    _FakeSandbox.instances = []


def _factory(config: SandboxConfig) -> Any:
    return _FakeSandbox(config)


@pytest.mark.asyncio
async def test_acquire_reuses_one_sandbox_across_turns() -> None:
    warm = WarmSandbox(idle_timeout_seconds=None)
    config = SandboxConfig(backend="bwrap")

    first = await warm.acquire("/repo", config, _factory)
    warm.release()
    second = await warm.acquire("/repo", config, _factory)
    warm.release()

    assert first is second
    assert len(_FakeSandbox.instances) == 1
    assert not first.stopped  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_acquire_replaces_sandbox_when_workspace_or_settings_change() -> None:
    warm = WarmSandbox(idle_timeout_seconds=None)
    first = await warm.acquire("/repo", SandboxConfig(backend="bwrap"), _factory)
    warm.release()

    moved = await warm.acquire("/other", SandboxConfig(backend="bwrap"), _factory)
    warm.release()
    networked = await warm.acquire(
        "/other", SandboxConfig(backend="bwrap", network_enabled=True), _factory
    )
    warm.release()

    assert first.stopped and first.sessions_closed  # type: ignore[attr-defined]
    assert moved is not first and moved.stopped  # type: ignore[attr-defined]
    assert networked.started_with == "/other"  # type: ignore[attr-defined]
    assert len(_FakeSandbox.instances) == 3


@pytest.mark.asyncio
async def test_acquire_replaces_a_dead_sandbox() -> None:
    warm = WarmSandbox(idle_timeout_seconds=None)
    config = SandboxConfig(backend="bwrap")
    first = await warm.acquire("/repo", config, _factory)
    warm.release()
    first.alive = False  # type: ignore[attr-defined]

    second = await warm.acquire("/repo", config, _factory)

    assert second is not first
    assert len(_FakeSandbox.instances) == 2


@pytest.mark.asyncio
async def test_idle_timer_stops_sandbox_only_after_release() -> None:
    warm = WarmSandbox(idle_timeout_seconds=0.05)
    sandbox = await warm.acquire("/repo", SandboxConfig(backend="bwrap"), _factory)

    await asyncio.sleep(0.1)
    assert not sandbox.stopped, "a turn in flight must keep its sandbox"  # type: ignore[attr-defined]

    warm.release()
    await asyncio.sleep(0.15)
    assert sandbox.stopped  # type: ignore[attr-defined]
    assert warm.sandbox is None


@pytest.mark.asyncio
async def test_new_turn_cancels_the_idle_timer() -> None:
    warm = WarmSandbox(idle_timeout_seconds=0.1)
    config = SandboxConfig(backend="bwrap")
    sandbox = await warm.acquire("/repo", config, _factory)
    warm.release()

    await asyncio.sleep(0.05)
    again = await warm.acquire("/repo", config, _factory)
    await asyncio.sleep(0.15)

    assert again is sandbox
    assert not sandbox.stopped  # type: ignore[attr-defined]
    warm.release()
    await warm.close()


@pytest.mark.asyncio
async def test_failed_start_leaves_no_sandbox() -> None:
    class _Broken(_FakeSandbox):
        async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
            raise RuntimeError("no image")

    warm = WarmSandbox(idle_timeout_seconds=None)
    with pytest.raises(RuntimeError, match="no image"):
        await warm.acquire("/repo", SandboxConfig(), _Broken)
    assert warm.sandbox is None
    assert not warm.in_use


@pytest.mark.asyncio
async def test_pool_closes_other_workspaces_but_keeps_busy_and_matching_ones() -> None:
    pool = WarmSandboxPool(idle_timeout_seconds=None)
    config = SandboxConfig(backend="bwrap")
    old = await pool.lease("a").acquire("/old", config, _factory)
    pool.lease("a").release()
    busy = await pool.lease("b").acquire("/old", config, _factory)
    same = await pool.lease("c").acquire("/new", config, _factory)
    pool.lease("c").release()

    await pool.close_other_workspaces("/new")

    assert old.stopped  # type: ignore[attr-defined]
    assert not busy.stopped  # type: ignore[attr-defined]
    assert not same.stopped  # type: ignore[attr-defined]
    assert set(pool.running()) == {"b", "c"}

    await pool.close_all()
    assert busy.stopped and same.stopped  # type: ignore[attr-defined]
    assert pool.running() == {}


@pytest.mark.asyncio
async def test_run_agent_task_borrows_warm_sandbox_without_stopping_it(tmp_path: Path) -> None:
    cfg = ForgeConfig()
    cfg.context.enabled = False
    cfg.sandbox.backend = "bwrap"
    warm = WarmSandbox(idle_timeout_seconds=None)
    llm = MagicMock()
    llm.close = AsyncMock()
    llm.capabilities = MagicMock(return_value=MagicMock(vision=True))
    seen: list[Any] = []
    prompts: list[str] = []

    async def _loop(run: AgentRun, _llm: Any, _tools: Any, sandbox: Any, **_kw: Any) -> AgentRun:
        seen.append(sandbox)
        prompts.append(run.config.system_prompt or "")
        run.state = RunState.COMPLETED
        return run

    for task in ("start the server", "is it still up?"):
        await run_agent_task(
            task,
            str(tmp_path),
            cfg,
            AgentConfig(model="m"),
            "gemini",
            "key",
            discover_extensions=False,
            tools_factory=ToolRegistry,
            sandbox_factory=_factory,
            provider_factory=lambda *_a, **_k: llm,
            react_loop_fn=_loop,
            warm_sandbox=warm,
        )

    assert len(_FakeSandbox.instances) == 1
    assert seen[0] is seen[1]
    assert not seen[0].stopped
    assert not warm.in_use, "each turn releases the sandbox when it ends"
    assert seen[0].config.session_max_duration_seconds >= 3600
    assert "stays up between turns" in prompts[0]
    await warm.close()
    assert seen[0].stopped


@pytest.mark.asyncio
async def test_run_agent_task_without_warm_sandbox_stops_its_own(tmp_path: Path) -> None:
    cfg = ForgeConfig()
    cfg.context.enabled = False
    llm = MagicMock()
    llm.close = AsyncMock()
    prompts: list[str] = []

    async def _loop(run: AgentRun, _llm: Any, _tools: Any, _sandbox: Any, **_kw: Any) -> AgentRun:
        prompts.append(run.config.system_prompt or "")
        return run

    await run_agent_task(
        "one-shot",
        str(tmp_path),
        cfg,
        AgentConfig(model="m"),
        "gemini",
        "key",
        discover_extensions=False,
        tools_factory=ToolRegistry,
        sandbox_factory=_factory,
        provider_factory=lambda *_a, **_k: llm,
        react_loop_fn=_loop,
    )

    assert _FakeSandbox.instances[0].stopped
    assert "stays up between turns" not in prompts[0]


@pytest.mark.asyncio
async def test_acp_server_stops_private_pool_but_not_a_shared_one() -> None:
    from agent_forge.acp.server import ACPServer

    config = SandboxConfig(backend="bwrap")
    private = ACPServer(config=ForgeConfig())
    own = await private.sandbox_pool.lease("s1").acquire("/repo", config, _factory)
    private.sandbox_pool.lease("s1").release()
    await private._shutdown_sessions()
    assert own.stopped  # type: ignore[attr-defined]

    shared_pool = WarmSandboxPool(idle_timeout_seconds=None)
    connected = ACPServer(config=ForgeConfig())
    connected.share_sandbox_pool(shared_pool)
    kept = await connected.sandbox_pool.lease("s2").acquire("/repo", config, _factory)
    connected.sandbox_pool.lease("s2").release()
    await connected._shutdown_sessions()
    assert not kept.stopped, "a browser reload must not kill the session's servers"  # type: ignore[attr-defined]
    await shared_pool.close_all()


def test_bridge_shutdown_stops_warm_sandboxes(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from agent_forge.acp.server import ACPServer
    from agent_forge.acp.ws_transport import create_acp_ws_app

    app = create_acp_ws_app(
        workspace_root=tmp_path,
        server_factory=lambda: ACPServer(config=ForgeConfig()),
        bearer_token="t" * 32,
        sandbox_idle_timeout_seconds=None,
    )
    pool: WarmSandboxPool = app.state.sandbox_pool
    with TestClient(app) as client:
        sandbox = client.portal.call(  # type: ignore[union-attr]
            pool.lease("s").acquire, str(tmp_path), SandboxConfig(backend="bwrap"), _factory
        )
        pool.lease("s").release()
        assert not sandbox.stopped  # type: ignore[attr-defined]
    assert sandbox.stopped  # type: ignore[attr-defined]


class _CapSandbox:
    def __init__(self, timeout_cap: int, session_cap: int) -> None:
        self.timeout_cap_seconds = timeout_cap
        self.session_duration_cap_seconds = session_cap
        self.requested: int | None = None

    async def start_session(self, command: str, **kwargs: Any) -> Any:
        self.requested = kwargs["max_duration_seconds"]
        raise RuntimeError("stop here")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("timeout_cap", "session_cap", "expected"),
    [
        (300, 300, 300),  # unattended run: sessions end with the command timeout
        (900, 900, 900),  # a longer limit the user or a thread set applies
        (300, 86_400, 86_400),  # warm sandbox: the dev server lives with the sandbox
    ],
)
async def test_shell_start_duration_follows_session_cap(
    timeout_cap: int, session_cap: int, expected: int
) -> None:
    from agent_forge.tools.terminal import ShellStartTool

    sandbox = _CapSandbox(timeout_cap, session_cap)
    await ShellStartTool().execute({"command": "npm run dev"}, sandbox)  # type: ignore[arg-type]
    assert sandbox.requested == expected


def test_session_duration_cap_defaults_to_command_timeout() -> None:
    assert SandboxConfig(timeout_seconds=120).session_duration_cap_seconds == 120
    assert (
        SandboxConfig(
            timeout_seconds=120, session_max_duration_seconds=900
        ).session_duration_cap_seconds
        == 900
    )
