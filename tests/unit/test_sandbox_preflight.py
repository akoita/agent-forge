"""Sandbox preflight checks for Docker, bubblewrap and Seatbelt, with stubbed hosts (#587)."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import docker
import pytest
from docker.errors import ImageNotFound

from agent_forge.sandbox import preflight
from agent_forge.sandbox.preflight import (
    _make_target,
    check_bwrap,
    check_docker,
    check_native,
    check_seatbelt,
)

# ── Docker ──────────────────────────────────────────────────────────────


@pytest.fixture
def docker_client(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    client = MagicMock()
    client.info.return_value = {"Runtimes": {"runc": {}}}
    monkeypatch.setattr(docker, "from_env", lambda: client)
    return client


def test_docker_ready(docker_client: MagicMock) -> None:
    result = check_docker("agent-forge-sandbox:latest")
    assert result.ok is True
    assert result.detail == "Docker works, and agent-forge-sandbox:latest is built"
    docker_client.close.assert_called_once()


def test_docker_not_running(monkeypatch: pytest.MonkeyPatch) -> None:
    def _down() -> None:
        raise docker.errors.DockerException("no socket")

    monkeypatch.setattr(docker, "from_env", _down)
    result = check_docker("img")
    assert result.ok is False
    assert result.detail == "Docker is not running or not installed"
    assert "Start Docker" in result.hint


def test_docker_ping_fails(docker_client: MagicMock) -> None:
    docker_client.ping.side_effect = RuntimeError("timeout")
    result = check_docker("img")
    assert result.ok is False
    assert result.detail == "Docker did not answer: timeout"
    docker_client.close.assert_called_once()


@pytest.mark.parametrize(
    ("image", "target"),
    [
        ("agent-forge-sandbox:latest", "build-sandbox"),
        ("agent-forge-sandbox", "build-sandbox"),
        ("agent-forge-sandbox:node", "build-sandbox-node"),
        ("my/custom:1.0", "build-sandbox"),
    ],
)
def test_docker_missing_image_names_the_make_target(
    docker_client: MagicMock, image: str, target: str
) -> None:
    docker_client.images.get.side_effect = ImageNotFound("nope")
    result = check_docker(image)
    assert result.ok is False
    assert f"the sandbox image {image} is not built" in result.detail
    assert result.hint == f"Build it once from your clone: make {target}"
    assert _make_target(image) == target


def test_docker_without_the_requested_runtime(docker_client: MagicMock) -> None:
    result = check_docker("img", runtime="runsc")
    assert result.ok is False
    assert "no 'runsc' container runtime" in result.detail
    assert "runsc install" in result.hint


def test_docker_with_the_requested_runtime(docker_client: MagicMock) -> None:
    docker_client.info.return_value = {"Runtimes": {"runc": {}, "runsc": {}}}
    result = check_docker("img", runtime="runsc")
    assert result.ok is True
    assert "runs it under runsc" in result.detail


def test_docker_info_without_runtimes(docker_client: MagicMock) -> None:
    docker_client.info.return_value = {}
    assert check_docker("img", runtime="runsc").ok is False


# ── Seatbelt ────────────────────────────────────────────────────────────


@pytest.fixture
def sandbox_exec(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"exists": True, "result": subprocess.CompletedProcess([], 0, "", "")}
    monkeypatch.setattr(
        preflight.Path,
        "exists",
        lambda self: state["exists"] if "sandbox-exec" in str(self) else False,
    )

    def _run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        state["argv"] = argv
        if isinstance(state["result"], Exception):
            raise state["result"]
        return state["result"]

    monkeypatch.setattr(preflight.subprocess, "run", _run)
    return state


def test_seatbelt_works(sandbox_exec: dict[str, Any]) -> None:
    result = check_seatbelt()
    assert result.ok is True
    assert sandbox_exec["argv"][:2] == ["/usr/bin/sandbox-exec", "-p"]


def test_seatbelt_missing(sandbox_exec: dict[str, Any]) -> None:
    sandbox_exec["exists"] = False
    assert check_seatbelt().detail == "sandbox-exec is missing"


def test_seatbelt_nested(sandbox_exec: dict[str, Any]) -> None:
    sandbox_exec["result"] = subprocess.CompletedProcess(
        [], 71, "", "sandbox_apply: Operation not permitted"
    )
    result = check_seatbelt()
    assert result.ok is False
    assert "Operation not permitted" in result.detail
    assert "cannot run inside another sandbox" in result.hint


def test_seatbelt_failure_without_stderr(sandbox_exec: dict[str, Any]) -> None:
    sandbox_exec["result"] = subprocess.CompletedProcess([], 3, "", "")
    assert check_seatbelt().detail.endswith("exit 3")


def test_seatbelt_does_not_start(sandbox_exec: dict[str, Any]) -> None:
    sandbox_exec["result"] = subprocess.TimeoutExpired("sandbox-exec", 10)
    result = check_seatbelt()
    assert result.ok is False
    assert result.detail.startswith("sandbox-exec did not run")


# ── Platform routing and bubblewrap ─────────────────────────────────────


@pytest.mark.parametrize(
    ("system", "expected"), [("Linux", "bwrap"), ("Darwin", "seatbelt"), ("Windows", None)]
)
def test_check_native_routes_by_platform(
    monkeypatch: pytest.MonkeyPatch, system: str, expected: str | None
) -> None:
    monkeypatch.setattr(preflight.platform, "system", lambda: system)
    monkeypatch.setattr(preflight, "check_bwrap", lambda: SimpleNamespace(ok=True, detail="bwrap"))
    monkeypatch.setattr(
        preflight, "check_seatbelt", lambda: SimpleNamespace(ok=True, detail="seatbelt")
    )
    result = check_native()
    if expected is None:
        assert result.ok is False
        assert "no native sandbox exists for Windows" in result.detail
        assert "WSL2" in result.hint
    else:
        assert result.detail == expected


def test_bwrap_is_linux_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preflight.platform, "system", lambda: "Darwin")
    assert check_bwrap().detail == "Bubblewrap runs on Linux only"


@pytest.fixture
def linux_bwrap(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {
        "which": {"bwrap": "/usr/bin/bwrap", "nsenter": "/usr/bin/nsenter"},
        "result": subprocess.CompletedProcess([], 0, "", ""),
        "apparmor": False,
    }
    monkeypatch.setattr(preflight.platform, "system", lambda: "Linux")
    monkeypatch.setattr(preflight.shutil, "which", lambda name: state["which"].get(name))

    def _run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if isinstance(state["result"], Exception):
            raise state["result"]
        return state["result"]

    monkeypatch.setattr(preflight.subprocess, "run", _run)
    monkeypatch.setattr(preflight, "_apparmor_blocks_userns", lambda: state["apparmor"])
    monkeypatch.setattr("agent_forge.sandbox.seccomp.native_arch", lambda: "x86_64")
    return state


def test_bwrap_works(linux_bwrap: dict[str, Any]) -> None:
    result = check_bwrap()
    assert result.ok is True
    assert result.detail == "bwrap works (/usr/bin/bwrap)"


def test_bwrap_not_installed(linux_bwrap: dict[str, Any]) -> None:
    del linux_bwrap["which"]["bwrap"]
    result = check_bwrap()
    assert result.detail == "bwrap is not installed"
    assert "apt install bubblewrap" in result.hint


def test_bwrap_without_nsenter(linux_bwrap: dict[str, Any]) -> None:
    del linux_bwrap["which"]["nsenter"]
    assert check_bwrap().detail == "nsenter is not installed"


def test_bwrap_without_a_seccomp_filter(
    linux_bwrap: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agent_forge.sandbox.seccomp.native_arch", lambda: None)
    assert "no seccomp filter exists" in check_bwrap().detail


@pytest.mark.parametrize(("apparmor", "hint"), [(True, "AppArmor"), (False, "user namespaces")])
def test_bwrap_blocked(linux_bwrap: dict[str, Any], apparmor: bool, hint: str) -> None:
    linux_bwrap["apparmor"] = apparmor
    linux_bwrap["result"] = subprocess.CompletedProcess(
        [], 1, "", "bwrap: setting up uid map: Permission denied\n"
    )
    result = check_bwrap()
    assert result.ok is False
    assert result.detail == (
        "bwrap is installed but cannot create a sandbox: "
        "bwrap: setting up uid map: Permission denied"
    )
    assert hint in result.hint


def test_bwrap_blocked_without_output(linux_bwrap: dict[str, Any]) -> None:
    linux_bwrap["result"] = subprocess.CompletedProcess([], 1, "", "")
    assert check_bwrap().detail == "bwrap is installed but cannot create a sandbox"


def test_bwrap_probe_times_out(linux_bwrap: dict[str, Any]) -> None:
    linux_bwrap["result"] = subprocess.TimeoutExpired("bwrap", 10)
    assert check_bwrap().detail.startswith("bwrap could not start")


@pytest.mark.parametrize(("content", "blocked"), [("1\n", True), ("0\n", False), (None, False)])
def test_apparmor_sysctl(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, content: str | None, blocked: bool
) -> None:
    path = tmp_path / "apparmor_restrict_unprivileged_userns"
    if content is not None:
        path.write_text(content)
    monkeypatch.setattr(preflight, "_APPARMOR_USERNS_SYSCTL", path)
    assert preflight._apparmor_blocks_userns() is blocked
