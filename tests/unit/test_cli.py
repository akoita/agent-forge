"""Unit tests for the CLI (mocked, no API key needed)."""

from __future__ import annotations

import inspect
import json
import os
import sys
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from agent_forge.cli import main

if TYPE_CHECKING:
    from pathlib import Path


def _runner() -> CliRunner:
    return CliRunner()


class TestRunCommand:
    """Tests for the `run` command."""

    def test_run_missing_api_key(self) -> None:
        """Run exits with error when API key is not set."""
        runner = _runner()
        env = {k: v for k, v in __import__("os").environ.items() if not k.endswith("_API_KEY")}
        result = runner.invoke(
            main,
            ["run", "--task", "Fix a bug", "--repo", "/tmp/fake-repo"],
            env=env,
        )
        assert result.exit_code != 0
        assert "Missing API key" in result.output

    def test_run_unknown_provider(self) -> None:
        """Run exits with error for unknown provider."""
        runner = _runner()
        result = runner.invoke(
            main,
            [
                "run",
                "--task",
                "Fix a bug",
                "--repo",
                "/tmp/fake-repo",
                "--provider",
                "nonexistent",
            ],
        )
        assert result.exit_code != 0
        assert "Unknown provider" in result.output

    def test_run_json_output_and_report_file(self, tmp_path: Path) -> None:
        """Run can emit a machine-readable result payload."""
        from datetime import UTC, datetime

        from agent_forge.agent.models import AgentConfig, AgentRun, RunState

        async def fake_run(
            task: str,
            repo: str,
            cfg: object,
            provider_name: str,
            api_key: str,
            **kwargs: object,
        ) -> AgentRun:
            run = AgentRun(task=task, repo_path=repo, config=AgentConfig())
            run.state = RunState.COMPLETED
            run.iterations = 2
            run.completed_at = datetime.now(UTC)
            return run

        runner = _runner()
        env = dict(os.environ)
        env["GEMINI_API_KEY"] = "test-key"
        report_file = tmp_path / "report.json"
        with (
            patch("agent_forge.cli.runs._run_agent", side_effect=fake_run),
            patch("agent_forge.cli.run_support.USER_CONFIG_DIR", tmp_path),
        ):
            result = runner.invoke(
                main,
                [
                    "run",
                    "--task",
                    "Fix a bug",
                    "--repo",
                    "/tmp/fake-repo",
                    "--output-format",
                    "json",
                    "--report-file",
                    str(report_file),
                ],
                env=env,
            )

        assert result.exit_code == 0
        payload = json.loads(result.output)
        assert payload["schema_version"] == "agent-forge-run-result-v1"
        assert payload["state"] == "completed"
        assert payload["artifacts"]["summary_json"].endswith("/summary.json")

        file_payload = json.loads(report_file.read_text())
        assert file_payload["run_id"] == payload["run_id"]
        assert file_payload["task"] == "Fix a bug"

    def test_run_json_output_rejected_for_queue_mode(self) -> None:
        """Queue mode should fail clearly until machine output is supported there."""
        runner = _runner()
        env = dict(os.environ)
        env["GEMINI_API_KEY"] = "test-key"
        result = runner.invoke(
            main,
            [
                "run",
                "--task",
                "Fix a bug",
                "--repo",
                "/tmp/fake-repo",
                "--queue",
                "memory",
                "--output-format",
                "json",
            ],
            env=env,
        )
        assert result.exit_code != 0
        assert "not supported in queue mode yet" in result.output

    def test_run_sandbox_flags_override_config(self) -> None:
        """CLI sandbox flags should reach load_config as sandbox overrides."""
        runner = _runner()
        env = dict(os.environ)
        env["GEMINI_API_KEY"] = "test-key"
        fake_cfg = MagicMock()
        fake_cfg.agent.default_provider = "gemini"
        fake_cfg.providers = {"gemini": MagicMock(api_key_env="GEMINI_API_KEY")}

        with (
            patch("agent_forge.cli.runs.load_config", return_value=fake_cfg) as mock_load_config,
            patch(
                "agent_forge.cli.runs._run_agent", **{"return_value.state.value": "completed"}
            ) as mock_run_agent,
            patch("agent_forge.cli.runs._emit_run_output") as mock_emit,
        ):
            result = runner.invoke(
                main,
                [
                    "run",
                    "--task",
                    "Fix a bug",
                    "--repo",
                    "/tmp/fake-repo",
                    "--sandbox-image",
                    "agent-forge-sandbox:node",
                    "--sandbox-backend",
                    "bwrap",
                    "--network",
                    "--command-timeout",
                    "480",
                ],
                env=env,
            )

        assert result.exit_code == 0
        mock_load_config.assert_called_once_with(
            cli_overrides={
                "sandbox.image": "agent-forge-sandbox:node",
                "sandbox.backend": "bwrap",
                "sandbox.network_enabled": True,
                "sandbox.timeout_seconds": 480,
            }
        )
        mock_run_agent.assert_called_once()
        mock_emit.assert_called_once()


