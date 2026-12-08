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
