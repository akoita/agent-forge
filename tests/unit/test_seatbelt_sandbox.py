"""Seatbelt backend wiring (#480). Containment runs on macOS CI."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from agent_forge.sandbox import factory, preflight
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.preflight import PreflightResult
from agent_forge.sandbox.seatbelt import SeatbeltSandbox

if TYPE_CHECKING:
    from pathlib import Path


def test_native_resolves_to_seatbelt_on_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(factory.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(factory, "check_native", lambda: PreflightResult(True, "ok"))
    assert factory.resolve_backend("native") == "seatbelt"
    assert factory.resolve_backend("auto") == "seatbelt"
    assert isinstance(factory.create_sandbox(SandboxConfig(backend="native")), SeatbeltSandbox)


def test_native_stays_bwrap_on_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(factory.platform, "system", lambda: "Linux")
    monkeypatch.setattr(factory, "check_native", lambda: PreflightResult(True, "ok"))
    assert factory.resolve_backend("native") == "bwrap"
    assert factory.workspace_dir_for("auto", "/repo") is None


def test_workspace_dir_is_the_real_path_only_for_seatbelt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(factory.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(factory, "check_native", lambda: PreflightResult(True, "ok"))
    assert factory.workspace_dir_for("auto", str(tmp_path)) == str(tmp_path.resolve())
    assert factory.workspace_dir_for("docker", str(tmp_path)) is None
    assert factory.workspace_dir_for("auto", None) is None


def test_failed_seatbelt_check_falls_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(factory.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(factory, "check_native", lambda: PreflightResult(False, "nested", "x"))
    monkeypatch.setattr(factory, "_docker_available", lambda: False)
    with pytest.raises(factory.SandboxStartupError, match="No sandbox can run"):
        factory.resolve_backend("auto")


def test_check_native_uses_seatbelt_on_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preflight.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(preflight, "check_seatbelt", lambda: PreflightResult(True, "works"))
    assert preflight.check_native().ok


async def test_start_refuses_off_macos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("agent_forge.sandbox.seatbelt.platform.system", lambda: "Linux")
    with pytest.raises(factory.SandboxStartupError, match="macOS"):
        await SeatbeltSandbox().start(str(tmp_path))


def test_policy_protects_hooks_before_they_exist(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    sandbox = SeatbeltSandbox()
    sandbox._repo_path = str(repo)
    sandbox._temp_dir = str(tmp_path / "t")
    policy = sandbox._policy()
    assert str(repo / ".git" / "hooks") in policy.protected
    assert str(repo / ".git" / "config") in policy.protected
    assert policy.proxy_port is None


def test_policy_keeps_the_folders_of_protected_paths_in_place(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    for name in (".git", ".agents/plugins", ".agent-forge"):
        (repo / name).mkdir(parents=True)
    sandbox = SeatbeltSandbox()
    sandbox._repo_path = str(repo)
    sandbox._temp_dir = str(tmp_path / "t")
    policy = sandbox._policy()
    assert policy.pinned == (str(repo / ".git"), str(repo / ".agents"))
    assert str(repo / ".agents" / "plugins") in policy.protected
    assert str(repo / ".agents") not in policy.protected


def test_commands_get_a_process_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("agent_forge.sandbox.seatbelt._user_process_count", lambda: 100)
    sandbox = SeatbeltSandbox()
    sandbox._repo_path = str(tmp_path)
    sandbox._temp_dir = str(tmp_path)
    argv = sandbox._argv("echo hi")
    assert argv[0] == "/usr/bin/sandbox-exec"
    assert argv[-1].startswith("ulimit -u 356 || exit 125\nulimit -c 0\n")
    assert argv[-1].endswith("echo hi")


def test_workspace_root_is_the_project_path(tmp_path: Path) -> None:
    sandbox = SeatbeltSandbox()
    sandbox._config = SandboxConfig(backend="seatbelt", workspace_path=str(tmp_path))
    assert sandbox.workspace_root == str(tmp_path)


def _subagent_prompt(backend: str, repo: Path, mode: str) -> str:
    from agent_forge.agent.models import AgentConfig
    from agent_forge.agent.subagent import SubagentRunner
    from agent_forge.tools.base import ToolRegistry

    runner = SubagentRunner(
        repo,
        AgentConfig(context_enabled=False),
        SandboxConfig(backend=backend),
        lambda: None,  # type: ignore[arg-type,return-value]
        lambda _cfg: None,  # type: ignore[arg-type,return-value]
        ToolRegistry(),
    )
    config = runner._build_child_config(
        mode=mode,  # type: ignore[arg-type]
        child_tools=ToolRegistry(),
        task="Read the README",
        max_iterations=None,
        work_repo=str(repo),
    )
    return config.system_prompt


@pytest.mark.parametrize("mode", ["research", "worker"])
def test_subagent_prompt_names_the_real_path_on_seatbelt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: str
) -> None:
    """#501: a subagent on macOS is told the project's real path, not /workspace."""
    monkeypatch.setattr(factory.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(factory, "check_native", lambda: PreflightResult(True, "ok"))
    prompt = _subagent_prompt("seatbelt", tmp_path, mode)
    assert str(tmp_path.resolve()) in prompt
    assert "/workspace" not in prompt


def test_subagent_prompt_keeps_workspace_on_docker(tmp_path: Path) -> None:
    prompt = _subagent_prompt("docker", tmp_path, "research")
    assert "/workspace" in prompt
    assert str(tmp_path) not in prompt


@pytest.mark.parametrize(
    ("spec", "network", "error"),
    [
        ("0.0.0.0:8080:3000", True, "loopback only"),
        ("192.168.1.5:8080:3000", True, "loopback only"),
        ("8080:3000/udp", True, "TCP ports only"),
        ("8080:3000", False, "network_enabled"),
        ("not-a-port", True, "port"),
    ],
)
def test_published_ports_stay_on_loopback_tcp(spec: str, network: bool, error: str) -> None:
    """#500: only loopback TCP ports the user asked for, never every interface."""
    cfg = SandboxConfig(backend="seatbelt", published_ports=[spec], network_enabled=network)
    with pytest.raises(factory.SandboxStartupError, match=error):
        SeatbeltSandbox._validate(cfg)


def test_loopback_published_ports_are_accepted() -> None:
    cfg = SandboxConfig(
        backend="seatbelt",
        published_ports=["3000", "8080:3000", "127.0.0.1:8081:3001/tcp", "[::1]:8082:3002"],
        network_enabled=True,
    )
    SeatbeltSandbox._validate(cfg)


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def test_published_port_relays_host_port_to_the_server(tmp_path: Path) -> None:
    import asyncio

    async def _echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"pong:" + await reader.read(100))
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(_echo, "127.0.0.1", 0)
    target = server.sockets[0].getsockname()[1]
    host_port = _free_port()
    sb = SeatbeltSandbox()
    sb._repo_path = str(tmp_path)
    cfg = SandboxConfig(
        backend="seatbelt", published_ports=[f"{host_port}:{target}", "3999"], network_enabled=True
    )
    await sb._start_port_relays(cfg)
    try:
        assert len(sb._port_servers) == 1  # the same-port mapping needs no relay
        reader, writer = await asyncio.open_connection("127.0.0.1", host_port)
        writer.write(b"ping")
        writer.write_eof()
        assert await reader.read() == b"pong:ping"
        writer.close()
    finally:
        await sb._stop_port_relays()
        server.close()
    assert sb._port_servers == []


def test_servers_listen_only_on_published_ports_until_allowed(tmp_path: Path) -> None:
    """#500: listening is off by default; the user's grant opens every port."""
    sandbox = SeatbeltSandbox()
    sandbox._repo_path = str(tmp_path)
    sandbox._temp_dir = str(tmp_path / "t")
    sandbox._config = SandboxConfig(
        backend="seatbelt", published_ports=["8080:3000", "5173"], network_enabled=True
    )
    policy = sandbox._policy()
    assert policy.listen_ports == (3000, 5173)
    assert not policy.allow_loopback_listen
    assert not sandbox.local_servers_allowed

    sandbox.allow_local_servers()
    assert sandbox.local_servers_allowed
    assert sandbox._policy().allow_loopback_listen
