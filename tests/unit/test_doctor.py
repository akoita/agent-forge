"""Tests for ``agent-forge doctor`` and the sandbox preflight checks."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

from click.testing import CliRunner

from agent_forge import doctor
from agent_forge.cli import main
from agent_forge.config import ForgeConfig, load_config
from agent_forge.llm.credentials import KEY_PAGES
from agent_forge.sandbox import preflight
from agent_forge.sandbox.preflight import PreflightResult

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _cfg(tmp_path: Path, **overrides: object) -> ForgeConfig:
    return load_config(
        cli_overrides=dict(overrides) or None,
        project_path=tmp_path / "none.toml",
        user_path=tmp_path / "none-user.toml",
    )


def _by_name(checks: list[doctor.DoctorCheck], prefix: str) -> doctor.DoctorCheck:
    return next(c for c in checks if c.name.startswith(prefix))


def test_bwrap_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preflight.platform, "system", lambda: "Linux")
    monkeypatch.setattr(preflight, "find_program", lambda _name: None)
    result = preflight.check_bwrap()
    assert not result.ok
    assert "apt install bubblewrap" in result.hint


def test_bwrap_blocked_by_apparmor(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    sysctl = tmp_path / "userns"
    sysctl.write_text("1\n")
    monkeypatch.setattr(preflight, "_APPARMOR_USERNS_SYSCTL", sysctl)
    monkeypatch.setattr(preflight.platform, "system", lambda: "Linux")
    monkeypatch.setattr(preflight, "find_program", lambda _name: "/usr/bin/bwrap")
    monkeypatch.setattr(
        preflight.subprocess,
        "run",
        lambda *a, **_k: subprocess.CompletedProcess(
            a, 1, "", "bwrap: setting up uid map: Permission denied\n"
        ),
    )
    result = preflight.check_bwrap()
    assert not result.ok
    assert "uid map" in result.detail
    assert "AppArmor" in result.hint


def test_missing_key_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "check_docker", lambda _image: PreflightResult(True, "ok"))
    checks = doctor.run_checks(_cfg(tmp_path))
    key = _by_name(checks, "Model key")
    assert key.status == "missing"
    assert "GEMINI_API_KEY" in key.hint
    assert KEY_PAGES["gemini"].url in key.hint


def test_key_picks_provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a")
    monkeypatch.setattr(doctor, "check_docker", lambda _image: PreflightResult(True, "ok"))
    key = _by_name(doctor.run_checks(_cfg(tmp_path)), "Model key")
    assert key.status == "ok"
    assert "anthropic/claude-haiku-5-5" in key.detail


def test_docker_missing_suggests_working_native(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        doctor, "check_docker", lambda _image: PreflightResult(False, "not running", "Start it.")
    )
    monkeypatch.setattr(doctor, "check_native", lambda: PreflightResult(True, "bwrap works"))
    cfg = _cfg(tmp_path, **{"sandbox.backend": "docker"})
    sandbox = _by_name(doctor.run_checks(cfg), "Sandbox")
    assert sandbox.status == "missing"
    assert "AGENT_FORGE_SANDBOX_BACKEND=native" in sandbox.hint


def test_auto_backend_prefers_native(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "check_docker", lambda _image: PreflightResult(True, "ok"))
    monkeypatch.setattr(doctor, "check_native", lambda: PreflightResult(True, "bwrap works"))
    sandbox = _by_name(doctor.run_checks(_cfg(tmp_path)), "Sandbox")
    assert (sandbox.name, sandbox.status) == ("Sandbox (auto: native)", "ok")


def test_auto_backend_falls_back_to_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "check_docker", lambda _image: PreflightResult(True, "ok"))
    monkeypatch.setattr(doctor, "check_native", lambda: PreflightResult(False, "no bwrap", "Fix."))
    sandbox = _by_name(doctor.run_checks(_cfg(tmp_path)), "Sandbox")
    assert (sandbox.name, sandbox.status) == ("Sandbox (auto: docker)", "ok")


def test_auto_backend_reports_both_when_nothing_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor, "check_docker", lambda _image: PreflightResult(False, "down"))
    monkeypatch.setattr(doctor, "check_native", lambda: PreflightResult(False, "no bwrap", "Fix."))
    sandbox = _by_name(doctor.run_checks(_cfg(tmp_path)), "Sandbox")
    assert sandbox.status == "missing"
    assert "OS sandbox: no bwrap" in sandbox.detail


def test_studio_without_node_is_optional(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = tmp_path / "studio"
    app.mkdir()
    (app / "package.json").write_text("{}")
    monkeypatch.setattr(doctor, "find_program", lambda _name: None)
    studio = doctor._check_studio(app)
    assert studio.status == "optional"
    assert "Node.js 22" in studio.hint


def test_cli_exits_nonzero_when_something_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        doctor,
        "run_checks",
        lambda _cfg, **_k: [
            doctor.DoctorCheck("Git", "missing", "git is not installed", "Install Git.")
        ],
    )
    result = CliRunner().invoke(main, ["doctor"])
    assert result.exit_code == 1
    assert "Install Git." in result.output


def test_check_native_refuses_platforms_without_a_native_sandbox(monkeypatch) -> None:
    monkeypatch.setattr(preflight.platform, "system", lambda: "Windows")
    result = preflight.check_native()
    assert not result.ok
    assert "WSL2" in result.hint


def test_check_native_on_macos_points_to_docker(monkeypatch) -> None:
    monkeypatch.setattr(preflight.platform, "system", lambda: "Darwin")
    result = preflight.check_native()
    assert not result.ok
    assert "docker" in result.hint.lower()


def test_check_native_on_linux_runs_the_bwrap_probe(monkeypatch) -> None:
    monkeypatch.setattr(preflight.platform, "system", lambda: "Linux")
    monkeypatch.setattr(preflight, "check_bwrap", lambda: PreflightResult(True, "bwrap works"))
    assert preflight.check_native().ok


def test_docker_check_uses_the_universal_image_for_projects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(doctor, "check_native", lambda: PreflightResult(False, "no"))
    monkeypatch.setattr(
        doctor, "check_docker", lambda image: seen.append(image) or PreflightResult(True, "ok")
    )
    doctor._check_sandbox(ForgeConfig())
    assert seen == ["agent-forge-sandbox:universal"]


def test_missing_image_hint_names_its_make_target() -> None:
    _make_target = preflight._make_target

    assert _make_target("agent-forge-sandbox:universal") == "build-sandbox-universal"
    assert _make_target("agent-forge-sandbox:latest") == "build-sandbox"
    assert _make_target("my/custom:1") == "build-sandbox"


def test_studio_check_names_a_windows_only_node(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = {
        "node": "/mnt/c/Program Files/nodejs/node.exe",
        "npm": "/mnt/c/Program Files/nodejs/npm",
    }
    monkeypatch.setattr(doctor, "find_program", lambda name: paths.get(name))
    check = doctor._check_studio(tmp_path)
    assert check.status == "optional"
    assert "inside WSL" in check.hint
