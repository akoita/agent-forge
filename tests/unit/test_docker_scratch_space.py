"""Docker sandboxes: one /cache each, and a clear word when it is full (#981)."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

from agent_forge.agent.verification import VerificationWorkspace
from agent_forge.sandbox.base import ExecResult, SandboxConfig
from agent_forge.sandbox.docker import DockerSandbox
from agent_forge.sandbox.scratch_space import explain_full_sandbox

if TYPE_CHECKING:
    from pathlib import Path


def _cache_sources(call: object) -> list[str]:
    mounts = call.kwargs["mounts"]  # type: ignore[attr-defined]
    return [mount["Source"] for mount in mounts if mount["Target"] == "/cache"]


@pytest.fixture
def client() -> MagicMock:
    client = MagicMock()
    client.containers.run.return_value.exec_run.return_value = (0, (b"", b""))
    network = MagicMock()
    network.attrs = {"IPAM": {"Config": [{"Gateway": "127.0.0.1"}]}}
    network.name = "agent-forge-egress-test"
    client.networks.create.return_value = network
    return client


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    folder = tmp_path / "repo"
    folder.mkdir()
    (folder / "app.txt").write_text("one\n", encoding="utf-8")
    me = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for args in (["init", "-q"], ["add", "-A"], [*me, "commit", "-qm", "base"]):
        subprocess.run(["git", *args], cwd=folder, check=True)  # noqa: S603, S607
    return folder


async def test_the_folder_kept_from_setup_and_the_tmpfs_never_meet(
    client: MagicMock, repo: Path
) -> None:
    with patch("agent_forge.sandbox.docker.docker") as mock_docker:
        mock_docker.from_env.return_value = client
        for config in (SandboxConfig(setup_command="true"), SandboxConfig()):
            sandbox = DockerSandbox()
            await sandbox.start(str(repo), config)
            await sandbox.stop()

    calls = client.containers.run.call_args_list
    assert [len(_cache_sources(call)) for call in calls] == [1, 1, 0]
    assert ["/cache" in call.kwargs["tmpfs"] for call in calls] == [False, False, True]


async def test_the_independent_check_gets_an_empty_cache_of_its_own(
    client: MagicMock, repo: Path
) -> None:
    config = SandboxConfig(setup_command="true", writable_cache_mounts=True)
    with (
        patch("agent_forge.sandbox.docker.docker") as mock_docker,
        VerificationWorkspace(str(repo), "true") as workspace,
    ):
        mock_docker.from_env.return_value = client
        agent = DockerSandbox()
        await agent.start(str(workspace.workspace), config)
        assert _cache_sources(client.containers.run.call_args) == [agent._setup_cache_dir]
        (workspace.workspace / "app.txt").write_text("two\n", encoding="utf-8")

        result = await workspace.verify(
            config, agent, sandbox_factory=lambda _config: DockerSandbox()
        )

    assert result.reason == "verified"
    check = client.containers.run.call_args
    assert client.containers.run.call_count == 3  # setup, agent, check
    assert _cache_sources(check) == []
    assert "/cache" in check.kwargs["tmpfs"]


async def test_a_command_that_fills_the_sandbox_is_told_what_to_do(
    client: MagicMock, repo: Path
) -> None:
    with patch("agent_forge.sandbox.docker.docker") as mock_docker:
        mock_docker.from_env.return_value = client
        sandbox = DockerSandbox()
        await sandbox.start(str(repo), SandboxConfig(memory_limit="3g"))
        container = client.containers.run.return_value
        container.exec_run.return_value = (1, (b"", b"write: No space left on device"))
        full = await sandbox.exec("build")
        container.exec_run.return_value = (137, (b"", b""))
        killed = await sandbox.exec("build")
        await sandbox.stop()

    assert full.stderr.startswith("write: No space left on device\n[sandbox] ")
    assert "/cache and $TMPDIR hold 1g each" in full.stderr
    assert "memory limit, 3g" in killed.stderr


@pytest.mark.parametrize(
    "result",
    [
        ExecResult(0, "No space left on device", ""),
        ExecResult(1, "", "syntax error"),
        ExecResult(124, "", "Command timed out after 5s"),
    ],
)
def test_other_results_are_left_alone(result: ExecResult) -> None:
    assert explain_full_sandbox(result, "2g") is result
