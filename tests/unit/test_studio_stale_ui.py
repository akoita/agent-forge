"""`agent-forge studio` warns when the built UI predates its source."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from agent_forge.cli import _studio_ui_is_stale

if TYPE_CHECKING:
    from pathlib import Path


def _app(tmp_path: Path) -> Path:
    app = tmp_path / "studio"
    (app / "src" / "components").mkdir(parents=True)
    (app / "src" / "components" / "Box.tsx").write_text("x", encoding="utf-8")
    (app / "dist").mkdir()
    (app / "dist" / "index.html").write_text("<html>", encoding="utf-8")
    return app


def _touch(path: Path, at: float) -> None:
    os.utime(path, (at, at))


def test_fresh_build_is_not_stale(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _touch(app / "src" / "components" / "Box.tsx", 1_000)
    _touch(app / "dist" / "index.html", 2_000)
    assert _studio_ui_is_stale(app / "dist") is False


def test_source_pulled_after_build_is_stale(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _touch(app / "dist" / "index.html", 1_000)
    _touch(app / "src" / "components" / "Box.tsx", 2_000)
    assert _studio_ui_is_stale(app / "dist") is True


def test_packaged_ui_without_source_is_never_stale(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>", encoding="utf-8")
    assert _studio_ui_is_stale(dist) is False
