"""The folders that hold read-only project paths stay in place, on each Linux sandbox."""

from __future__ import annotations

import os
import platform
import shutil
from typing import TYPE_CHECKING

import pytest

from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.bwrap import BwrapSandbox
from agent_forge.sandbox.forge import (
    BINARY_ENV,
    ForgeSandbox,
    forge_sandbox_missing,
    forge_sandbox_path,
)

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.sandbox.base import Sandbox

pytestmark = pytest.mark.integration


def _sandbox(kind: str) -> tuple[Sandbox, SandboxConfig]:
    if kind == "docker":
        docker = pytest.importorskip("docker")
        image = os.environ.get("AGENT_FORGE_SANDBOX_IMAGE", "agent-forge-sandbox:latest")
        try:
            docker.from_env().images.get(image)
        except docker.errors.DockerException:
            pytest.skip("Docker or its sandbox image is not available")
        from agent_forge.sandbox.docker import DockerSandbox

        return DockerSandbox(), SandboxConfig(image=image)
    if platform.system() != "Linux" or shutil.which("bwrap") is None:
        pytest.skip("bubblewrap is not available")
    if kind == "bwrap":
        return BwrapSandbox(), SandboxConfig(backend="bwrap")
    if forge_sandbox_path() is None:
        assert not os.environ.get(BINARY_ENV), forge_sandbox_missing()
        pytest.skip(f"forge-sandbox is not built; set {BINARY_ENV}")
    return ForgeSandbox(), SandboxConfig(backend="bwrap", launcher="forge")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["bwrap", "forge", "docker"])
async def test_a_folder_with_a_read_only_path_cannot_be_moved(tmp_path: Path, kind: str) -> None:
    sandbox, config = _sandbox(kind)
    for name in (".agents/plugins", ".agent-forge/plugins", ".agents/skills", ".config"):
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / ".agent-forge" / "hooks.json").write_text("{}\n", encoding="utf-8")
    for folder in (tmp_path, *(p for p in tmp_path.rglob("*") if p.is_dir())):
        folder.chmod(0o777)

    await sandbox.start(str(tmp_path), config)
    try:
        moved = [
            (await sandbox.exec(f"mv {name} moved{name}")).exit_code
            for name in (".agents", ".agent-forge")
        ]
        # The rest of those folders, and the project, stay writable.
        rest = await sandbox.exec(
            "echo a > .agents/skills/a && echo b > .agent-forge/memory.md && mv .config other"
        )
        inside = await sandbox.exec("echo x > .agents/plugins/x")
    finally:
        await sandbox.stop()

    assert 0 not in moved
    assert rest.exit_code == 0, rest.stderr
    assert inside.exit_code != 0
    assert (tmp_path / ".agents" / "plugins").is_dir()
    assert (tmp_path / ".agent-forge" / "hooks.json").is_file()
    assert (tmp_path / ".agents" / "skills" / "a").read_text(encoding="utf-8") == "a\n"
    assert not [path.name for path in tmp_path.iterdir() if path.name.startswith("moved")]
