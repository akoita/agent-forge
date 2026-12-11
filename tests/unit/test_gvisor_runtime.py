"""Unit tests for the Docker container runtime option, gVisor's ``runsc`` (#295)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from agent_forge.config import SandboxSettings, load_config
from agent_forge.doctor import _check_sandbox
from agent_forge.llm.errors import SandboxStartupError
from agent_forge.sandbox.base import SandboxConfig, validate_container_runtime
from agent_forge.sandbox.bwrap import BwrapSandbox
from agent_forge.sandbox.docker import DockerSandbox
from agent_forge.sandbox.factory import create_sandbox, workspace_dir_for
from agent_forge.sandbox.preflight import PreflightResult

_NATIVE_OK = PreflightResult(True, "bwrap works")


@pytest.fixture
def docker_client() -> MagicMock:
    client = MagicMock()
    client.info.return_value = {"Runtimes": {"runc": {}, "runsc": {}}}
    container = MagicMock()
    container.short_id = "abc123"
    container.exec_run.return_value = (0, (b"", b""))
    client.containers.run.return_value = container
    return client


class TestSetting:
    def test_default_keeps_dockers_runtime(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("AGENT_FORGE_SANDBOX_RUNTIME", raising=False)
        assert SandboxSettings().runtime == ""
        assert SandboxConfig().runtime == ""

    @pytest.mark.parametrize("name", ["", "runc", "runsc", "runsc-kvm", " runsc "])
    def test_accepts_runc_and_gvisor(self, name: str) -> None:
        assert validate_container_runtime(name) == name.strip()

    @pytest.mark.parametrize("name", ["kata", "RUNSC", "runsc;rm", "../runsc", "runsc-"])
    def test_rejects_other_runtimes(self, name: str) -> None:
        with pytest.raises(ValidationError):
            SandboxSettings(runtime=name)

    def test_environment_override(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AGENT_FORGE_SANDBOX_RUNTIME", "runsc")
        assert load_config().sandbox.runtime == "runsc"
        # Code that builds a SandboxConfig directly honors it too.
        assert SandboxConfig().runtime == "runsc"


class TestBackendSelection:
    def test_runtime_makes_auto_choose_docker(self) -> None:
        with (
            patch("agent_forge.sandbox.factory.check_native", return_value=_NATIVE_OK),
            patch("agent_forge.sandbox.factory._docker_available", return_value=True),
            patch("agent_forge.sandbox.docker.docker.from_env", return_value=MagicMock()),
        ):
            sandbox = create_sandbox(SandboxConfig(backend="auto", runtime="runsc"))
        assert isinstance(sandbox, DockerSandbox)

    def test_auto_refuses_without_docker(self) -> None:
        with (
            patch("agent_forge.sandbox.factory.check_native", return_value=_NATIVE_OK),
            patch("agent_forge.sandbox.factory._docker_available", return_value=False),
            pytest.raises(SandboxStartupError, match="Docker is not reachable"),
        ):
            create_sandbox(SandboxConfig(backend="auto", runtime="runsc"))

    @pytest.mark.parametrize("backend", ["bwrap", "native", "seatbelt"])
    def test_native_backends_refuse_a_runtime(self, backend: str) -> None:
        with pytest.raises(SandboxStartupError, match="needs the Docker backend"):
            create_sandbox(SandboxConfig(backend=backend, runtime="runsc"))

    def test_no_runtime_keeps_native_first(self) -> None:
        with patch("agent_forge.sandbox.factory.check_native", return_value=_NATIVE_OK):
            sandbox = create_sandbox(SandboxConfig(backend="auto", runtime=""))
        assert isinstance(sandbox, BwrapSandbox)

    def test_runtime_keeps_the_workspace_mount(self) -> None:
        assert workspace_dir_for("auto", "/repo", runtime="runsc") is None


class TestDockerSandbox:
    @pytest.mark.asyncio
    async def test_container_runs_under_the_runtime(self, docker_client: MagicMock) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = docker_client
            sandbox = DockerSandbox()
            await sandbox.start("/tmp/repo", SandboxConfig(runtime="runsc"))
        kwargs = docker_client.containers.run.call_args[1]
        assert kwargs["runtime"] == "runsc"
        # gVisor adds to the container hardening; it replaces none of it.
        assert kwargs["cap_drop"] == ["ALL"]
        assert kwargs["network_mode"] == "none"
        assert kwargs["read_only"] is True
        assert sandbox.describe()["runtime"] == "runsc"
        assert "gVisor" in sandbox.describe()["label"]

    @pytest.mark.asyncio
    async def test_default_passes_no_runtime(self, docker_client: MagicMock) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = docker_client
            sandbox = DockerSandbox()
            await sandbox.start("/tmp/repo", SandboxConfig(runtime=""))
        assert "runtime" not in docker_client.containers.run.call_args[1]
        assert "runtime" not in sandbox.describe()

    @pytest.mark.asyncio
    async def test_missing_runtime_fails_closed(self, docker_client: MagicMock) -> None:
        docker_client.info.return_value = {"Runtimes": {"runc": {}}}
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = docker_client
            sandbox = DockerSandbox()
            with pytest.raises(SandboxStartupError, match="runsc install"):
                await sandbox.start("/tmp/repo", SandboxConfig(runtime="runsc"))
        docker_client.containers.run.assert_not_called()

    @pytest.mark.asyncio
    async def test_unreadable_runtimes_fail_closed(self, docker_client: MagicMock) -> None:
        docker_client.info.side_effect = RuntimeError("daemon gone")
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = docker_client
            sandbox = DockerSandbox()
            with pytest.raises(SandboxStartupError, match="daemon gone"):
                await sandbox.start("/tmp/repo", SandboxConfig(runtime="runsc"))
        docker_client.containers.run.assert_not_called()


class TestDoctor:
    def _cfg(self, backend: str, runtime: str) -> SimpleNamespace:
        sandbox = SimpleNamespace(
            backend=backend, runtime=runtime, image="agent-forge-sandbox:latest", toolchain="auto"
        )
        return SimpleNamespace(sandbox=sandbox)

    def test_reports_a_runtime_with_a_native_backend(self) -> None:
        check = _check_sandbox(self._cfg("bwrap", "runsc"))  # type: ignore[arg-type]
        assert check.status == "missing"
        assert "needs Docker" in check.detail

    def test_checks_docker_has_the_runtime(self) -> None:
        missing = PreflightResult(False, "no runsc", "install gVisor")
        with patch("agent_forge.doctor.check_docker", return_value=missing) as check_docker:
            check = _check_sandbox(self._cfg("auto", "runsc"))  # type: ignore[arg-type]
        assert check.name == "Sandbox (docker, runsc)"
        assert check.status == "missing"
        assert check_docker.call_args.kwargs == {"runtime": "runsc"}


class TestLiveNetworkUnderGVisor:
    @pytest.mark.asyncio
    async def test_joining_a_network_later_fails_loudly(
        self, docker_client: MagicMock, tmp_path: object
    ) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = docker_client
            sandbox = DockerSandbox()
            await sandbox.start(str(tmp_path), SandboxConfig(runtime="runsc"))
            with pytest.raises(ValueError, match="gVisor"):
                await sandbox.set_network_mode("registries")
        docker_client.networks.create.assert_not_called()
        assert sandbox.egress_policy is None
        assert sandbox.network_mode == "off"
