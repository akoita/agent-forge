"""The release wheel ships the Studio UI, and an install without it says so (#736)."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from agent_forge.cli import studio

ROOT = Path(__file__).resolve().parents[2]


def _built(folder: Path) -> Path:
    folder.mkdir(parents=True)
    (folder / "index.html").write_text("<html>", encoding="utf-8")
    return folder


@pytest.fixture
def hook_class(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Load ``hatch_build.py`` with a stand-in for hatchling, a build-time dependency."""

    class _Interface:
        def __init__(self, root: Path, target_name: str) -> None:
            self.root, self.target_name = str(root), target_name

    module = types.ModuleType("hatchling.builders.hooks.plugin.interface")
    module.BuildHookInterface = _Interface  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, module.__name__, module)
    spec = importlib.util.spec_from_file_location("hatch_build", ROOT / "hatch_build.py")
    assert spec is not None
    assert spec.loader is not None
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded.CustomBuildHook


@pytest.mark.parametrize(
    ("target", "version", "expected"),
    [
        ("wheel", "standard", "agent_forge/studio_dist"),
        ("sdist", "standard", "apps/studio/dist"),
        ("wheel", "editable", None),
    ],
)
def test_build_hook_ships_the_built_ui(
    tmp_path: Path, hook_class: Any, target: str, version: str, expected: str | None
) -> None:
    dist = _built(tmp_path / "apps" / "studio" / "dist")
    data: dict[str, Any] = {"force_include": {}}
    hook_class(tmp_path, target).initialize(version, data)
    assert data["force_include"] == ({str(dist): expected} if expected else {})


def test_build_hook_adds_nothing_without_a_build(tmp_path: Path, hook_class: Any) -> None:
    data: dict[str, Any] = {"force_include": {}}
    hook_class(tmp_path, "wheel").initialize("standard", data)
    assert data["force_include"] == {}


def test_installed_package_serves_its_own_ui(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    packaged = _built(tmp_path / "studio_dist")
    monkeypatch.setattr(studio, "_REPO_STUDIO_APP", tmp_path / "apps" / "studio")
    monkeypatch.setattr(studio, "_PACKAGED_STUDIO_DIST", packaged)
    assert studio._resolve_studio_dist_dir(None) == packaged


def test_checkout_build_wins_over_the_packaged_ui(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = tmp_path / "apps" / "studio"
    checkout = _built(app / "dist")
    monkeypatch.setattr(studio, "_REPO_STUDIO_APP", app)
    monkeypatch.setattr(studio, "_PACKAGED_STUDIO_DIST", _built(tmp_path / "studio_dist"))
    assert studio._resolve_studio_dist_dir(None) == checkout


def test_install_without_ui_exits_with_a_clear_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(studio, "_REPO_STUDIO_APP", tmp_path)
    with pytest.raises(SystemExit) as caught:
        studio._require_studio_ui(None)
    assert caught.value.code == 1
    assert "has no Studio UI" in capsys.readouterr().err


def test_checkout_without_a_build_may_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "package.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(studio, "_REPO_STUDIO_APP", tmp_path)
    studio._require_studio_ui(None)


def test_build_hook_puts_forge_sandbox_in_a_platform_wheel(
    tmp_path: Path, hook_class: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = tmp_path / "forge-sandbox"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    monkeypatch.setenv("FORGE_SANDBOX_WHEEL_BINARY", str(binary))
    monkeypatch.setenv("FORGE_SANDBOX_WHEEL_PLATFORM", "manylinux_2_17_x86_64")

    data: dict[str, Any] = {"force_include": {}}
    hook_class(tmp_path, "wheel").initialize("standard", data)
    assert data == {
        "force_include": {str(binary): "agent_forge/sandbox/bin/forge-sandbox"},
        "pure_python": False,
        "tag": "py3-none-manylinux_2_17_x86_64",
    }

    for target, version in (("sdist", "standard"), ("wheel", "editable")):
        data = {"force_include": {}}
        hook_class(tmp_path, target).initialize(version, data)
        assert data == {"force_include": {}}


def test_build_hook_refuses_half_a_forge_sandbox_setting(
    tmp_path: Path, hook_class: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("FORGE_SANDBOX_WHEEL_BINARY", raising=False)
    monkeypatch.setenv("FORGE_SANDBOX_WHEEL_PLATFORM", "manylinux_2_17_x86_64")
    with pytest.raises(ValueError, match="Set both"):
        hook_class(tmp_path, "wheel").initialize("standard", {"force_include": {}})
    monkeypatch.setenv("FORGE_SANDBOX_WHEEL_BINARY", str(tmp_path / "missing"))
    with pytest.raises(ValueError, match="does not name an executable"):
        hook_class(tmp_path, "wheel").initialize("standard", {"force_include": {}})
