"""The cloud package's commands, registered through the core CLI's entry points (ADR-048)."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import patch

from click.testing import CliRunner

from agent_forge.cli import main

if TYPE_CHECKING:
    from pathlib import Path


def _runner() -> CliRunner:
    return CliRunner()


class TestServeCommand:
    """Tests for the hosted service entrypoint."""

    def test_serve_invokes_uvicorn(self) -> None:
        runner = _runner()
        with patch("uvicorn.run") as uvicorn_run:
            result = runner.invoke(main, ["serve", "--host", "127.0.0.1", "--port", "8123"])

        assert result.exit_code == 0
        uvicorn_run.assert_called_once()
        call = uvicorn_run.call_args
        assert call.kwargs["host"] == "127.0.0.1"
        assert call.kwargs["port"] == 8123

    def test_cloud_commands_are_listed(self) -> None:
        result = _runner().invoke(main, ["--help"])
        for name in ("deploy", "serve", "system"):
            assert name in result.output


class TestSystemRunLive:
    """`system run --live` runs real agents; an invalid spec still fails first."""

    def test_live_flag_with_invalid_spec_fails(self, tmp_path: Path) -> None:
        spec = tmp_path / "system.yaml"
        spec.write_text("name: x\n")
        result = _runner().invoke(
            main, ["system", "run", str(spec), "--goal", "g", "--repo", str(tmp_path), "--live"]
        )
        assert result.exit_code == 1
        assert "Invalid system spec" in result.output
