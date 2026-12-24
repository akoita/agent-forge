"""What an invited person may ask of a session over ACP (RFC-018, #875).

The rules are in :mod:`agent_forge.people`. This module names the action each
method needs and applies the answer on one connection.
"""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from agent_forge.acp.protocol import make_error
from agent_forge.acp.server_state import _ServerState
from agent_forge.people import Person, Revoked, authorize

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


#: JSON-RPC error for a request the caller's role does not allow.
FORBIDDEN_ERROR = -32003

_CANCELLED: dict[str, Any] = {"outcome": {"outcome": "cancelled"}}


class PeopleMixin(_ServerState):
    """Know who a connection acts for, and refuse what their role does not allow."""

    _person_lookup: Callable[[], Person | None] | None = None
    _viewer_can_stop: Callable[[], bool] | None = None
    _guest_roots: Callable[[], list[Path]] | None = None
    _on_removed: Callable[[], Awaitable[None]] | None = None
    _removal: asyncio.Task[None] | None = None
    _acted_as: str = ""
    #: The action each method needs; a method missing here needs ``admin``.
    _method_actions: ClassVar[dict[str, str]] = {}

    def act_as(
        self,
        lookup: Callable[[], Person | None],
        *,
        viewer_can_stop: Callable[[], bool] | None = None,
        roots: Callable[[], list[Path]] | None = None,
        on_removed: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """Make this connection act for the person *lookup* returns.

        Args:
            lookup: Returns the person as they are now, ``None`` for the owner,
                and raises :class:`~agent_forge.people.Revoked` once they are
                no longer let in.
            viewer_can_stop: The owner's choice on whether a viewer may stop a turn.
            roots: The folders an invited person may open sessions of.
            on_removed: Closes the connection once its person is no longer let in.
        """
        self._person_lookup = lookup
        self._viewer_can_stop = viewer_can_stop
        self._guest_roots = roots
        self._on_removed = on_removed

    def _is_guest(self) -> bool:
        """Return True when this connection acts for an invited or a removed person."""
        try:
            return self._person() is not None
        except Revoked:
            return True

    def _guest_may_open(self, folder: str) -> bool:
        """Return True when an invited person may open a session that works in *folder*."""
        if not folder or self._guest_roots is None:
            return False
        try:
            target = Path(folder).resolve()
            roots = [Path(root).resolve() for root in self._guest_roots()]
        except OSError:
            return False
        return any(target == root or root in target.parents for root in roots)

    def _session_folder(self, session_id: str) -> str:
        """Return the folder session *session_id* works in, ``""`` when unknown."""
        session = self._sessions.get(session_id)
        if session is not None:
            return session.cwd
        with contextlib.suppress(Exception):
            return str(self._session_store.load(session_id).repo_path or "")
        return ""

    async def _outside_guest_reach(self, req_id: int | str | None, params: dict[str, Any]) -> bool:
        """Refuse an invited person a session outside the open projects; True when refused."""
        session_id = str(params.get("sessionId", "") or "").strip()
        if not session_id or not self._is_guest():
            return False
        if self._guest_may_open(self._session_folder(session_id)):
            return False
        if req_id is not None:
            await self._send_direct(
                make_error(
                    req_id,
                    FORBIDDEN_ERROR,
                    "This chat is not in a project that is shared with you.",
                    {"reason": "forbidden", "action": "view", "role": self._identity()["role"]},
                )
            )
        return True

    async def _send_followed(self, message: dict[str, Any]) -> None:
        """Send a followed session's event, unless this connection's person was removed."""
        try:
            person = self._person()
        except Revoked:
            if self._removal is None:
                self._removal = asyncio.create_task(self._leave_removed())
            return
        if person is not None:
            self._acted_as = person.id
        await self._send_direct(message)

    async def _leave_removed(self) -> None:
        """Stop the turns a removed person started and close their connection."""
        for session in list(self._sessions.values()):
            task = session.active_run_task
            mine = bool(self._acted_as) and session.turn_person == self._acted_as
            if mine and task is not None and not task.done():
                await self._handle_session_cancel({"sessionId": session.session_id})
        if self._on_removed is not None:
            with contextlib.suppress(Exception):
                await self._on_removed()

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
        if not isinstance(outcome, dict) or outcome.get("outcome") != "selected":
            return msg
        option = str(outcome.get("optionId", "")).strip()
        if option == "allow_once" and outcome.get("optionId") == option:
            return msg
        if not option.startswith("allow"):
            return msg
        # Whatever the spelling, an approval by an invited person counts once.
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
