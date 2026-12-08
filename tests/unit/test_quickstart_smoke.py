"""The README quick-start smoke script reads the real README correctly."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _module():
    spec = importlib.util.spec_from_file_location(
        "quickstart_smoke", ROOT / "scripts" / "quickstart_smoke.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_readme_quick_start_becomes_a_runnable_script(tmp_path: Path) -> None:
    smoke = _module()
    blocks = smoke.quickstart_blocks((ROOT / "README.md").read_text())
    script = smoke.build_script(blocks, tmp_path)
    assert f"git clone -q {tmp_path} agent-forge" in script
    assert "_API_KEY=" not in script
    assert "agent-forge doctor" in script
    assert "agent-forge run --repo /tmp/buggy-app" in script
    assert '--verify-command "python3 -m unittest"' in script
    assert "--no-open --port" in script
