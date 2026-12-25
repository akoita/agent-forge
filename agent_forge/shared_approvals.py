"""Approvals in a session several people share (RFC-018, #875).

One request goes to everyone who may answer it. This module decides who that
is, which answers count and when the request is settled. It sends nothing:
an interface delivers the request and feeds the answers in.

Rules:

- Only the owner answers for editor settings, hooks and other protected files.
- An answer counts only from a person the request went to, and only once.
- An answer must repeat the request's digest when it carries one.
- The first valid refusal settles the request.
- A request settles as approved after one approval, or after two from
  different people when its category needs two. The person who sent the
  prompt is not asked for those.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.agent.approvals import PROTECTED_WRITE_CATEGORY
from agent_forge.agent.permission_levels import (
    PERMISSION_LEVELS,
    REVIEW_STEP_CATEGORY,
    WORKSPACE_REVERSIBLE_CATEGORIES,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from agent_forge.agent.approvals import ApprovalRequest

#: The owner in records: the owner is not a person record.
OWNER_ID = "owner"

#: What a ceiling of ``review`` covers: steps that stay inside the workspace.
_INSIDE_WORKSPACE: frozenset[str] = WORKSPACE_REVERSIBLE_CATEGORIES | {REVIEW_STEP_CATEGORY}

#: What only the owner answers: these files can run programs on the owner's machine.
OWNER_ONLY_CATEGORIES: frozenset[str] = frozenset({PROTECTED_WRITE_CATEGORY})

Outcome = Literal["pending", "approved", "rejected"]
Ignored = Literal["", "not_asked", "already_answered", "wrong_digest", "settled"]


def lowest_level(*levels: str | None) -> str:
    """Return the most careful of *levels*; ``None`` entries put no limit."""
    known = [level for level in levels if level in PERMISSION_LEVELS]
    if not known:
        return PERMISSION_LEVELS[0]
    return min(known, key=PERMISSION_LEVELS.index)


def covers(ceiling: str | None, category: str) -> bool:
    """Return True when a person with *ceiling* may answer a request in *category*.

    ``None`` is the owner, who answers everything. ``review`` covers steps
    inside the workspace only. The higher levels cover every category: they
    differ in what runs without asking, which the turn's level decides.
    An unknown ceiling covers nothing, and no ceiling covers
    :data:`OWNER_ONLY_CATEGORIES`.
    """
    if ceiling is None:
        return True
    if ceiling not in PERMISSION_LEVELS or category in OWNER_ONLY_CATEGORIES:
        return False
    return ceiling != "review" or category in _INSIDE_WORKSPACE


def action_digest(request: ApprovalRequest) -> str:
    """Return the SHA-256 that names exactly this action, as hex."""
    canonical = json.dumps(
        {"tool": request.tool_name, "arguments": request.arguments, "category": request.category},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Answerer:
    """Someone a request can go to.

    Attributes:
        id: The person's id; :data:`OWNER_ID` for the owner.
        name: Shown in records.
        role: ``owner`` or ``collaborator``.
        ceiling: The person's access ceiling; ``None`` for the owner.
    """

    id: str
    name: str
    role: str
    ceiling: str | None = None


@dataclass(frozen=True)
class Verdict:
    """What one answer did to a request."""

    outcome: Outcome
    #: Why the answer changed nothing; empty when it counted.
    ignored: Ignored = ""


@dataclass
class ApprovalRound:
    """One request put to several people, until it is settled.

    Args:
        digest: The action's digest.
        category: The request's category.
        candidates: Who is present and may drive.
        needs_two: The category needs two different people.
        asked_by: Id of the person whose prompt led here.
    """

    digest: str
    category: str
    candidates: Iterable[Answerer]
    needs_two: bool = False
    asked_by: str = ""
    #: Kinds the same call also does; a person must cover each of them.
    also_categories: tuple[str, ...] = ()
    outcome: Outcome = "pending"
    records: list[dict[str, Any]] = field(default_factory=list)
    _asked: dict[str, Answerer] = field(default_factory=dict)
    _approved: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        """Keep the candidates this request goes to."""
        for person in self.candidates:
            kinds = (self.category, *self.also_categories)
            if not all(covers(person.ceiling, kind) for kind in kinds):
                continue
            if self.needs_two and person.id == self.asked_by:
                continue
            self._asked.setdefault(person.id, person)

    @property
    def asked(self) -> list[Answerer]:
        """Who the request goes to."""
        return list(self._asked.values())

    @property
    def needed(self) -> int:
        """How many approvals settle the request."""
        return 2 if self.needs_two else 1

    @property
    def can_settle(self) -> bool:
        """False when too few people are here to approve it."""
        return len(self._asked) >= self.needed

    def answer(self, person_id: str, *, approved: bool, digest: str | None = None) -> Verdict:
        """Take one person's answer.

        Args:
            person_id: Who answers, as their sign-in says. Never read from the message.
            approved: Their choice.
            digest: The digest the answer repeats, when it carries one.
        """
        ignored: Ignored = ""
        if self.outcome != "pending":
            ignored = "settled"
        elif person_id not in self._asked:
            ignored = "not_asked"
        elif digest is not None and digest != self.digest:
            ignored = "wrong_digest"
        elif any(row["person"] == person_id and not row["ignored"] for row in self.records):
            ignored = "already_answered"
        self._record(person_id, approved, ignored)
        if ignored:
            return Verdict(self.outcome, ignored)
        if not approved:
            self.outcome = "rejected"
        else:
            self._approved.append(person_id)
            if len(self._approved) >= self.needed:
                self.outcome = "approved"
        return Verdict(self.outcome)

    def _record(self, person_id: str, approved: bool, ignored: str) -> None:
        person = self._asked.get(person_id)
        self.records.append(
            {
                "person": person_id,
                "name": person.name if person else "",
                "role": person.role if person else "",
                "category": self.category,
                "digest": self.digest,
                "decision": "approved" if approved else "rejected",
                "ignored": ignored,
                "at": time.time(),
            }
        )
