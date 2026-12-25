"""The real-project eval end to end on a local project, with no network (#903)."""

from __future__ import annotations

import platform
import shutil
from typing import TYPE_CHECKING

import pytest

from agent_forge.eval.real_projects import (
    Edit,
    Project,
    Workspace,
    fetch_workspace,
    run_project,
)
from agent_forge.testing import init_repo

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
@pytest.mark.parametrize(("wanted", "landed"), [("new", True), ("other", False)])
async def test_a_change_lands_only_when_its_check_passes(wanted: str, landed: bool) -> None:
    if platform.system() != "Linux" or shutil.which("bwrap") is None:
        pytest.skip("bubblewrap is not available")
    project = Project(
        name="local",
        stack="Shell",
        repo="",
        commit="0" * 40,
        check=f"grep -qx {wanted} a.txt",
        edits=(Edit("a.txt", "new\n"),),
    )
    roots: list[Path] = []

    def _fetch(_project: Project, target: Path) -> Path:
        roots.append(init_repo(target, {"a.txt": "old\n"}))
        return target

    result = await run_project(project, network="off", fetch=_fetch)

    assert result.landed is landed, result.detail
    assert result.hosts_reached == []
    assert not roots[0].exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("layout", ["one-repository", "folder-of-repositories"])
async def test_a_change_lands_across_a_folder_with_several_projects(layout: str) -> None:
    if platform.system() != "Linux" or shutil.which("bwrap") is None:
        pytest.skip("bubblewrap is not available")
    parts = tuple(
        Project(
            name=name,
            stack="Shell",
            repo="",
            commit="0" * 40,
            check="grep -qx new a.txt",
            edits=(Edit("a.txt", "new\n"),),
        )
        for name in ("one", "two")
    )
    workspace = Workspace("both", layout, parts)

    def _part(_project: Project, folder: Path) -> Path:
        return init_repo(folder, {"a.txt": "old\n"})

    def _fetch(_project: Project, target: Path) -> Path:
        return fetch_workspace(workspace, target, _part)

    result = await run_project(workspace.as_project(), network="off", fetch=_fetch)

    # Merged in the one repository; applied to the files of the folder of repositories.
    assert result.landed, result.detail
    assert result.hosts_reached == []
