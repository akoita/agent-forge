"""Install hints keep the ``[extra]`` that Rich would drop, and name an inactive venv."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from agent_forge.cli import _extras, main

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def outside_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(_extras, "_REPO_ROOT", tmp_path)
    return tmp_path


def _studio_without_uvicorn() -> str:
    with patch.dict(sys.modules, {"uvicorn": None}):
        result = CliRunner().invoke(main, ["studio", "--no-open"])
    assert result.exit_code == 1
    return " ".join(result.output.split())


def test_printed_hint_keeps_the_extra(outside_checkout: Path) -> None:
    output = _studio_without_uvicorn()
    assert "pip install 'agent-forge[service]'" in output
    assert "activate it first" in output


def test_inactive_environment_is_named_first(outside_checkout: Path) -> None:
    activate = outside_checkout / ".venv" / "bin" / "activate"
    activate.parent.mkdir(parents=True)
    activate.write_text("", encoding="utf-8")
    output = _studio_without_uvicorn()
    assert "source .venv/bin/activate" in output
    assert output.index("source .venv/bin/activate") < output.index("pip install")


def test_active_environment_is_not_reported_as_inactive(
    outside_checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    activate = outside_checkout / ".venv" / "bin" / "activate"
    activate.parent.mkdir(parents=True)
    activate.write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "prefix", str(outside_checkout / ".venv"))
    assert "source" not in _studio_without_uvicorn()


def test_extension_scaffold_hint_keeps_the_extra(outside_checkout: Path) -> None:
    result = CliRunner().invoke(main, ["init-extension", "my-ext"])
    assert result.exit_code == 0, result.output
    assert "pip install -e '.[dev]'" in result.output