class TestStatusCommand:
    """Tests for the `status` command."""

    def test_status_nonexistent_run(self) -> None:
        """Status exits with error for unknown run ID."""
        runner = _runner()
        result = runner.invoke(main, ["status", "nonexistent-run-id"])
        assert result.exit_code != 0
        assert "not found" in result.output

    def test_status_existing_run(self, tmp_path: Path) -> None:
        """Status displays info for a persisted run."""
        from datetime import UTC, datetime

        from agent_forge.agent.models import AgentConfig, AgentRun, RunState
        from agent_forge.agent.persistence import save_run

        run = AgentRun(task="Test task", repo_path="/tmp/repo", config=AgentConfig())
        run.state = RunState.COMPLETED
        run.iterations = 5
        run.completed_at = datetime.now(UTC)
        save_run(run, base_dir=tmp_path)

        runner = _runner()
        with patch("agent_forge.agent.persistence._default_runs_dir", return_value=tmp_path):
            result = runner.invoke(main, ["status", run.id])

        assert result.exit_code == 0

    def test_status_existing_run_json(self, tmp_path: Path) -> None:
        """Status can emit a machine-readable result payload."""
        from datetime import UTC, datetime

        from agent_forge.agent.models import AgentConfig, AgentRun, RunState
        from agent_forge.agent.persistence import save_run

        run = AgentRun(task="Test task", repo_path="/tmp/repo", config=AgentConfig())
        run.state = RunState.COMPLETED
        run.iterations = 5
        run.completed_at = datetime.now(UTC)
        save_run(run, base_dir=tmp_path)

        runner = _runner()
        with (
            patch("agent_forge.agent.persistence._default_runs_dir", return_value=tmp_path),
            patch("agent_forge.cli.run_support.USER_CONFIG_DIR", tmp_path.parent),
        ):
            result = runner.invoke(main, ["status", run.id, "--output-format", "json"])

        assert result.exit_code == 0
        payload = json.loads(result.output)
        assert payload["schema_version"] == "agent-forge-run-result-v1"
        assert payload["run_id"] == run.id
        assert payload["state"] == "completed"


class TestListCommand:
    """Tests for the `list` command."""

    def test_list_empty(self, tmp_path: Path) -> None:
        """List with no runs shows empty message."""
        runner = _runner()
        with patch("agent_forge.cli.runs.USER_CONFIG_DIR", tmp_path):
            result = runner.invoke(main, ["list"])
        assert result.exit_code == 0
        assert "No runs" in result.output

    def test_list_with_runs(self, tmp_path: Path) -> None:
        """List shows runs from the runs directory."""
        from datetime import UTC, datetime

        from agent_forge.agent.models import AgentConfig, AgentRun, RunState
        from agent_forge.agent.persistence import save_run

        run = AgentRun(task="Fix the login bug", repo_path="/tmp/repo", config=AgentConfig())
        run.state = RunState.COMPLETED
        run.iterations = 3
        run.completed_at = datetime.now(UTC)
        save_run(run, base_dir=tmp_path / "runs")

        runner = _runner()
        with patch("agent_forge.cli.runs.USER_CONFIG_DIR", tmp_path):
            result = runner.invoke(main, ["list"])

        assert result.exit_code == 0
        assert "login" in result.output

    def test_list_orders_newest_first_by_creation_time(self, tmp_path: Path) -> None:
        """Newest runs come first even when their IDs sort lower than older ones."""
        from datetime import UTC, datetime, timedelta

        from agent_forge.agent.models import AgentConfig, AgentRun
        from agent_forge.agent.persistence import save_run

        now = datetime.now(UTC)
        older = AgentRun(task="older task", repo_path="/tmp/repo", config=AgentConfig())
        older.id = "ffff-older"
        older.created_at = now - timedelta(days=1)
        newer = AgentRun(task="newer task", repo_path="/tmp/repo", config=AgentConfig())
        newer.id = "0000-newer"
        newer.created_at = now
        for run in (older, newer):
            save_run(run, base_dir=tmp_path / "runs")

        with patch("agent_forge.cli.runs.USER_CONFIG_DIR", tmp_path):
            result = _runner().invoke(main, ["list"])

        assert result.exit_code == 0
        assert result.output.index("newer task") < result.output.index("older task")


class TestResumeConfig:
    """Resume must reuse the endpoint the run started with."""

    def test_saved_base_url_is_restored(self) -> None:
        from agent_forge.agent.models import AgentConfig
        from agent_forge.cli import _config_for_resume

        agent_cfg = AgentConfig(
            provider="openai-compatible", model="local", base_url="http://127.0.0.1:9/v1"
        )
        cfg = _config_for_resume(agent_cfg)
        assert cfg.providers["openai-compatible"].base_url == "http://127.0.0.1:9/v1"

    def test_agent_config_records_cli_base_url(self) -> None:
        from agent_forge.cli import _provider_base_url
        from agent_forge.config import load_config

        cfg = load_config()
        cfg.providers["openai-compatible"].base_url = " http://127.0.0.1:9/v1 "
        assert _provider_base_url(cfg, "openai-compatible") == "http://127.0.0.1:9/v1"
        cfg.providers["openai-compatible"].base_url = ""
        assert _provider_base_url(cfg, "openai-compatible") is None


