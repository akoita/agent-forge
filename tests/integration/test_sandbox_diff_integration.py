"""The differential harness on real bubblewrap sandboxes (#879)."""

from __future__ import annotations

import platform
import shutil

import pytest

from agent_forge.eval import sandbox_diff as d
from agent_forge.sandbox.bwrap import BwrapSandbox

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _require_bwrap() -> None:
    if platform.system() != "Linux" or shutil.which("bwrap") is None:
        pytest.skip("bubblewrap is not available")


class _PlantedBwrap(BwrapSandbox):
    """bubblewrap with one deliberate difference: an extra environment variable."""

    def _build_env_vars(self, *, setup: bool = False) -> dict[str, str]:
        env = super()._build_env_vars(setup=setup)
        env["AF_PLANTED"] = "1"
        return env


@pytest.mark.asyncio
async def test_bwrap_against_itself_is_clean() -> None:
    report = await d.run_diff(("bwrap", BwrapSandbox), ("bwrap", BwrapSandbox), generated=10)
    assert report.errors == []
    assert report.differences == [], d.render_markdown(report)
    assert report.probes > 50


@pytest.mark.asyncio
async def test_planted_difference_is_caught() -> None:
    probes = [p for p in d.static_probes() if p.id in {"I05", "M04"}]
    report = await d.run_diff(("bwrap", BwrapSandbox), ("planted", _PlantedBwrap), probes=probes)
    assert [diff.probe for diff in report.differences] == ["I05"]
