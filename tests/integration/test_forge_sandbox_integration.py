"""forge-sandbox against bubblewrap on real sandboxes (RFC-016, #880)."""

from __future__ import annotations

import os
import platform
import shutil
from pathlib import Path

import pytest

from agent_forge.eval import sandbox_diff as d
from agent_forge.sandbox import bwrap
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.bwrap import BwrapSandbox
from agent_forge.sandbox.forge import (
    BINARY_ENV,
    ForgeSandbox,
    forge_sandbox_missing,
    forge_sandbox_path,
)

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _require_both() -> None:
    if platform.system() != "Linux" or shutil.which("bwrap") is None:
        pytest.skip("bubblewrap is not available")
    if forge_sandbox_path() is None:
        # A launcher that was named and is refused is a failure, never a skip.
        assert not os.environ.get(BINARY_ENV), forge_sandbox_missing()
        pytest.skip(f"forge-sandbox is not built; set {BINARY_ENV}")


@pytest.mark.asyncio
async def test_forge_matches_bwrap_on_every_probe() -> None:
    report = await d.run_diff(("bwrap", BwrapSandbox), ("forge", ForgeSandbox), generated=20)
    assert report.errors == []
    assert report.differences == [], d.render_markdown(report)
    assert report.probes > 60


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox_type", [BwrapSandbox, ForgeSandbox])
async def test_private_files_are_hidden_by_both_launchers(
    sandbox_type: type[BwrapSandbox], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A private folder shows empty and read-only, a private file shows empty."""
    folder, file = Path("/usr/share"), Path("/etc/hostname")
    monkeypatch.setattr(bwrap, "private_files_in", lambda _dirs: [folder, file])
    sandbox = sandbox_type()
    await sandbox.start(str(tmp_path), SandboxConfig(backend="bwrap", network_mode="off"))
    try:
        result = await sandbox.exec(
            f"ls -A {folder} | wc -l; wc -c < {file}; touch {folder}/x 2>&1; true"
        )
    finally:
        await sandbox.stop()
    lines = result.stdout.splitlines()
    assert lines[:2] == ["0", "0"], result.stdout + result.stderr
    assert "Read-only file system" in result.stdout + result.stderr


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox_type", [BwrapSandbox, ForgeSandbox])
async def test_a_git_folder_is_shown_by_both_launchers(
    sandbox_type: type[BwrapSandbox], tmp_path: Path
) -> None:
    project = tmp_path / "project"
    (project / "inner").mkdir(parents=True)
    git = (tmp_path / "git-data").resolve()
    git.mkdir()
    (git / "marker").write_text("prepared", encoding="utf-8")
    sandbox = sandbox_type()
    await sandbox.start(
        str(project), SandboxConfig(backend="bwrap", git_folders={"inner": str(git)})
    )
    try:
        result = await sandbox.exec("cat inner/.git/marker; echo; echo more > inner/.git/new")
    finally:
        await sandbox.stop()

    assert result.exit_code == 0, result.stderr
    assert result.stdout.strip() == "prepared"
    assert (git / "new").read_text(encoding="utf-8") == "more\n"
