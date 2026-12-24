"""How the ACP server saves and sends session names; the naming itself is in the agent core."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

from agent_forge.acp.protocol import make_notification
from agent_forge.acp.server_state import ACPSession, _ServerState
from agent_forge.agent.session_title import SessionTitler, title_from_prompt

if TYPE_CHECKING:
    from agent_forge.agent.models import AgentConfig
    from agent_forge.agent.session import DevSession
    from agent_forge.config import ForgeConfig


class SessionNamingMixin(_ServerState):
    """Name sessions beside their turns and tell the client with ``session_info_update``."""

    _titler: SessionTitler

    async def _save_starting_turn(self, session: ACPSession, prompt_text: str) -> None:
        """Save a session as its turn starts, a new one under its prompt's first line."""
        dev = session.dev_session
        titled = dev is not None and title_from_prompt(dev, prompt_text)
        with contextlib.suppress(Exception):
            self._persist_acp_session(session)
        if dev is not None and titled:
            await self._send_title(dev)

    def _name_session(
        self,
        session: ACPSession,
        cfg: ForgeConfig,
        agent_cfg: AgentConfig,
        prompt_text: str | None = None,
    ) -> None:
        """Ask for a short name beside the turn; the offline tour calls no model."""
        if session.dev_session is not None and not session.turn_dry_run:
            self._titler.start(
                session.dev_session, cfg, agent_cfg.provider, agent_cfg.model, prompt_text
            )

    async def _session_named(self, dev: DevSession) -> None:
        live = self._sessions.get(dev.id)
        # A session deleted meanwhile is not saved again.
        if live is not None and live.dev_session is dev:
            self._persist_acp_session(live)
            await self._send_title(dev)

    async def _send_title(self, dev: DevSession) -> None:
        update = {"sessionUpdate": "session_info_update", "title": dev.title}
        await self._send_json(
            make_notification("session/update", {"sessionId": dev.id, "update": update})
        )
