"""Super-Agent workers use every setting of their provider."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING, Any

from agent_forge.config import ForgeConfig, ProviderSettings
from agent_forge.orchestration import super_agent_runtime
from agent_forge.orchestration.super_agent import TicketLedger

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_workers_keep_api_mode_and_data_collection_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    created: list[dict[str, Any]] = []
    workers: list[dict[str, Any]] = []
    monkeypatch.setattr(
        super_agent_runtime, "create_provider", lambda _name, **kwargs: created.append(kwargs)
    )
    monkeypatch.setattr(
        super_agent_runtime, "SubagentTicketWorker", lambda **kwargs: workers.append(kwargs)
    )
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    cfg = ForgeConfig()
    cfg.agent.default_provider = "openrouter"
    cfg.providers["openrouter"] = ProviderSettings(
        api_key_env="OPENROUTER_API_KEY",
        base_url="https://gateway.example/v1",
        api_mode="responses",
        data_collection="deny",
        zdr=True,
    )
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)  # noqa: S603, S607
    super_agent_runtime.build_super_dispatcher(tmp_path, TicketLedger(tmp_path / "ledger"), cfg)
    workers[0]["llm_factory"]()

    assert created[0]["base_url"] == "https://gateway.example/v1"
    assert created[0]["api_mode"] == "responses"
    assert created[0]["data_collection"] == "deny"
    assert created[0]["zdr"] is True
