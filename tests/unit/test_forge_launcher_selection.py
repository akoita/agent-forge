"""Choosing the Rust launcher for the Linux OS sandbox, and falling back (#882)."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
from typing import TYPE_CHECKING

import pytest

from agent_forge import doctor
from agent_forge.agent.runner import build_sandbox_config
from agent_forge.config import PROJECT_HOST_KEYS, ForgeConfig, SandboxSettings
from agent_forge.host_programs import writable_folders
from agent_forge.sandbox import factory, forge, preflight
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.bwrap import BwrapSandbox
from agent_forge.sandbox.preflight import PreflightResult

if TYPE_CHECKING:
    from pathlib import Path


def _binary(folder: Path, report: dict[str, object], *, exit_code: int = 0) -> str:
    """A stand-in launcher whose ``check`` prints *report*."""
    path = folder / "forge-sandbox"
    path.write_text(f"#!/bin/sh\necho '{json.dumps(report)}'\nexit {exit_code}\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def test_the_default_launcher_is_bubblewrap() -> None:
    assert SandboxSettings().launcher == "bwrap"
    assert SandboxConfig().launcher == "bwrap"
    assert type(factory.create_sandbox(SandboxConfig(backend="bwrap"))) is BwrapSandbox


def test_an_unknown_launcher_is_refused() -> None:
    with pytest.raises(ValueError, match="launcher"):
        SandboxSettings(launcher="other")  # type: ignore[arg-type]


def test_forge_is_used_when_its_check_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(factory, "check_forge", lambda: PreflightResult(True, "works"))
    sandbox = factory.create_sandbox(SandboxConfig(backend="bwrap", launcher="forge"))
    assert type(sandbox) is forge.ForgeSandbox


def test_forge_falls_back_to_bubblewrap_with_the_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        factory, "check_forge", lambda: PreflightResult(False, "forge-sandbox is not installed")
    )
    warned: list[dict[str, object]] = []
    monkeypatch.setattr(factory.logger, "warning", lambda _event, **fields: warned.append(fields))
    sandbox = factory.create_sandbox(SandboxConfig(backend="bwrap", launcher="forge"))
    assert type(sandbox) is forge.BubblewrapFallback
    assert isinstance(sandbox, BwrapSandbox)
    assert not isinstance(sandbox, forge.ForgeSandbox)
    assert warned == [
        {"wanted": "forge", "used": "bwrap", "reason": "forge-sandbox is not installed."}
    ]
    info = sandbox.describe()
    assert info["label"] == "OS sandbox (bubblewrap; forge-sandbox not used)"
    assert info["launcher"] == "bwrap"
    assert info["launcher_fallback"] == "forge-sandbox is not installed."


def test_a_launch_that_forge_refuses_is_not_tried_with_bubblewrap() -> None:
    """The launcher belongs to the sandbox's class: nothing swaps it after creation."""
    assert forge.ForgeSandbox._prepare_launch is not BwrapSandbox._prepare_launch
    assert forge.BubblewrapFallback._prepare_launch is BwrapSandbox._prepare_launch


