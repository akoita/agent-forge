"""Unit tests for sandbox backend selection."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

from agent_forge.llm.errors import SandboxStartupError
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.bwrap import BwrapSandbox
from agent_forge.sandbox.docker import DockerSandbox
from agent_forge.sandbox.factory import create_sandbox
from agent_forge.sandbox.preflight import PreflightResult
from tests.unit._cloud import requires_cloud

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

_OK = PreflightResult(True, "bwrap works")
_FAIL = PreflightResult(False, "bwrap is not installed", "Install it: sudo apt install bubblewrap")


def _no_docker_daemon() -> AbstractContextManager[object]:
    """Let ``DockerSandbox()`` construct its client without a running daemon."""
    return patch("agent_forge.sandbox.docker.docker.from_env", return_value=MagicMock())


class TestCreateSandbox:
    def test_docker_backend(self) -> None:
        with _no_docker_daemon():
            sandbox = create_sandbox(SandboxConfig(backend="docker"))
        assert isinstance(sandbox, DockerSandbox)

    def test_bwrap_backend(self) -> None:
        sandbox = create_sandbox(SandboxConfig(backend="bwrap"))
        assert isinstance(sandbox, BwrapSandbox)

    def test_auto_prefers_the_native_sandbox(self) -> None:
        with (
            patch("agent_forge.sandbox.factory._docker_available", return_value=True),
            patch("agent_forge.sandbox.factory.check_native", return_value=_OK),
        ):
            sandbox = create_sandbox(SandboxConfig(backend="auto"))
        assert isinstance(sandbox, BwrapSandbox)

    def test_auto_falls_back_to_docker(self) -> None:
        with (
            patch("agent_forge.sandbox.factory._docker_available", return_value=True),
            patch("agent_forge.sandbox.factory.check_native", return_value=_FAIL),
            _no_docker_daemon(),
        ):
            sandbox = create_sandbox(SandboxConfig(backend="auto"))
        assert isinstance(sandbox, DockerSandbox)

    def test_auto_raises_when_no_backend_available(self) -> None:
        with (
            patch("agent_forge.sandbox.factory._docker_available", return_value=False),
            patch("agent_forge.sandbox.factory.check_native", return_value=_FAIL),
            pytest.raises(SandboxStartupError, match="No sandbox can run on this machine"),
        ):
            create_sandbox(SandboxConfig(backend="auto"))

    def test_default_backend_is_auto(self) -> None:
        from agent_forge.config import SandboxSettings

        assert SandboxSettings().backend == "auto"

    def test_native_uses_bwrap_when_preflight_passes(self) -> None:
        with patch("agent_forge.sandbox.factory.check_native", return_value=_OK):
            sandbox = create_sandbox(SandboxConfig(backend="native"))
        assert isinstance(sandbox, BwrapSandbox)

    def test_native_fails_closed_with_the_fix(self) -> None:
        with (
            patch("agent_forge.sandbox.factory.check_native", return_value=_FAIL),
            patch("agent_forge.sandbox.factory._docker_available", return_value=True),
            pytest.raises(SandboxStartupError, match="sudo apt install bubblewrap"),
        ):
            create_sandbox(SandboxConfig(backend="native"))

    def test_native_never_falls_back_to_docker(self) -> None:
        docker_probe = patch("agent_forge.sandbox.factory._docker_available")
        with (
            patch("agent_forge.sandbox.factory.check_native", return_value=_FAIL),
            docker_probe as probe,
            pytest.raises(SandboxStartupError),
        ):
            create_sandbox(SandboxConfig(backend="native"))
        probe.assert_not_called()

    def test_unknown_backend_is_refused(self) -> None:
        with pytest.raises(SandboxStartupError, match="Unknown sandbox backend"):
            create_sandbox(SandboxConfig(backend="host"))


@requires_cloud
def test_hosted_service_runs_in_docker_by_default(tmp_path) -> None:
    from agent_forge.config import ForgeConfig
    from agent_forge_cloud.service.app import HostedRunService

    service = HostedRunService(
        service_root=tmp_path, runs_dir=tmp_path / "runs", config=ForgeConfig()
    )
    assert service._config.sandbox.backend == "docker"
