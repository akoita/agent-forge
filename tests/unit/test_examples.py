"""Every app example runs end to end with a scripted model (#577).

The examples in ``examples/apps`` take ``--scripted`` to replace the model
with ``agent_forge.testing``, so CI exercises them without keys.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

APPS = Path(__file__).resolve().parents[2] / "examples" / "apps"

#: Example -> a line its scripted run must print.
EXPECTED = {
    "agent_team.py": "decision: action='no_charge'",
    "function_tools.py": "refunds issued: [('A-1001', 39.0)]",
    "extract_invoice.py": "total 59.50 EUR (items add up to 59.50)",
    "stream_console.py": "state: completed, verified: True",
    "chat_session.py": "turns: 2",
    "approve_later.py": "refund issued: A-1002 $240.00\nstate: completed",
    "web_endpoint.py": "POST /triage -> {'title': 'Crash on photo upload'",
}


def test_every_example_is_covered() -> None:
    assert {p.name for p in APPS.glob("*.py")} == set(EXPECTED)


@pytest.mark.parametrize("example", sorted(EXPECTED))
def test_example_runs_scripted(example: str, tmp_path: Path) -> None:
    if example == "web_endpoint.py" and importlib.util.find_spec("fastapi") is None:
        pytest.skip("FastAPI is not installed (service extra)")
    env = {k: v for k, v in os.environ.items() if not k.endswith(("_API_KEY", "_KEY"))}
    env.update(
        HOME=str(tmp_path),
        AGENT_FORGE_SKILLS_ENABLED="false",
        AGENT_FORGE_LOGGING_LEVEL="WARNING",
    )
    proc = subprocess.run(  # noqa: S603
        [sys.executable, str(APPS / example), "--scripted"],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=env,
        timeout=180,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr[-3000:]
    assert EXPECTED[example] in proc.stdout, proc.stdout[-2000:]
