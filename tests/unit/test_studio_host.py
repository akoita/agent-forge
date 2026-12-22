"""`agent-forge studio --ready-json`: Studio run by a host program (ADR-057)."""

from __future__ import annotations

import json
import os
import select
import subprocess
import sys
from typing import TYPE_CHECKING

import httpx
import pytest
from click.testing import CliRunner

from agent_forge.cli import main

if TYPE_CHECKING:
    from pathlib import Path


def test_reports_its_address_and_stops_when_stdin_closes(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>", encoding="utf-8")
    browsers = tmp_path / "browsers.json"
    env = {k: v for k, v in os.environ.items() if k != "AGENT_FORGE_ACP_TOKEN"}
    command = [sys.executable, "-m", "agent_forge.cli", "studio", "--ready-json", "--port", "0"]
    proc = subprocess.Popen(  # noqa: S603 — fixed argv
        [*command, "--no-rebuild-ui", "--studio-dist", str(dist)],
        cwd=tmp_path,
        env={**env, "HOME": str(tmp_path), "AGENT_FORGE_STUDIO_BROWSERS_FILE": str(browsers)},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None
    try:
        assert select.select([proc.stdout], [], [], 30)[0], "no ready line"
        ready = json.loads(proc.stdout.readline())
        assert ready["event"] == "agent-forge-studio-ready"
        url, token = ready["connect_url"].split("/#token=")
        assert url == ready["url"]
        login = httpx.post(
            f"{url}/auth/session",
            headers={"Authorization": f"Bearer {token}", "Origin": url},
            timeout=20,
        )
        assert login.status_code == 200
        # The host signs in at each start, so no lasting cookie is given out.
        assert len(login.headers.get_list("set-cookie")) == 1
        assert not browsers.exists()

        proc.stdin.close()
        assert proc.wait(timeout=20) == 0
    finally:
        proc.kill()
        proc.wait()
        proc.stdout.close()


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--ready-json", "--host", "0.0.0.0"], "loopback"),  # noqa: S104 — refused
        (["--port", "0"], "--ready-json"),
    ],
)
def test_refuses_unsafe_or_unreported_addresses(args: list[str], message: str) -> None:
    result = CliRunner().invoke(main, ["studio", "--no-open", *args])
    assert result.exit_code == 2
    assert message in result.output
