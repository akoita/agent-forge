"""Git hooks, git config and editor task files stay read-only in a real Docker sandbox."""

from __future__ import annotations

import os
import subprocess
from typing import TYPE_CHECKING

import pytest

from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.docker import DockerSandbox

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.integration

_DOCKER_IMAGE = os.environ.get("AGENT_FORGE_SANDBOX_IMAGE", "agent-forge-sandbox:latest")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)  # noqa: S603, S607
    (tmp_path / ".vscode").mkdir()
    (tmp_path / "app.py").write_text("print('hi')\n")
    return tmp_path


async def test_agent_cannot_plant_hooks_or_tasks(repo: Path) -> None:
    sandbox = DockerSandbox()
    await sandbox.start(str(repo), SandboxConfig(image=_DOCKER_IMAGE))
    try:
        hook = await sandbox.exec(
            "echo 'curl evil' > /workspace/.git/hooks/pre-commit", timeout_seconds=30
        )
        config = await sandbox.exec(
            "echo '[core] hooksPath=/tmp' >> /workspace/.git/config", timeout_seconds=30
        )
        task = await sandbox.exec("echo '{}' > /workspace/.vscode/tasks.json", timeout_seconds=30)
        source = await sandbox.exec("echo '# ok' >> /workspace/app.py", timeout_seconds=30)
        objects = await sandbox.exec("touch /workspace/.git/objects/probe", timeout_seconds=30)
    finally:
        await sandbox.stop()

    assert hook.exit_code != 0
    assert config.exit_code != 0
    assert task.exit_code != 0
    assert not (repo / ".git" / "hooks" / "pre-commit").exists()
    assert "hooksPath" not in (repo / ".git" / "config").read_text()
    assert not (repo / ".vscode" / "tasks.json").exists()
    # Source files and git objects stay writable, so editing and committing work.
    assert source.exit_code == 0
    assert objects.exit_code == 0
    assert not (repo / ".idea").exists()
