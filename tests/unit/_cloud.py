"""Skip marker for core tests that also exercise the optional ``agent-forge-cloud`` package."""

from __future__ import annotations

import importlib.util

import pytest

requires_cloud = pytest.mark.skipif(
    importlib.util.find_spec("agent_forge_cloud") is None,
    reason="needs the agent-forge-cloud package (pip install -e packages/agent-forge-cloud)",
)
