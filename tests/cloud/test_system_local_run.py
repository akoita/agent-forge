"""Run a system.yaml for real on this machine (#575)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from agent_forge.cli import main
from agent_forge.config import ForgeConfig
from agent_forge.testing import FolderSandbox, ScriptedModel, call, init_repo, reply
from agent_forge_cloud.systems import LocalRunError, parse_system_yaml, run_system

if TYPE_CHECKING:
    from pathlib import Path

_CHECK = "python3 -c 'import greet, sys; sys.exit(greet.greet() != chr(104) + chr(105))'"
_GOOD = 'def greet() -> str:\n    return "hi"\n'

_SPEC = """
api_version: agent-forge.io/v1alpha1
kind: AgentSystem
metadata:
  name: local-sys
entry_agent: coder
agents:
  - id: coder
    role: worker
    instructions: Create greet.py with greet() returning "hi".
    model:
      provider: anthropic
      model: claude-haiku-5-5
    secrets:
      - name: anthropic
        env_var: ANTHROPIC_API_KEY
    approvals:
      mode: auto
    budget:
      max_iterations: 4
      max_tokens: 10000
budgets:
  max_total_tokens: 40000
eval_contract:
  verify_command: "{verify}"
  min_verified_rate: 1.0
"""


@pytest.fixture(autouse=True)
def _env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "local-test-key")


def _model(content: str) -> ScriptedModel:
    return ScriptedModel([call("write_file", path="greet.py", content=content), reply("Done.")])


async def _live(repo: Path, content: str, **kwargs: object) -> tuple[dict, list[str]]:  # type: ignore[type-arg]
    model = _model(content)
    keys: list[str] = []

    def _provider(_name: str, key: str, _model_id: str) -> ScriptedModel:
        keys.append(key)
        return model

    report = await run_system(
        parse_system_yaml(_SPEC.format(verify=_CHECK)),
        goal="Add greet",
        repo=repo,
        live=True,
        config=ForgeConfig(),
        provider_factory=_provider,
        sandbox_factory=FolderSandbox.factory,
        **kwargs,  # type: ignore[arg-type]
    )
    return report, keys


async def test_live_run_verifies_without_touching_the_repo(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", {"README.md": "demo\n"})
    report, keys = await _live(repo, _GOOD)

    assert report["simulated"] is False
    assert report["contract_passed"] is True
    assert report["steps"][0]["verified"] is True
    assert "+def greet()" in report["patch"]
    assert report["applied"] is False
    assert report["workspace"] == ""
    assert keys == ["local-test-key"]
    assert not (repo / "greet.py").exists()


async def test_apply_writes_the_verified_patch(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", {"README.md": "demo\n"})
    report, _keys = await _live(repo, _GOOD, apply=True)
    assert report["applied"] is True
    assert (repo / "greet.py").read_text(encoding="utf-8") == _GOOD


async def test_failed_check_is_not_applied(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", {"README.md": "demo\n"})
    report, _keys = await _live(repo, 'def greet() -> str:\n    return "bye"\n', apply=True)
    assert report["contract_passed"] is False
    assert report["applied"] is False
    assert not (repo / "greet.py").exists()


async def test_keep_workspace(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", {"README.md": "demo\n"})
    report, _keys = await _live(repo, _GOOD, keep_workspace=True)
    workspace = report["workspace"]
    assert workspace
    from pathlib import Path as _Path

    assert (_Path(workspace) / "greet.py").is_file()
    assert (_Path(workspace) / "README.md").is_file()


async def test_missing_key_fails_before_any_model_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    repo = init_repo(tmp_path / "repo", {"README.md": "demo\n"})
    with pytest.raises(LocalRunError, match="ANTHROPIC_API_KEY"):
        await _live(repo, _GOOD)


async def test_dry_run_simulates(tmp_path: Path) -> None:
    report = await run_system(
        parse_system_yaml(_SPEC.format(verify=_CHECK)), goal="g", repo=tmp_path, live=False
    )
    assert report["simulated"] is True
    assert "notice" in report


class TestCli:
    def _spec(self, tmp_path: Path) -> Path:
        spec = tmp_path / "system.yaml"
        spec.write_text(_SPEC.format(verify=_CHECK), encoding="utf-8")
        return spec

    def test_live_without_key_explains(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("ANTHROPIC_API_KEY")
        result = CliRunner().invoke(
            main,
            [
                "system",
                "run",
                str(self._spec(tmp_path)),
                "--goal",
                "g",
                "--repo",
                str(tmp_path),
                "--live",
            ],
        )
        assert result.exit_code == 1
        assert "ANTHROPIC_API_KEY" in result.output

    def test_apply_needs_live(self, tmp_path: Path) -> None:
        result = CliRunner().invoke(
            main,
            [
                "system",
                "run",
                str(self._spec(tmp_path)),
                "--goal",
                "g",
                "--repo",
                str(tmp_path),
                "--apply",
            ],
        )
        assert result.exit_code == 2
        assert "need --live" in result.output

    def test_live_report_is_printed(self, tmp_path: Path) -> None:
        fake = {
            "simulated": False,
            "contract_passed": True,
            "summary": "System 'local-sys' ran 1 agent(s): 1/1 verified",
            "steps": [
                {"agent_id": "coder", "role": "worker", "state": "integrated", "verified": True}
            ],
            "patch": "diff --git a/greet.py b/greet.py\n+++ b/greet.py\n+x\n",
            "applied": False,
            "workspace": "",
        }

        async def _fake_run(*_a: object, **_k: object) -> dict:  # type: ignore[type-arg]
            return fake

        with patch("agent_forge_cloud.systems.local_run.run_system", _fake_run):
            text = CliRunner().invoke(
                main,
                [
                    "system",
                    "run",
                    str(self._spec(tmp_path)),
                    "--goal",
                    "g",
                    "--repo",
                    str(tmp_path),
                    "--live",
                ],
            )
            as_json = CliRunner().invoke(
                main,
                [
                    "system",
                    "run",
                    str(self._spec(tmp_path)),
                    "--goal",
                    "g",
                    "--repo",
                    str(tmp_path),
                    "--live",
                    "--output-format",
                    "json",
                ],
            )
        assert text.exit_code == 0, text.output
        assert "PASS" in text.output
        assert "greet.py" in text.output
        assert "--apply" in text.output
        assert json.loads(as_json.output)["contract_passed"] is True
