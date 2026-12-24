"""Tests for telling a slow command from a stuck one, and for keeping what it printed."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from waiting import polling

from agent_forge.agent import tool_execution as core
from agent_forge.agent import tool_progress
from agent_forge.agent.tool_progress import ToolProgress, describe_progress, format_duration
from agent_forge.orchestration.events import Event, EventBus, EventType
from agent_forge.sandbox import egress_proxy
from agent_forge.sandbox.base import ExecResult
from agent_forge.sandbox.egress_proxy import EgressProxyServer
from agent_forge.sandbox.output_stream import current_sink, streaming
from agent_forge.super_agent.super_thread_state import _ThreadRuntime
from agent_forge.tools.run_shell import RunShellTool

if TYPE_CHECKING:
    from collections.abc import Callable


class _Sandbox:
    """A sandbox that prints, then finishes or is stopped at its time limit."""

    timeout_cap_seconds = 300

    def __init__(self, printed: str = "", *, stopped: bool = False) -> None:
        self.printed = printed
        self.stopped = stopped
        self.network: dict[str, float] = {"received_bytes": 5_000_000, "open_connections": 0}

    def network_activity(self) -> dict[str, float]:
        return dict(self.network)

    def secret_values(self) -> tuple[str, ...]:
        return ("proxy-password",)

    async def exec(self, command: str, *, timeout_seconds: int = 30) -> ExecResult:
        sink = current_sink()
        if sink is not None and self.printed:
            sink(self.printed)
        if self.stopped:
            return ExecResult(124, "", f"Command timed out after {timeout_seconds}s")
        return ExecResult(0, self.printed, "")


def test_durations_read_as_words() -> None:
    assert [format_duration(s) for s in (45, 120, 130, 3900)] == ["45s", "2m", "2m 10s", "1h 5m"]


def test_a_moving_download_reads_as_working_and_silence_as_maybe_stuck() -> None:
    moving = {
        "elapsed_seconds": 130,
        "limit_seconds": 300.0,
        "received_bytes": 34_100_000,
        "open_connections": 1,
        "network_idle_seconds": 1.0,
        "output_idle_seconds": 129.0,
    }
    text = describe_progress(moving)
    assert text == (
        "Running for 2m 10s, stops by itself at 5m. 34.1 MB downloaded, still arriving."
    )
    silent = describe_progress({**moving, "network_idle_seconds": 80.0})
    assert "still arriving" not in silent
    assert "No output or network data for 1m 20s: it may be stuck" in silent
    # The sentence stays right when the snapshot is old.
    assert "Running for 2m 30s" in describe_progress(moving, age_seconds=20)


def test_progress_counts_only_this_call_and_masks_secrets() -> None:
    sandbox: Any = _Sandbox()
    sandbox.network["idle_seconds"] = 50.0
    progress = ToolProgress(sandbox, 60)
    before = progress.snapshot()
    assert before["received_bytes"] == 0
    assert before["network_idle_seconds"] is None
    sandbox.network.update(received_bytes=7_000_000, idle_seconds=0.0)
    progress.add_output("\x1b[32mstart\x1b[0m\n10%\r50%\r90%\nhttp://af:proxy-password@x\n")
    after = progress.snapshot()
    assert after["received_bytes"] == 2_000_000
    assert after["output_tail"].splitlines()[:2] == ["start", "90%"]
    assert "proxy-password" not in after["output_tail"]


@pytest.mark.asyncio
async def test_a_running_call_reports_progress_with_its_time_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tool_progress, "PROGRESS_INTERVAL_S", 0.01)
    seen: list[dict[str, Any]] = []
    bus = EventBus()

    async def _on(event: Event) -> None:
        seen.append(event.data)

    await bus.subscribe(EventType.TOOL_PROGRESS, _on)
    sandbox: Any = _Sandbox()
    limit = core._time_limit(RunShellTool(), {"command": "x", "timeout_seconds": 900}, sandbox)
    assert limit == 300
    call = SimpleNamespace(name="run_shell", id="c1")
    async with core._live_tool_output(bus, "r", call, sandbox, limit_seconds=limit):
        await asyncio.sleep(0.05)
    count = len(seen)
    assert count >= 2
    assert seen[-1]["limit_seconds"] == 300
    assert seen[-1]["tool_call_id"] == "c1"
    await asyncio.sleep(0.03)
    assert len(seen) == count, "reports stop with the call"


@pytest.mark.asyncio
async def test_a_command_stopped_at_its_limit_keeps_what_it_printed() -> None:
    seen: list[str] = []
    sandbox: Any = _Sandbox("downloading toolchain\n", stopped=True)
    with streaming(seen.append):
        result = await RunShellTool().execute({"command": "make", "timeout_seconds": 5}, sandbox)
    assert result.exit_code == 124
    assert result.output == "downloading toolchain\n"
    assert result.error == "Command timed out after 5s"
    assert seen == ["downloading toolchain\n"], "the live view still gets it"


def test_a_threads_step_says_how_long_it_runs_and_forgets_finished_commands() -> None:
    rt = _ThreadRuntime()
    rt.begin_step("run_shell make")
    assert rt.step_progress() == ""
    assert rt.note_progress(
        "tool.progress", {"elapsed_seconds": 40, "limit_seconds": 300, "output_tail": "ok"}
    )
    assert rt.step_progress().startswith("Running for 40s, stops by itself at 5m.")
    assert rt.step_output == "ok"
    assert not rt.note_progress("tool.completed", {})
    assert rt.step_output == ""
    rt.step_since = time.time() - 75
    assert rt.step_progress() == "Running for 1m 15s."


async def _connect(proxy: EgressProxyServer) -> tuple[bytes, Any, Any]:
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.bound_port)
    writer.write(b"CONNECT files.example.com:443 HTTP/1.1\r\nHost: files.example.com\r\n\r\n")
    await writer.drain()
    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5)
    return head, reader, writer


@pytest.mark.asyncio
async def test_a_host_that_never_answers_fails_instead_of_hanging(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(egress_proxy, "_DIAL_TIMEOUT_S", 0.05)

    async def _never(_host: str, _port: int) -> Any:
        await asyncio.sleep(60)

    proxy = EgressProxyServer(["files.example.com"], connector=_never)
    await proxy.start()
    try:
        head, _reader, writer = await _connect(proxy)
        assert head.startswith(b"HTTP/1.1 504 ")
        writer.close()
    finally:
        await proxy.stop()


@pytest.mark.asyncio
async def test_the_proxy_reports_whether_data_still_arrives() -> None:
    async def _serve(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"x" * 1000)
        await writer.drain()

    upstream = await asyncio.start_server(_serve, "127.0.0.1", 0)
    port = upstream.sockets[0].getsockname()[1]

    async def _dial(_host: str, _port: int) -> Any:
        return await asyncio.open_connection("127.0.0.1", port)

    proxy = EgressProxyServer(["files.example.com"], connector=_dial)
    await proxy.start()
    try:
        assert "idle_seconds" not in proxy.activity()
        _head, reader, writer = await _connect(proxy)
        await reader.readexactly(1000)
        activity = proxy.activity()
        assert activity["received_bytes"] == 1000
        assert activity["open_connections"] == 1
        assert activity["idle_seconds"] < 5
        writer.close()
        for _ in polling():
            if proxy.activity()["open_connections"] == 0:
                break
            await asyncio.sleep(0.01)
    finally:
        await proxy.stop()
        upstream.close()
    assert proxy.activity()["open_connections"] == 0


@pytest.mark.asyncio
async def test_the_next_address_is_tried_when_the_first_is_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tried: list[str] = []
    monkeypatch.setattr(egress_proxy, "_ADDRESS_TIMEOUT_S", 0.05)

    async def _addresses(*_args: Any, **_kwargs: Any) -> list[Any]:
        rows = ("2606:4700::1111", "1.1.1.1", "1.1.1.1")
        return [(0, 0, 0, "", (ip, 443)) for ip in rows]

    async def _open(ip: str, _port: int) -> Any:
        tried.append(ip)
        if ":" in ip:
            await asyncio.sleep(60)
        return ("reader", "writer")

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", _addresses)
    opener: Callable[..., Any] = _open
    monkeypatch.setattr(egress_proxy.asyncio, "open_connection", opener)
    assert await egress_proxy._safe_open_connection("example.com", 443) == ("reader", "writer")
    assert tried == ["2606:4700::1111", "1.1.1.1"]
