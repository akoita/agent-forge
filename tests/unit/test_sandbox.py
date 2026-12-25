"""Unit tests for the Docker sandbox.

Uses mocked Docker SDK to test container lifecycle, security constraints,
exec, read_file, write_file, and error handling.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING
from unittest.mock import ANY, MagicMock, patch

import pytest

from agent_forge.llm.errors import SandboxStartupError
from agent_forge.sandbox.base import SandboxConfig, SandboxState
from agent_forge.sandbox.docker import DockerSandbox
from agent_forge.sandbox.exec_kill import EXEC_ID_VAR

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def mock_docker_client() -> MagicMock:
    """Create a mocked Docker client."""
    client = MagicMock()
    container = MagicMock()
    container.short_id = "abc123"
    container.status = "running"
    container.exec_run.return_value = (0, (b"hello", b""))
    container.reload.return_value = None
    client.containers.run.return_value = container
    return client


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------


class TestSandboxLifecycle:
    @pytest.mark.asyncio
    async def test_initial_state(self) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = MagicMock()
            sandbox = DockerSandbox()
            assert sandbox.state == SandboxState.IDLE

    @pytest.mark.asyncio
    async def test_start(self, mock_docker_client: MagicMock) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = mock_docker_client
            sandbox = DockerSandbox()
            await sandbox.start("/tmp/repo")

            assert sandbox.state == SandboxState.RUNNING
            mock_docker_client.containers.run.assert_called_once()

    @pytest.mark.asyncio
    async def test_start_refuses_a_disk_that_ignores_case(
        self, mock_docker_client: MagicMock
    ) -> None:
        """There the read-only mounts do not hold, so no container is created."""
        with (
            patch("agent_forge.sandbox.docker.docker") as mock_docker,
            patch("agent_forge.host_git.disk_ignores_case", return_value=True),
        ):
            mock_docker.from_env.return_value = mock_docker_client
            sandbox = DockerSandbox()
            config = SandboxConfig(setup_command="touch setup-ran")
            with pytest.raises(SandboxStartupError, match="Move the project"):
                await sandbox.start("/tmp/repo", config=config)

            assert sandbox.state != SandboxState.RUNNING
            mock_docker_client.containers.run.assert_not_called()

    @pytest.mark.asyncio
    async def test_start_security_opts(self, mock_docker_client: MagicMock) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = mock_docker_client
            sandbox = DockerSandbox()
            await sandbox.start("/tmp/repo")

            call_kwargs = mock_docker_client.containers.run.call_args[1]
            assert "no-new-privileges" in call_kwargs["security_opt"]
            assert call_kwargs["read_only"] is True
            assert call_kwargs["pids_limit"] == 256
            assert "/tmp" in call_kwargs["tmpfs"]
            assert "noexec" in call_kwargs["tmpfs"]["/tmp"]
            assert call_kwargs["network_mode"] == "none"
            assert call_kwargs["user"] == f"{os.getuid()}:{os.getgid()}"

    @pytest.mark.asyncio
    async def test_start_puts_the_temporary_folder_next_to_the_caches(
        self, mock_docker_client: MagicMock
    ) -> None:
        """Build tools run what they compile there, and /tmp is small and noexec."""
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = mock_docker_client
            sandbox = DockerSandbox()
            await sandbox.start("/tmp/repo", config=SandboxConfig(writable_cache_mounts=True))

            call_kwargs = mock_docker_client.containers.run.call_args[1]
            assert call_kwargs["environment"]["TMPDIR"] == "/cache/tmp"
            options = call_kwargs["tmpfs"]["/cache/tmp"].split(",")
            assert "exec" in options
            assert "nosuid" in options
            assert "noexec" in call_kwargs["tmpfs"]["/tmp"]

    @pytest.mark.asyncio
    async def test_an_offline_start_has_the_same_scratch_space(
        self, mock_docker_client: MagicMock
    ) -> None:
        """The network can open while it runs, and downloads then need the room (#981)."""
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = mock_docker_client
            sandbox = DockerSandbox()
            config = SandboxConfig(network_mode="off", writable_cache_mounts=False)
            await sandbox.start("/tmp/repo", config=config)

            call_kwargs = mock_docker_client.containers.run.call_args[1]
            assert call_kwargs["network_mode"] == "none"
            assert call_kwargs["environment"]["HOME"] == "/cache/home"
            assert call_kwargs["environment"]["TMPDIR"] == "/cache/tmp"
            options = call_kwargs["tmpfs"]["/cache"].split(",")
            assert {"exec", "nosuid", "nodev", "size=1g"} <= set(options)
            assert {"noexec", "size=128m"} <= set(call_kwargs["tmpfs"]["/tmp"].split(","))

    @pytest.mark.asyncio
    async def test_start_with_custom_config(self, mock_docker_client: MagicMock) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = mock_docker_client
            sandbox = DockerSandbox()
            config = SandboxConfig(
                cpu_limit=2.0,
                memory_limit="1g",
                network_enabled=True,
            )
            await sandbox.start("/tmp/repo", config=config)

            call_kwargs = mock_docker_client.containers.run.call_args[1]
            assert call_kwargs["nano_cpus"] == 2_000_000_000
            assert call_kwargs["mem_limit"] == "1g"
            assert "network_mode" not in call_kwargs

    @pytest.mark.asyncio
    async def test_start_network_cache_mounts(self, mock_docker_client: MagicMock) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = mock_docker_client
            sandbox = DockerSandbox()
            config = SandboxConfig(network_enabled=True, writable_cache_mounts=True)
            await sandbox.start("/tmp/repo", config=config)

            call_kwargs = mock_docker_client.containers.run.call_args[1]
            assert "/cache" in call_kwargs["tmpfs"]
            assert "exec" in call_kwargs["tmpfs"]["/cache"]
            assert call_kwargs["environment"]["HOME"] == "/cache/home"
            assert call_kwargs["environment"]["NPM_CONFIG_CACHE"] == "/cache/npm"

    @pytest.mark.asyncio
    async def test_timeout_cap_exposed(self, mock_docker_client: MagicMock) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = mock_docker_client
            sandbox = DockerSandbox()
            await sandbox.start("/tmp/repo", config=SandboxConfig(timeout_seconds=420))

            assert sandbox.timeout_cap_seconds == 420

    @pytest.mark.asyncio
    async def test_start_already_running(self, mock_docker_client: MagicMock) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = mock_docker_client
            sandbox = DockerSandbox()
            await sandbox.start("/tmp/repo")

            with pytest.raises(RuntimeError, match="already running"):
                await sandbox.start("/tmp/repo")

    @pytest.mark.asyncio
    async def test_stop(self, mock_docker_client: MagicMock) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = mock_docker_client
            sandbox = DockerSandbox()
            await sandbox.start("/tmp/repo")
            await sandbox.stop()

            assert sandbox.state == SandboxState.STOPPED
            mock_docker_client.containers.run.return_value.stop.assert_called_once()

    @pytest.mark.asyncio
    async def test_stop_when_idle(self) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = MagicMock()
            sandbox = DockerSandbox()
            await sandbox.stop()
            assert sandbox.state == SandboxState.STOPPED

    @pytest.mark.asyncio
    async def test_is_alive(self, mock_docker_client: MagicMock) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = mock_docker_client
            sandbox = DockerSandbox()
            await sandbox.start("/tmp/repo")

            assert await sandbox.is_alive() is True

    @pytest.mark.asyncio
    async def test_is_alive_when_idle(self) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = MagicMock()
            sandbox = DockerSandbox()
            assert await sandbox.is_alive() is False


# ---------------------------------------------------------------------------
# Exec
# ---------------------------------------------------------------------------


class TestSandboxExec:
    @pytest.mark.asyncio
    async def test_exec_success(self, mock_docker_client: MagicMock) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = mock_docker_client
            sandbox = DockerSandbox()
            await sandbox.start("/tmp/repo")

            result = await sandbox.exec("echo hello")

            assert result.exit_code == 0
            assert result.stdout == "hello"
            container = mock_docker_client.containers.run.return_value
            # No chown during start anymore; just our command
            assert container.exec_run.call_count == 1
            container.exec_run.assert_called_with(
                ["bash", "-c", "echo hello"],
                demux=True,
                user=f"{os.getuid()}:{os.getgid()}",
                # The id a stop finds the command's processes by.
                environment={EXEC_ID_VAR: ANY},
            )

    @pytest.mark.asyncio
    async def test_exec_with_stderr(self, mock_docker_client: MagicMock) -> None:
        container = mock_docker_client.containers.run.return_value
        container.exec_run.return_value = (1, (b"", b"command not found"))

        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = mock_docker_client
            sandbox = DockerSandbox()
            await sandbox.start("/tmp/repo")

            result = await sandbox.exec("bad_cmd")

            assert result.exit_code == 1
            assert result.stderr == "command not found"

    @pytest.mark.asyncio
    async def test_exec_not_running(self) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = MagicMock()
            sandbox = DockerSandbox()

            with pytest.raises(RuntimeError, match="not running"):
                await sandbox.exec("echo hello")


# ---------------------------------------------------------------------------
# File Operations
# ---------------------------------------------------------------------------


class TestSandboxFileOps:
    @pytest.mark.asyncio
    async def test_read_file(self, mock_docker_client: MagicMock) -> None:
        container = mock_docker_client.containers.run.return_value
        container.exec_run.return_value = (0, (b"file contents", b""))

        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = mock_docker_client
            sandbox = DockerSandbox()
            await sandbox.start("/tmp/repo")

            content = await sandbox.read_file("/workspace/main.py")
            assert content == "file contents"

    @pytest.mark.asyncio
    async def test_read_file_not_found(self, mock_docker_client: MagicMock) -> None:
        container = mock_docker_client.containers.run.return_value
        container.exec_run.return_value = (1, (b"", b"No such file"))

        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = mock_docker_client
            sandbox = DockerSandbox()
            await sandbox.start("/tmp/repo")

            with pytest.raises(FileNotFoundError):
                await sandbox.read_file("/workspace/missing.py")

    @pytest.mark.asyncio
    async def test_write_file(self, mock_docker_client: MagicMock) -> None:
        container = mock_docker_client.containers.run.return_value
        container.exec_run.return_value = (0, (b"", b""))

        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = mock_docker_client
            sandbox = DockerSandbox()
            await sandbox.start("/tmp/repo")

            await sandbox.write_file("/workspace/new.py", "print('hi')")
            # Should have called exec at least twice (mkdir -p + write)
            # No chown during start anymore; just mkdir + write = at least 2
            assert container.exec_run.call_count >= 2


# ---------------------------------------------------------------------------
# Volume Mounts
# ---------------------------------------------------------------------------


class TestSandboxMounts:
    @pytest.mark.asyncio
    async def test_repo_mounted(self, mock_docker_client: MagicMock) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = mock_docker_client
            sandbox = DockerSandbox()
            await sandbox.start("/home/user/project")

            call_kwargs = mock_docker_client.containers.run.call_args[1]
            mounts = {mount["Source"]: mount for mount in call_kwargs["mounts"]}
            assert mounts["/home/user/project"]["Target"] == "/workspace"
            assert mounts["/home/user/project"]["Type"] == "bind"
            assert not mounts["/home/user/project"]["ReadOnly"]

    @pytest.mark.asyncio
    async def test_git_hooks_config_and_editor_tasks_are_read_only(
        self, mock_docker_client: MagicMock, tmp_path: Path
    ) -> None:
        (tmp_path / ".git" / "hooks").mkdir(parents=True)
        (tmp_path / ".git" / "config").write_text("[core]\n")
        (tmp_path / ".vscode").mkdir()
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = mock_docker_client
            sandbox = DockerSandbox()
            await sandbox.start(str(tmp_path))

            run_kwargs = mock_docker_client.containers.run.call_args[1]
            mounts = {mount["Source"]: mount for mount in run_kwargs["mounts"]}
            assert not mounts[str(tmp_path)]["ReadOnly"]
            assert mounts[f"{tmp_path}/.git/hooks"]["Target"] == "/workspace/.git/hooks"
            assert mounts[f"{tmp_path}/.git/hooks"]["ReadOnly"]
            assert mounts[f"{tmp_path}/.git/config"]["ReadOnly"]
            assert mounts[f"{tmp_path}/.vscode"]["ReadOnly"]
            # A missing path is not mounted, and a bind fails instead of creating it.
            assert f"{tmp_path}/.idea" not in mounts
            assert "volumes" not in run_kwargs
