"""The self-hosting smoke script and the container setup it runs."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]


def _module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "self_host_smoke", ROOT / "scripts" / "self_host_smoke.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_guide_becomes_a_runnable_script(tmp_path: Path) -> None:
    smoke = _module()
    script = smoke.build_script(smoke.guide_blocks(smoke.GUIDE.read_text()), tmp_path)

    assert f"git clone -q {tmp_path} agent-forge && cd agent-forge" in script
    assert "your-key" not in script
    for step in (
        "scripts/self-host.sh",
        "agent-forge submit --repo /tmp/buggy-app --apply",
        "$API/v1/sources",
        "completed|failed|cancelled",
        "git apply",
    ):
        assert step in script
    assert script.count("! git diff --quiet") == 2
    subprocess.run(["bash", "-n"], input=script, text=True, check=True)  # noqa: S607


def test_the_service_is_closed_to_the_network_and_shares_its_paths() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    service = compose["services"]["agent-forge-service"]

    # With the host's network, this address is what keeps others out.
    assert service["network_mode"] == "host"
    assert service["environment"]["AGENT_FORGE_SERVICE_HOST"] == "127.0.0.1"
    assert service["environment"]["AGENT_FORGE_SERVICE_AUTH_ENABLED"] == "true"
    # Sandboxes are made by the host's Docker, so they mount the host's paths.
    data = next(v for v in service["volumes"] if isinstance(v, dict))
    assert data["source"].startswith("${AGENT_FORGE_DATA_DIR:-")
    assert data["target"] == data["source"]
    # Started without its setup script, it stops instead of making a folder.
    assert data["bind"] == {"create_host_path": False}
    for name in ("HOME", "TMPDIR", "AGENT_FORGE_SERVICE_ROOT_DIR"):
        assert service["environment"][name].startswith("${AGENT_FORGE_DATA_DIR}/")
