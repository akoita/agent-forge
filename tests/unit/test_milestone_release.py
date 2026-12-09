"""Unit tests for ``scripts/milestone_release.py``."""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from types import ModuleType

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT_PATH = _REPO_ROOT / "scripts" / "milestone_release.py"


def _load_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("milestone_release", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["milestone_release"] = module
    spec.loader.exec_module(module)
    return module


mr: ModuleType = _load_module()

_CHANGELOG = """# Changelog

## [Unreleased]

### Added
- New thing.

## [0.8.0] - 2026-11-25

### Added
- Old thing.
"""


@pytest.fixture
def repo(tmp_path: Path) -> dict[str, Path]:
    files = {
        "pyproject": tmp_path / "pyproject.toml",
        "init": tmp_path / "__init__.py",
        "changelog": tmp_path / "CHANGELOG.md",
        "agent_json": tmp_path / "agent.json",
        "cloud_pyproject": tmp_path / "cloud-pyproject.toml",
        "cloud_init": tmp_path / "cloud_init.py",
    }
    files["cloud_pyproject"].write_text(
        '[project]\nname = "agent-forge-cloud"\nversion = "0.8.0"\n'
        'dependencies = [\n    "agent-forge==0.8.0",\n    "fastapi>=0.115",\n]\n'
    )
    files["cloud_init"].write_text('"""Cloud."""\n\n__version__ = "0.8.0"\n')
    files["agent_json"].write_text(
        '{\n  "id": "agent-forge",\n  "version": "0.8.0",\n'
        '  "distribution": {"uvx": {"package": "agent-forge==0.8.0"}}\n}\n'
    )
    files["pyproject"].write_text(
        '[project]\nname = "agent-forge"\nversion = "0.8.0"\n\n'
        '[tool.ruff]\ntarget-version = "py311"\n'
    )
    files["init"].write_text('"""Pkg."""\n\n__version__ = "0.8.0"\n')
    files["changelog"].write_text(_CHANGELOG)
    return files


def test_prepare_bumps_versions_and_dates_changelog(repo: dict[str, Path]) -> None:
    mr.prepare("0.9.0", date=dt.date(2026, 12, 8), **repo)

    assert 'version = "0.9.0"' in repo["pyproject"].read_text()
    assert 'target-version = "py311"' in repo["pyproject"].read_text()
    assert '__version__ = "0.9.0"' in repo["init"].read_text()
    manifest = repo["agent_json"].read_text()
    assert '"version": "0.9.0"' in manifest
    assert "agent-forge==0.9.0" in manifest
    cloud = repo["cloud_pyproject"].read_text()
    assert 'version = "0.9.0"' in cloud
    assert '"agent-forge==0.9.0"' in cloud
    assert '"fastapi>=0.115"' in cloud
    assert '__version__ = "0.9.0"' in repo["cloud_init"].read_text()
    log = repo["changelog"].read_text()
    assert "## [Unreleased]\n\n## [0.9.0] - 2026-12-08\n\n### Added\n- New thing." in log
    assert mr.release_notes("0.9.0", repo["changelog"]) == "### Added\n- New thing.\n"


def test_prepare_refuses_existing_section_and_bad_version(repo: dict[str, Path]) -> None:
    with pytest.raises(mr.ReleaseError, match="already has a section"):
        mr.prepare("0.8.0", date=dt.date(2026, 12, 8), **repo)
    with pytest.raises(mr.ReleaseError, match=r"X\.Y\.Z"):
        mr.prepare("v0.9", date=dt.date(2026, 12, 8), **repo)


def test_release_notes_missing_section(repo: dict[str, Path]) -> None:
    with pytest.raises(mr.ReleaseError, match=r"no '## \[1.0.0\]' section"):
        mr.release_notes("1.0.0", repo["changelog"])


def test_plan_release_tags_unreleased_version() -> None:
    milestone = {"title": "23. Studio: Professional Agent UX", "open_issues": 0}

    plan = mr.plan_release(milestone, "0.9.0", {"v0.8.0"})

    assert plan.tag == "v0.9.0"
    assert plan.title == "v0.9.0 — Studio: Professional Agent UX"


def test_plan_release_refuses_open_issues_and_released_version() -> None:
    with pytest.raises(mr.ReleaseError, match="1 open issue"):
        mr.plan_release({"title": "24. Swarms", "open_issues": 1}, "0.9.0", set())
    with pytest.raises(mr.ReleaseError, match="already released"):
        mr.plan_release({"title": "24. Swarms", "open_issues": 0}, "0.8.0", {"v0.8.0"})


def test_plan_release_skips_release_none() -> None:
    milestone = {"title": "6. Pilot", "open_issues": 3, "description": "Not run.\nrelease: none\n"}

    plan = mr.plan_release(milestone, "0.8.0", {"v0.8.0"})

    assert plan.tag is None


def test_repo_changelog_has_section_for_current_version() -> None:
    sys.path.insert(0, str(_REPO_ROOT / "scripts"))
    from check_release import read_pyproject_version

    version = read_pyproject_version(_REPO_ROOT / "pyproject.toml")
    assert mr.release_notes(version).strip()
