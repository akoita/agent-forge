"""ForgeSandbox: the bwrap sandbox's decisions with the Rust launcher (RFC-016)."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

import pytest

from agent_forge.llm.errors import SandboxStartupError
from agent_forge.sandbox import forge
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.bwrap import Launch
from agent_forge.sandbox.launch_spec import LaunchSpec, Mount

if TYPE_CHECKING:
    from pathlib import Path


def _binary(tmp_path: Path) -> str:
    path = tmp_path / "forge-sandbox"
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def test_binary_from_the_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    binary = _binary(tmp_path)
    monkeypatch.setenv(forge.BINARY_ENV, binary)
    assert forge.forge_sandbox_path() == binary
    monkeypatch.setenv(forge.BINARY_ENV, str(tmp_path / "missing"))
    assert forge.forge_sandbox_path() is None


def test_binary_from_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _binary(tmp_path)
    monkeypatch.delenv(forge.BINARY_ENV, raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert forge.forge_sandbox_path() == str(tmp_path / "forge-sandbox")


@pytest.mark.asyncio
async def test_start_refuses_without_the_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(forge.BINARY_ENV, str(tmp_path / "missing"))
    monkeypatch.setattr("platform.system", lambda: "Linux")
    with pytest.raises(SandboxStartupError, match="forge-sandbox launcher is not installed"):
        await forge.ForgeSandbox().start(str(tmp_path), SandboxConfig(backend="bwrap"))


def test_holder_runs_the_binary() -> None:
    holder = forge.ForgeNamespaceHolder("/opt/forge-sandbox")
    assert holder._argv(7) == ["/opt/forge-sandbox", "holder", "--control-fd", "7"]


def test_launch_passes_spec_and_seccomp_on_descriptors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = _binary(tmp_path)
    monkeypatch.setenv(forge.BINARY_ENV, binary)
    sandbox = forge.ForgeSandbox()
    sandbox._seccomp = b"\x06\x00\x00\x00\x00\x00\xff\x7f"
    sandbox._limit_prefix = ["prlimit", "--nproc=256"]
    spec = LaunchSpec(
        argv=("/bin/sh",), chdir="/workspace", env={}, mounts=(Mount("tmpfs", "/tmp"),)
    )

    def _spec(_command: str, *, setup: bool = False) -> LaunchSpec:
        assert not setup
        return spec

    monkeypatch.setattr(sandbox, "_launch_spec", _spec)

    launch = sandbox._prepare_launch("true")
    argv, fds = launch.argv, launch.fds
    try:
        assert launch.gate is None
        assert launch.pass_fds == fds
        assert argv == [
            "prlimit", "--nproc=256", binary, "exec",
            "--spec-fd", str(fds[0]), "--seccomp-fd", str(fds[1]),
        ]  # fmt: skip
        assert json.loads(os.read(fds[0], 65536))["mounts"] == [{"kind": "tmpfs", "dest": "/tmp"}]
        assert os.read(fds[1], 64) == sandbox._seccomp
        assert all(os.get_inheritable(fd) for fd in fds)
    finally:
        for fd in fds:
            os.close(fd)


def test_describe_names_the_launcher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(forge.BINARY_ENV, _binary(tmp_path))
    info = forge.ForgeSandbox().describe()
    assert info["label"] == "OS sandbox (forge-sandbox)"
    assert info["launcher"].endswith("forge-sandbox")


@pytest.mark.asyncio
async def test_a_launch_without_a_gate_is_admitted_at_once() -> None:
    launch = Launch(["true"], ())
    launch.close_child_ends()
    assert await launch.admission() is None
    launch.abandon()


@pytest.mark.asyncio
async def test_start_refuses_a_disk_that_ignores_case_before_anything_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Rust path has the default sandbox's disk check, ahead of its own tools."""
    monkeypatch.setenv(forge.BINARY_ENV, _binary(tmp_path))
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("agent_forge.host_git.disk_ignores_case", lambda _root: True)
    sandbox = forge.ForgeSandbox()
    started: list[str] = []
    monkeypatch.setattr(sandbox, "_check_launcher_tools", lambda: started.append("tools"))
    monkeypatch.setattr(sandbox, "_new_holder", lambda: started.append("holder"))
    config = SandboxConfig(backend="bwrap", setup_command="touch setup-ran")
    with pytest.raises(SandboxStartupError, match="Move the project"):
        await sandbox.start(str(tmp_path), config)
    assert started == []
    assert not (tmp_path / "setup-ran").exists()
