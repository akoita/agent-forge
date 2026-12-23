"""Unit tests for `agent-forge super run` polish and one-line list splitting (#315)."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner

from agent_forge.cli import main
from agent_forge.observability.cost import _FALLBACK_PRICES, _PRICES_FILE
from agent_forge.orchestration.super_agent import _split_input_segments

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1. Fix add. 2. Fix mul.", ["Fix add.", "Fix mul."]),
        ("1) a 2) b 3) c", ["a", "b", "c"]),
        ("Upgrade to version 2. Then test", ["Upgrade to version 2. Then test"]),
        ("1. only one item about 3. things", ["only one item about 3. things"]),
        ("- one\n- two", ["one", "two"]),
    ],
)
def test_split_input_segments_handles_one_line_numbered_lists(
    text: str, expected: list[str]
) -> None:
    assert _split_input_segments(text) == expected


def _git_repo(path: Path) -> Path:
    path.mkdir()
    for args in (
        ["init", "-q"],
        ["config", "user.email", "t@example.com"],
        ["config", "user.name", "T"],
    ):
        subprocess.run(["git", *args], cwd=path, check=True)  # noqa: S603, S607
    (path / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=path, check=True)  # noqa: S607
    subprocess.run(["git", "commit", "-qm", "init"], cwd=path, check=True)  # noqa: S607
    return path


def test_super_run_table_lists_only_this_inputs_tickets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _git_repo(tmp_path / "repo")
    monkeypatch.setenv("AGENT_FORGE_SUPER_AGENT_PLANNER", "heuristic")
    runner = CliRunner()
    ledger = str(tmp_path / "ledger")
    base = ["super", "run", "--repo", str(repo), "--ledger-dir", ledger, "--plan-only"]

    first = runner.invoke(main, [*base, "1. Fix the alpha widget. 2. Fix the beta widget."])
    assert first.exit_code == 0, first.output
    second = runner.invoke(main, [*base, "Fix the gamma widget"])
    assert second.exit_code == 0, second.output

    assert "gamma" in second.output
    assert "alpha" not in second.output
    status = runner.invoke(main, ["super", "status", "--repo", str(repo), "--ledger-dir", ledger])
    assert "alpha" in status.output


def test_super_run_and_models_validate_accept_sandbox_backend() -> None:
    runner = CliRunner()
    for args in (["super", "run", "--help"], ["models", "validate", "--help"]):
        result = runner.invoke(main, args)
        assert result.exit_code == 0
        assert "--sandbox-backend" in result.output
    assert "--max-cost" in runner.invoke(main, ["super", "run", "--help"]).output
    assert "--max-cost" in runner.invoke(main, ["chat", "--help"]).output


@pytest.mark.parametrize(
    "model",
    [
        "claude-haiku-5-5",
        "claude-sonnet-5-6",
        "claude-opus-5-6",
        "claude-fable-5-2",
    ],
)
def test_fallback_prices_match_the_vendored_table(model: str) -> None:
    vendored = json.loads(_PRICES_FILE.read_text())[model]
    fallback = _FALLBACK_PRICES[model]
    for key in ("input_cost_per_token", "output_cost_per_token"):
        assert fallback[key] == pytest.approx(vendored[key])
