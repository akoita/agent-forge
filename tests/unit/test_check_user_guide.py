"""Unit tests for ``scripts/check_user_guide.py`` (user guide follows visible changes)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from types import ModuleType

_SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "check_user_guide.py"


def _load_module() -> ModuleType:
    """Import ``check_user_guide.py`` as a module from its file path."""
    spec = importlib.util.spec_from_file_location("check_user_guide", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ug: ModuleType = _load_module()

BEFORE = "# Changelog\n\n## [Unreleased]\n\n## [1.0.0] - 2026-01-01\n\n### Added\n- Old.\n"


def _with(section: str, entry: str = "- New button.") -> str:
    return BEFORE.replace("## [Unreleased]\n", f"## [Unreleased]\n\n### {section}\n{entry}\n")


@pytest.mark.parametrize("section", ["Added", "Changed", "Removed"])
def test_visible_change_without_the_guide_fails(section: str) -> None:
    assert ug.check(BEFORE, _with(section), ["CHANGELOG.md"], "feat: x") == ["- New button."]


def test_visible_change_with_a_guide_page_passes() -> None:
    files = ["CHANGELOG.md", "docs/guide/first-task.md"]
    assert ug.check(BEFORE, _with("Added"), files, "feat: x") == []


def test_a_fix_needs_no_guide_change() -> None:
    assert ug.check(BEFORE, _with("Fixed"), ["CHANGELOG.md"], "fix: x") == []


def test_no_changelog_entry_needs_no_guide_change() -> None:
    assert ug.check(BEFORE, BEFORE, ["agent_forge/config.py"], "refactor: x") == []


def test_opt_out_needs_a_reason() -> None:
    after = _with("Added")
    message = "feat: x\n\nUser-guide: none, only the Python SDK changes\n"
    assert ug.check(BEFORE, after, ["CHANGELOG.md"], message) == []
    assert ug.check(BEFORE, after, ["CHANGELOG.md"], "feat: x\n\nUser-guide: none\n\nMore.") != []


def test_a_release_is_not_checked() -> None:
    after = _with("Added", "- Reworded.").replace(
        "## [Unreleased]\n", "## [Unreleased]\n\n## [1.1.0] - 2026-02-01\n"
    )
    assert ug.check(BEFORE, after, ["CHANGELOG.md"], "chore(release): v1.1.0") == []
