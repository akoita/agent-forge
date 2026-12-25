"""Put a shared session's approval to everyone who may answer it (RFC-018, #875).

Who may answer and when a request is settled is decided in
:mod:`agent_forge.shared_approvals`. This module delivers the request over ACP,
feeds the answers in and tells the clients when it is settled.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any

from agent_forge.acp.protocol import make_notification
from agent_forge.acp.server_state import _parse_permission_option, _ServerState
from agent_forge.agent.permission_levels import LEVEL_APPROVAL_MODE
from agent_forge.people import Revoked
from agent_forge.shared_approvals import (
    OWNER_ID,
    Answerer,
    ApprovalRound,
    action_digest,
    lowest_level,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_forge.acp.server_state import ACPSession
    from agent_forge.agent.approvals import ApprovalRequest

#: Tells the clients that hold an approval card that it is settled.
APPROVAL_NOTIFICATION = "_agentforge/session/approval"

_CANCELLED: dict[str, Any] = {"outcome": {"outcome": "cancelled"}}


def _echoed_digest(answer: dict[str, Any]) -> str | None:
    """Return the digest an answer repeats, or ``None`` when it carries none."""
    outcome = answer.get("outcome")
    meta = outcome.get("_meta") if isinstance(outcome, dict) else None
    extension = meta.get("agentForge") if isinstance(meta, dict) else None
    digest = extension.get("digest") if isinstance(extension, dict) else None
    return digest if isinstance(digest, str) else None


class SharedApprovalsMixin(_ServerState):
    """Route approvals to people, and run turns within the driver's ceiling."""

    _two_person: Callable[[], frozenset[str]] | None = None

    def require_two_people(self, categories: Callable[[], frozenset[str]]) -> None:
        """Set the owner's list of categories that need two different people."""
        self._two_person = categories

    def _answerer(self) -> Answerer | None:
        """Who this connection answers as; ``None`` when its person may not answer."""
        try:
            person = self._person()
        except Revoked:
            return None
        if person is None:
            return Answerer(OWNER_ID, self._identity()["name"], "owner")
        if not self._allows("drive"):
            return None
        return Answerer(person.id, person.name, person.role, person.ceiling)

    def _driver_ceiling(self, session: ACPSession) -> str | None:
        """The ceiling of whoever drives *session*; ``None`` for the owner."""
        driver = self._hub.driver(session.session_id)
        peer = self._hub.peer(session.session_id, driver) or self
        answerer = peer._answerer()
        # A driver who may no longer answer gets the most careful level.
        return answerer.ceiling if answerer is not None else "review"

    def _turn_ceilings(self, session: ACPSession) -> tuple[str | None, str | None]:
        """The ceilings a turn stays within: the driver's, and its sender's.

        The turn runs on the connection that sent the prompt, so ``self`` is the sender.
        """
        mine = self._answerer()
        return self._driver_ceiling(session), mine.ceiling if mine is not None else "review"

    def _turn_level(self, session: ACPSession) -> str:
        """The access level a turn runs at: the session's, within both ceilings."""
        return lowest_level(session.permission_level, *self._turn_ceilings(session))

    def _turn_mode(self, session: ACPSession) -> str:
        """The approval mode a turn runs with, within both ceilings."""
        mode = session.acting_approval_mode or self._approval_mode
        if mode != "auto" or self._turn_ceilings(session) == (None, None):
            return mode
        return LEVEL_APPROVAL_MODE[self._turn_level(session)]

    def _needs_two(self, category: str) -> bool:
        """Return True when the owner asks for two people on *category*."""
        return bool(self._two_person and category in self._two_person())

    def _report_approvals(self, session: ACPSession, meta: dict[str, Any]) -> None:
        """Move who answered each approval of the turn into its end metadata."""
        if session.approval_log:
            meta["approvals"] = list(session.approval_log)
            session.approval_log.clear()

    def _answerers(self, session: ACPSession) -> dict[SharedApprovalsMixin, Answerer]:
        """The connections in *session* whose person may answer, the driver first."""
        found: dict[SharedApprovalsMixin, Answerer] = {}
        participants = self._hub.participants(session.session_id)
        for participant in sorted(participants, key=lambda p: not p.driving):
            peer = self._hub.peer(session.session_id, participant.connection)
            answerer = peer._answerer() if peer is not None else None
            if answerer is not None:
                found[peer] = answerer
        if not found and (mine := self._answerer()) is not None:
            # A session nobody follows through the hub: the connection that prompted.
            found[self] = mine
        return found

    async def _ask_people(
        self,
        params: dict[str, Any],
        *,
        session: ACPSession,
        request: ApprovalRequest,
        timeout: float,
    ) -> dict[str, Any]:
        """Put *request* to everyone who may answer it; return the answer that settled it."""
        people = self._answerers(session)
        needs_two = any(map(self._needs_two, request.categories))
        round_ = ApprovalRound(
            action_digest(request),
            request.category,
            people.values(),
            needs_two=needs_two,
            asked_by=session.turn_person,
            also_categories=request.also_categories,
        )
        asked = {person.id for person in round_.asked}
        targets = {peer: person for peer, person in people.items() if person.id in asked}
        if not round_.can_settle:
            session.approval_log.append(
                {"category": request.category, "digest": round_.digest, "decision": "nobody_to_ask"}
            )
            return dict(_CANCELLED)
        meta = dict(params.get("_meta", {}).get("agentForge", {}))
        meta["approval"] = {"digest": round_.digest, "needs": round_.needed}
        shared = {**params, "_meta": {"agentForge": meta}}
        tasks = {
            asyncio.create_task(
                peer._request_client(
                    "session/request_permission",
                    peer._options_for_me(shared),
                    session=session,
                    timeout=timeout,
                )
            ): person
            for peer, person in targets.items()
        }
        try:
            winner = await self._collect(round_, tasks, needs_two=needs_two)
        finally:
            for task in tasks:
                task.cancel()
            session.approval_log.extend(round_.records)
            await self._announce_settled(session, params, round_, list(targets))
        return winner if round_.outcome == "approved" else dict(_CANCELLED)

    async def _collect(
        self,
        round_: ApprovalRound,
        tasks: dict[asyncio.Task[dict[str, Any]], Answerer],
        *,
        needs_two: bool,
    ) -> dict[str, Any]:
        """Feed answers into *round_* as they come; return the one that settled it."""
        waiting = set(tasks)
        while waiting and round_.outcome == "pending":
            done, waiting = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if task.cancelled() or task.exception() is not None:
                    continue  # no answer in time, or the connection went away
                answer = task.result()
                outcome = answer.get("outcome")
                if not isinstance(outcome, dict) or outcome.get("outcome") != "selected":
                    continue  # closed or stopped: this person gave no answer
                person = tasks[task]
                approved, _ = _parse_permission_option(answer)
                digest = _echoed_digest(answer)
                if digest is None and person.id != OWNER_ID:
                    digest = ""  # an invited person's answer must name the action
                verdict = round_.answer(person.id, approved=approved, digest=digest)
                if verdict.outcome == "approved" and not verdict.ignored:
                    # Two people do not add up to a standing permission.
                    return _once(answer) if needs_two else answer
                if verdict.outcome != "pending":
                    break
        return dict(_CANCELLED)

    async def _announce_settled(
        self,
        session: ACPSession,
        params: dict[str, Any],
        round_: ApprovalRound,
        peers: list[SharedApprovalsMixin],
    ) -> None:
        """Tell every client that got the request that it needs no answer any more."""
        if len(peers) < 2:
            return  # one client asked: it knows its own answer, as before sharing
        counted = [row for row in round_.records if not row["ignored"]]
        notice = make_notification(
            APPROVAL_NOTIFICATION,
            {
                "sessionId": session.session_id,
                "toolCallId": params.get("toolCall", {}).get("toolCallId", ""),
                "outcome": round_.outcome if round_.outcome != "pending" else "expired",
                "by": [{"name": row["name"], "role": row["role"]} for row in counted],
            },
        )
        for peer in peers:
            with contextlib.suppress(Exception):
                await peer._send_direct(notice)


def _once(answer: dict[str, Any]) -> dict[str, Any]:
    """Return *answer* as an approval of this one action only."""
    outcome = {k: v for k, v in answer["outcome"].items() if k != "_meta"}
    return {**answer, "outcome": {**outcome, "optionId": "allow_once"}}
