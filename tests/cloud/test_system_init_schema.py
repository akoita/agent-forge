"""system init templates and the system.yaml JSON Schema (#576)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from agent_forge.cli import main
from agent_forge_cloud.systems import parse_system_yaml, validate_system
from agent_forge_cloud.systems.templates import TEMPLATES, render_template, system_json_schema

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)


@pytest.mark.parametrize("template", sorted(TEMPLATES))
def test_every_template_is_valid(template: str) -> None:
    text = render_template(
        template,
        name="demo",
        path="system.yaml",
        provider="anthropic",
        model="claude-haiku-5-5",
        key_env="ANTHROPIC_API_KEY",
        verify="python3 -m unittest",
    )
    spec = parse_system_yaml(text)
    report = validate_system(spec)
    assert report.valid, report.issues
    assert all(a.secrets[0].env_var == "ANTHROPIC_API_KEY" for a in spec.agents)
    assert spec.eval_contract.verify_command == "python3 -m unittest"
    assert text.startswith("# yaml-language-server: $schema=")


def test_committed_schema_is_current() -> None:
    committed = json.loads((ROOT / "schemas" / "system.schema.json").read_text(encoding="utf-8"))
    assert committed == system_json_schema(), (
        "Regenerate: agent-forge system schema --output schemas/system.schema.json"
    )


def test_examples_point_at_the_schema() -> None:
    for example in (ROOT / "examples" / "systems").glob("*.yaml"):
        assert "yaml-language-server: $schema=" in example.read_text(encoding="utf-8"), example


def test_schema_command_prints_json() -> None:
    result = CliRunner().invoke(main, ["system", "schema"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert "agents" in data["properties"]
    assert data["$schema"].endswith("2020-12/schema")


def test_init_writes_a_valid_file_and_refuses_to_overwrite(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / "sys" / "system.yaml"
    first = runner.invoke(main, ["system", "init", str(target), "--template", "pipeline"])
    assert first.exit_code == 0, first.output
    assert "Wrote" in first.output
    validated = runner.invoke(main, ["system", "validate", str(target)])
    assert validated.exit_code == 0, validated.output
    again = runner.invoke(main, ["system", "init", str(target)])
    assert again.exit_code == 1
    assert "--force" in again.output
    forced = runner.invoke(main, ["system", "init", str(target), "--force", "--name", "My App!"])
    assert forced.exit_code == 0
    assert "name: my-app" in target.read_text(encoding="utf-8")


def test_validation_errors_name_the_field(tmp_path: Path) -> None:
    spec = tmp_path / "bad.yaml"
    spec.write_text(
        "api_version: agent-forge.io/v1alpha1\nkind: AgentSystem\nmetadata:\n  name: x\n"
        "entry_agent: a\nagents:\n  - id: a\n    role: worker\n    modle: {}\n",
        encoding="utf-8",
    )
    result = CliRunner().invoke(main, ["system", "validate", str(spec)])
    assert result.exit_code == 1
    assert "agents.0.modle: unknown field" in result.output


def test_init_takes_a_provider_and_model(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / "system.yaml"
    args = ["system", "init", str(target), "--template", "pipeline"]
    result = runner.invoke(main, [*args, "--provider", "anthropic", "--model", "claude-haiku-5-5"])
    assert result.exit_code == 0, result.output
    spec = parse_system_yaml(target.read_text(encoding="utf-8"))
    assert {(a.model.provider, a.model.model) for a in spec.agents} == {
        ("anthropic", "claude-haiku-5-5")
    }
    assert {a.secrets[0].env_var for a in spec.agents} == {"ANTHROPIC_API_KEY"}


def test_init_uses_the_providers_default_model(tmp_path: Path) -> None:
    from agent_forge.config import load_config

    target = tmp_path / "system.yaml"
    result = CliRunner().invoke(main, ["system", "init", str(target), "--provider", "openai"])
    assert result.exit_code == 0, result.output
    spec = parse_system_yaml(target.read_text(encoding="utf-8"))
    assert spec.agents[0].model.model == load_config().providers["openai"].default_model


def test_init_refuses_an_unknown_provider(tmp_path: Path) -> None:
    target = tmp_path / "system.yaml"
    result = CliRunner().invoke(main, ["system", "init", str(target), "--provider", "nope"])
    assert result.exit_code == 1
    assert "Unknown provider" in result.output
    assert not target.exists()