def test_the_launcher_does_not_change_other_backends(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(factory, "check_forge", lambda: PreflightResult(True, "works"))
    sandbox = factory.create_sandbox(SandboxConfig(backend="seatbelt", launcher="forge"))
    assert type(sandbox).__name__ == "SeatbeltSandbox"


def test_the_installed_copy_is_used_without_the_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(forge.BINARY_ENV, raising=False)
    monkeypatch.setattr(forge, "BUNDLED_BINARY", tmp_path / "forge-sandbox")
    assert forge.forge_sandbox_path() is None
    _binary(tmp_path, {})
    assert forge.forge_sandbox_path() == str(tmp_path / "forge-sandbox")


def test_a_project_file_cannot_choose_the_launcher() -> None:
    assert "launcher" in PROJECT_HOST_KEYS["sandbox"]


class TestCheckForge:
    @pytest.fixture(autouse=True)
    def _linux(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("platform.system", lambda: "Linux")
        monkeypatch.setattr("agent_forge.sandbox.seccomp.native_arch", lambda: "x86_64")

    def test_passes_when_the_binary_reports_ok(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        binary = _binary(tmp_path, {"ok": True, "spec_version": 2})
        monkeypatch.setenv(forge.BINARY_ENV, binary)
        assert preflight.check_forge() == PreflightResult(True, f"forge-sandbox works ({binary})")

    def test_a_binary_for_another_launch_spec_fails(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(forge.BINARY_ENV, _binary(tmp_path, {"ok": True, "spec_version": 1}))
        result = preflight.check_forge()
        assert not result.ok
        assert "reads launch spec 1" in result.detail

    def test_missing_binary(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(forge.BINARY_ENV, str(tmp_path / "missing"))
        assert preflight.check_forge().detail == "forge-sandbox is not installed"

    def test_a_failed_check_gives_the_binarys_reason(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        report = {"ok": False, "user_namespaces_error": "Permission denied", "other_error": None}
        monkeypatch.setenv(forge.BINARY_ENV, _binary(tmp_path, report, exit_code=1))
        monkeypatch.setattr(preflight, "_apparmor_blocks_userns", lambda: True)
        result = preflight.check_forge()
        assert not result.ok
        assert result.detail.endswith("cannot create a sandbox: Permission denied")
        assert "AppArmor" in result.hint

    def test_a_check_that_hangs_fails(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(forge.BINARY_ENV, _binary(tmp_path, {}))

        def _hang(*_args: object, **_kwargs: object) -> None:
            raise subprocess.TimeoutExpired("forge-sandbox", 10)

        monkeypatch.setattr(subprocess, "run", _hang)
        assert "could not start" in preflight.check_forge().detail

    def test_other_systems_fail(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("platform.system", lambda: "Darwin")
        assert not preflight.check_forge().ok


class TestDoctor:
    @pytest.fixture(autouse=True)
    def _linux_with_bwrap(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(doctor.sys, "platform", "linux")
        monkeypatch.setattr(doctor, "check_bwrap", lambda: PreflightResult(True, "bwrap works"))

    def _cfg(self, launcher: str) -> ForgeConfig:
        return ForgeConfig(sandbox=SandboxSettings(backend="bwrap", launcher=launcher))  # type: ignore[arg-type]

    def test_says_when_forge_launches(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(doctor, "check_forge", lambda: PreflightResult(True, "works"))
        check = doctor._check_sandbox(self._cfg("forge"))
        assert (check.status, check.detail) == ("ok", "bwrap works, launched by forge-sandbox")

    def test_says_why_forge_is_not_used(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            doctor,
            "check_forge",
            lambda: PreflightResult(False, "forge-sandbox is not installed", "a hint"),
        )
        check = doctor._check_sandbox(self._cfg("forge"))
        assert check.status == "ok"
        assert check.detail == (
            "bwrap works; sandbox.launcher = 'forge' is not used: forge-sandbox is not installed"
        )
        assert check.hint == "a hint"

    def test_the_default_launcher_is_not_mentioned(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(doctor, "check_forge", lambda: pytest.fail("not asked for"))
        assert doctor._check_sandbox(self._cfg("bwrap")).detail == "bwrap works"


def test_doctor_says_when_the_launcher_setting_has_no_effect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(doctor.sys, "platform", "linux")
    monkeypatch.setattr(doctor, "check_seatbelt", lambda: PreflightResult(True, "seatbelt works"))
    monkeypatch.setattr(doctor, "check_forge", lambda: pytest.fail("not asked for"))
    cfg = ForgeConfig(sandbox=SandboxSettings(backend="seatbelt", launcher="forge"))
    assert doctor._check_sandbox(cfg).detail == (
        "seatbelt works; sandbox.launcher = 'forge' has no effect on this sandbox"
    )


def test_the_check_never_runs_a_launcher_from_the_current_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A caller of ``create_sandbox`` that opened no project still works in one."""
    (tmp_path / ".git").mkdir()
    ran = tmp_path / "ran"
    binary = tmp_path / "forge-sandbox"
    binary.write_text(f"#!/bin/sh\ntouch '{ran}'\n", encoding="utf-8")
    binary.chmod(0o755)
    monkeypatch.setenv(forge.BINARY_ENV, str(binary))
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.chdir(tmp_path)

    sandbox = factory.create_sandbox(SandboxConfig(backend="bwrap", launcher="forge"))

    assert type(sandbox) is forge.BubblewrapFallback
    assert "only inside the project" in sandbox.describe()["launcher_fallback"]
    assert not ran.exists()


def test_the_project_is_on_record_once_its_sandbox_settings_are_built(tmp_path: Path) -> None:
    build_sandbox_config(ForgeConfig(), repo_path=str(tmp_path))
    assert str(tmp_path.resolve()) in writable_folders()


@pytest.mark.parametrize("backend", ["bwrap", "auto"])
def test_the_project_is_on_record_before_the_factory_checks_anything(
    backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bool] = []

    def _check(*_args: object, **_kwargs: object) -> PreflightResult:
        seen.append(str(tmp_path.resolve()) in writable_folders())
        return PreflightResult(True, "works")

    monkeypatch.setattr(factory, "check_native", _check)
    monkeypatch.setattr(factory, "check_forge", _check)

    factory.create_sandbox(
        SandboxConfig(backend=backend, launcher="forge"), repo_path=str(tmp_path)
    )

    assert seen
    assert all(seen)


def test_programs_inside_the_passed_project_are_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real files, and a caller that works from another folder."""
    project = tmp_path / "project"
    elsewhere = tmp_path / "elsewhere"
    project.mkdir()
    elsewhere.mkdir()
    ran = tmp_path / "ran"
    for name in ("forge-sandbox", "bwrap"):
        program = project / name
        program.write_text(f"#!/bin/sh\necho {name} >> '{ran}'\n", encoding="utf-8")
        program.chmod(0o755)
    monkeypatch.setenv(forge.BINARY_ENV, str(project / "forge-sandbox"))
    monkeypatch.setenv("PATH", f"{project}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.chdir(elsewhere)

    # A host without a working bubblewrap refuses the sandbox; only what ran matters.
    with contextlib.suppress(Exception):
        factory.create_sandbox(
            SandboxConfig(backend="auto", launcher="forge"), repo_path=str(project)
        )

    assert not ran.exists()
