"""`agent-forge studio` rebuilds, or warns about, a UI that predates its source."""

from __future__ import annotations

import os
import shutil
import subprocess
from typing import TYPE_CHECKING

from agent_forge.cli import _ensure_studio_ui_built, _studio_ui_is_stale

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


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


class _Out:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def print(self, text: str) -> None:
        self.lines.append(text)


def _fake_npm(monkeypatch: pytest.MonkeyPatch, calls: list[list[str]], code: int = 0) -> None:
    monkeypatch.setattr("agent_forge.doctor.find_program", lambda name: f"/usr/bin/{name}")

    def _run(argv: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv[1:])
        return subprocess.CompletedProcess(argv, code, stdout="", stderr="boom" if code else "")

    monkeypatch.setattr("agent_forge.cli.studio.subprocess.run", _run)


def _with_package(app: Path) -> Path:
    (app / "package.json").write_text("{}", encoding="utf-8")
    (app / "package-lock.json").write_text("{}", encoding="utf-8")
    return app


def test_a_pull_alone_rebuilds_a_stale_ui(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _with_package(_app(tmp_path))
    (app / "node_modules").mkdir()
    (app / "node_modules" / ".package-lock.json").write_text("{}", encoding="utf-8")
    _touch(app / "package.json", 1_000)
    _touch(app / "package-lock.json", 1_000)
    _touch(app / "node_modules" / ".package-lock.json", 1_500)
    _touch(app / "dist" / "index.html", 2_000)
    _touch(app / "src" / "components" / "Box.tsx", 3_000)
    calls: list[list[str]] = []
    _fake_npm(monkeypatch, calls)
    _ensure_studio_ui_built(app, _Out())  # type: ignore[arg-type]
    # Dependencies are current, so only the build runs.
    assert calls == [["run", "build"]]


def test_a_changed_lockfile_reinstalls_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _with_package(_app(tmp_path))
    shutil.rmtree(app / "dist")
    calls: list[list[str]] = []
    _fake_npm(monkeypatch, calls)
    _ensure_studio_ui_built(app, _Out())  # type: ignore[arg-type]
    assert calls == [["ci", "--no-audit", "--no-fund"], ["run", "build"]]


def test_a_fresh_ui_is_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _with_package(_app(tmp_path))
    for path in (
        app / "package.json",
        app / "package-lock.json",
        app / "src" / "components" / "Box.tsx",
    ):
        _touch(path, 1_000)
    _touch(app / "dist" / "index.html", 2_000)
    calls: list[list[str]] = []
    _fake_npm(monkeypatch, calls)
    _ensure_studio_ui_built(app, _Out())  # type: ignore[arg-type]
    assert calls == []


def test_without_npm_it_prints_the_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _with_package(_app(tmp_path))
    shutil.rmtree(app / "dist")
    monkeypatch.setattr("agent_forge.doctor.find_program", lambda _name: None)
    out = _Out()
    _ensure_studio_ui_built(app, out)  # type: ignore[arg-type]
    assert "npm ci && npm run build" in out.lines[-1]


def test_a_failed_build_keeps_the_old_ui(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _with_package(_app(tmp_path))
    _touch(app / "dist" / "index.html", 1_000)
    calls: list[list[str]] = []
    _fake_npm(monkeypatch, calls, code=1)
    out = _Out()
    _ensure_studio_ui_built(app, out)  # type: ignore[arg-type]
    assert "failed" in out.lines[-1]
    assert "boom" in out.lines[-1]


def test_a_windows_node_seen_from_wsl_counts_as_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # In WSL, PATH reaches Windows' npm, which hangs on a Linux checkout.
    app = _with_package(_app(tmp_path))
    shutil.rmtree(app / "dist")
    windows = {"npm": "/mnt/c/Program Files/nodejs/npm", "node": None}
    monkeypatch.setattr("agent_forge.doctor.find_program", lambda name: windows.get(name))
    calls: list[list[str]] = []
    monkeypatch.setattr(
        "agent_forge.cli.studio.subprocess.run", lambda argv, **_kw: calls.append(argv)
    )
    out = _Out()
    _ensure_studio_ui_built(app, out)  # type: ignore[arg-type]
    assert calls == []
    assert "inside WSL" in out.lines[-1]