class TestConfigCommand:
    """Tests for the `config` command."""

    def test_config_shows_json(self) -> None:
        """Config outputs resolved configuration."""
        runner = _runner()
        result = runner.invoke(main, ["config"])
        assert result.exit_code == 0
        assert "agent" in result.output

    def test_config_valid_structure(self) -> None:
        """Config output contains expected sections."""
        runner = _runner()
        result = runner.invoke(main, ["config"])
        assert result.exit_code == 0
        assert "max_iterations" in result.output


class TestMainGroup:
    """Tests for the CLI group itself."""

    def test_help(self) -> None:
        runner = _runner()
        result = runner.invoke(main, ["--help"])
        assert result.exit_code == 0
        assert "Agent Forge" in result.output

    def test_version(self) -> None:
        runner = _runner()
        result = runner.invoke(main, ["--version"])
        assert result.exit_code == 0


@pytest.mark.parametrize("state", ["completed", "failed"])
def test_run_json_stdout_contains_only_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """Keep runtime diagnostics separate from the machine-readable result."""
    from agent_forge.agent.models import AgentConfig, AgentRun, RunState

    async def noisy_run(*args: object, **kwargs: object) -> AgentRun:
        print("runtime log")
        print("run summary", file=sys.stderr)
        return AgentRun("Check a fixture", str(tmp_path), AgentConfig(), state=RunState(state))

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    runner_options = (
        {"mix_stderr": False} if "mix_stderr" in inspect.signature(CliRunner).parameters else {}
    )
    report = tmp_path / "run.json"
    with patch("agent_forge.cli.runs._run_agent", side_effect=noisy_run):
        result = CliRunner(**runner_options).invoke(
            main,
            [
                "run",
                "--task",
                "Check a fixture",
                "--repo",
                str(tmp_path),
                "--output-format",
                "json",
                "--report-file",
                str(report),
            ],
        )

    assert result.exit_code == (0 if state == "completed" else 1)
    payload = json.loads(result.stdout)
    assert payload == json.loads(report.read_text())
    assert payload["state"] == state
    assert result.stderr.splitlines() == ["runtime log", "run summary"]


class TestFirstRunPolish:
    """Small first-run UX behaviours found in the service walkthrough (#310)."""

    def test_models_list_shows_profiles_and_key_status(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "GEMINI_API_KEY"}
        result = _runner().invoke(main, ["models", "list"], env=env)
        assert result.exit_code == 0
        assert "gemini-4-hydrogen" in result.output
        assert "GEMINI_API_KEY" in result.output

    def test_super_tickets_need_attention(self) -> None:
        from agent_forge.cli import _super_tickets_need_attention

        assert _super_tickets_need_attention([{"state": "blocked_on_human"}])
        assert _super_tickets_need_attention([{"state": "failed"}])
        assert not _super_tickets_need_attention([{"state": "integrated"}])

    def test_session_list_hides_empty_sessions_unless_all(self, tmp_path: Path) -> None:
        from agent_forge.agent.session import DevSession, SessionStore

        store = SessionStore(base_dir=tmp_path)
        store.save(DevSession(id="sess-empty", repo_path=str(tmp_path)))
        default = _runner().invoke(main, ["session", "list", "--sessions-dir", str(tmp_path)])
        assert "sess-empty" not in default.output
        assert "--all" in default.output
        shown = _runner().invoke(
            main, ["session", "list", "--sessions-dir", str(tmp_path), "--all"]
        )
        assert "sess-empty" in shown.output


def test_missing_docker_image_is_detected() -> None:
    from docker.errors import ImageNotFound

    from agent_forge.sandbox.docker import _is_missing_image_error

    assert _is_missing_image_error(ImageNotFound("gone"))
    assert _is_missing_image_error(RuntimeError("pull access denied for agent-forge-sandbox"))
    assert not _is_missing_image_error(RuntimeError("daemon not reachable"))


class TestOptionalPackageCommands:
    """Commands of an optional package explain how to get it when it is missing (ADR-048)."""

    def test_missing_cloud_command_explains_install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import agent_forge.cli as cli

        monkeypatch.setattr(cli, "_plugin_commands", dict)
        result = _runner().invoke(main, ["serve", "--port", "1"])
        assert result.exit_code == 1
        assert "pip install -e packages/agent-forge-cloud" in result.output
        listing = _runner().invoke(main, ["--help"])
        assert "deploy" in listing.output
        assert "agent-forge-cloud" in listing.output

    def test_installed_package_registers_commands(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import click

        import agent_forge.cli as cli

        @click.command("hello")
        def hello() -> None:
            click.echo("hi from a package")

        import types

        module = types.ModuleType("af_test_cli_plugin")
        module.hello = hello  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "af_test_cli_plugin", module)
        monkeypatch.setattr(cli, "_plugin_commands", lambda: {"hello": "af_test_cli_plugin:hello"})
        result = _runner().invoke(main, ["hello"])
        assert result.output.strip() == "hi from a package"
