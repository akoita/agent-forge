"""Studio's Effort picker sets the run's reasoning effort (#504)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_forge.acp.server import ACPServer
from agent_forge.agent.session import SessionStore
from agent_forge.config import ForgeConfig

if TYPE_CHECKING:
    from pathlib import Path


def _server(tmp_path: Path, cfg: ForgeConfig | None = None) -> ACPServer:
    return ACPServer(
        config=cfg or ForgeConfig(), session_store=SessionStore(base_dir=tmp_path / "sessions")
    )


def _effort_option(server: ACPServer, session) -> dict:
    options = server._session_modes_and_config(session)["configOptions"]
    return next(o for o in options if o["id"] == "effort")


def test_effort_option_is_offered_with_default_selected(tmp_path: Path) -> None:
    server = _server(tmp_path)
    session = server._create_acp_session(session_id="s1", cwd=str(tmp_path), mcp_servers={})
    option = _effort_option(server, session)
    assert option["category"] == "thought_level"
    assert option["currentValue"] == "default"
    assert [o["value"] for o in option["options"]] == ["default", "low", "medium", "high"]


def test_picking_effort_reaches_the_run_config_and_survives_restore(tmp_path: Path) -> None:
    server = _server(tmp_path)
    session = server._create_acp_session(session_id="s1", cwd=str(tmp_path), mcp_servers={})

    assert server._apply_config_change(session, "effort", "high") is None
    server._persist_acp_session(session)
    _, agent_cfg = server._build_session_config(session)
    assert agent_cfg.reasoning_effort == "high"
    assert _effort_option(server, session)["currentValue"] == "high"

    restored = _server(tmp_path)._restore_acp_session(
        session_id="s1", raw_cwd=str(tmp_path), incoming_mcp={}
    )
    assert restored is not None
    assert restored.reasoning_effort == "high"


def test_default_falls_back_to_configured_effort(tmp_path: Path) -> None:
    cfg = ForgeConfig()
    cfg.agent.reasoning_effort = "medium"
    server = _server(tmp_path, cfg)
    session = server._create_acp_session(session_id="s1", cwd=str(tmp_path), mcp_servers={})
    server._apply_config_change(session, "effort", "high")
    assert server._apply_config_change(session, "effort", "default") is None
    _, agent_cfg = server._build_session_config(session)
    assert agent_cfg.reasoning_effort == "medium"


def test_unknown_effort_is_rejected(tmp_path: Path) -> None:
    server = _server(tmp_path)
    session = server._create_acp_session(session_id="s1", cwd=str(tmp_path), mcp_servers={})
    assert server._apply_config_change(session, "effort", "turbo") == "Unsupported effort: 'turbo'"
