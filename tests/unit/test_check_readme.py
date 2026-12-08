"""Unit tests for ``scripts/check_readme.py`` (the README length guard)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from types import ModuleType

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT_PATH = _ROOT / "scripts" / "check_readme.py"


def _load_module() -> ModuleType:
    """Import ``check_readme.py`` as a module from its file path."""
    spec = importlib.util.spec_from_file_location("check_readme", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cr: ModuleType = _load_module()


def test_short_readme_passes(tmp_path: Path) -> None:
    readme = tmp_path / "README.md"
    readme.write_text("# Title\n\nShort.\n", encoding="utf-8")
    assert cr.check(readme, max_lines=10) is None
    assert cr.main([str(readme), "--max-lines", "10"]) == 0


def test_long_readme_fails_with_guidance(tmp_path: Path) -> None:
    readme = tmp_path / "README.md"
    readme.write_text("line\n" * 11, encoding="utf-8")
    problem = cr.check(readme, max_lines=10)
    assert problem is not None
    assert "11 lines" in problem
    assert "docs/getting-started.md" in problem
    assert cr.main([str(readme), "--max-lines", "10"]) == 1


def test_repository_readme_is_within_limit() -> None:
    assert cr.check(_ROOT / "README.md") is None
