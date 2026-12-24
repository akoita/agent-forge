"""What an invited person may ask of a session over ACP (RFC-018, #875).

The rules are in :mod:`agent_forge.people`. This module names the action each
method needs and applies the answer on one connection.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

from agent_forge.acp.protocol import make_error
from agent_forge.acp.server_state import ALLOW_PATTERN_OPTION, _ServerState
from agent_forge.people import Person, Revoked, authorize

if TYPE_CHECKING:
    from collections.abc import Callable

#: JSON-RPC error for a request the caller's role does not allow.
FORBIDDEN_ERROR = -32003

_CANCELLED: dict[str, Any] = {"outcome": {"outcome": "cancelled"}}


class PeopleMixin(_ServerState):
    """Know who a connection acts for, and refuse what their role does not allow."""

    _person_lookup: Callable[[], Person | None] | None = None
    _viewer_can_stop: Callable[[], bool] | None = None
    #: The action each method needs; a method missing here needs ``admin``.
    _method_actions: ClassVar[dict[str, str]] = {}

    def act_as(
        self,
        lookup: Callable[[], Person | None],
        *,
        viewer_can_stop: Callable[[], bool] | None = None,
    ) -> None:
        """Make this connection act for the person *lookup* returns.

        Args:
            lookup: Returns the person as they are now, ``None`` for the owner,
                and raises :class:`~agent_forge.people.Revoked` once they are
                no longer let in.
            viewer_can_stop: The owner's choice on whether a viewer may stop a turn.
        """
        self._person_lookup = lookup
        self._viewer_can_stop = viewer_can_stop

    def _person(self) -> Person | None:
        """Return who this connection acts for now; ``None`` is the owner."""
        return self._person_lookup() if self._person_lookup is not None else None

    def _allows(self, action: str) -> bool:
        """Return True when this connection's person may do *action* now."""
        try:
            person = self._person()
        except Revoked:
            return False
        if person is None:
            return True
        can_stop = self._viewer_can_stop() if self._viewer_can_stop is not None else True
        return authorize(person, action, viewer_can_stop=can_stop)

    def _identity(self) -> dict[str, str]:
        """Who to show the others: a name and a role."""
        try:
            person = self._person()
        except Revoked:
            return {"name": "", "role": "removed"}
        if person is None:
            return {"name": str(self._client_info.get("name") or ""), "role": "owner"}
        return {"name": person.name, "role": person.role}

    async def _refused(self, method: str, req_id: int | str | None) -> bool:
        """Answer a request this connection's person may not make; True when refused."""
        action = self._method_actions.get(method, "admin")
        if self._allows(action):
            return False
        if req_id is not None:
            role = self._identity()["role"]
            await self._send_direct(
                make_error(
                    req_id,
                    FORBIDDEN_ERROR,
                    f"Your role ({role}) does not allow this.",
                    {"reason": "forbidden", "action": action, "role": role},
                )
            )
        return True

    def _checked_answer(self, msg: dict[str, Any]) -> dict[str, Any]:
        """Return a client's answer as this connection's person may give it.

        Someone who may not drive answers nothing. Only the owner may allow
        something for the rest of the session.
        """
        try:
            person = self._person()
        except Revoked:
            person = Person(id="", name="", role="")
        if person is None or "result" not in msg:
            return msg
        if not self._allows("drive"):
            return {"id": msg.get("id"), "result": dict(_CANCELLED)}
        result = msg.get("result")
        if not isinstance(result, dict):
            return msg
        outcome = result.get("outcome")
        if isinstance(outcome, dict) and outcome.get("optionId") in (
            "allow_always",
            ALLOW_PATTERN_OPTION,
        ):
            once = {key: value for key, value in outcome.items() if key != "_meta"}
            meta = outcome.get("_meta")
            extension = meta.get("agentForge") if isinstance(meta, dict) else None
            if isinstance(extension, dict) and "digest" in extension:
                # Keep what names the action; drop the rest, such as a command pattern.
                once["_meta"] = {"agentForge": {"digest": extension["digest"]}}
            return {**msg, "result": {**result, "outcome": {**once, "optionId": "allow_once"}}}
        return msg

    def _options_for_me(self, params: dict[str, Any]) -> dict[str, Any]:
        """Return a permission request without the choices only the owner has."""
        options = params.get("options")
        if self._allows("admin") or not isinstance(options, list):
            return params
        kept = [o for o in options if not (isinstance(o, dict) and o.get("kind") == "allow_always")]
        return {**params, "options": kept}
