"""Tests of the optional ``agent-forge-cloud`` package (hosted service, system specs).

They are skipped when the package is not installed, so the core suite in
``tests/unit`` runs on a plain ``pip install agent-forge`` (ADR-048).
"""

from __future__ import annotations

import importlib.util

collect_ignore_glob = [] if importlib.util.find_spec("agent_forge_cloud") else ["test_*.py"]
