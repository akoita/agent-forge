"""Risk lanes: route each Super-Agent ticket by the paths and labels it touches (#841).

A lane says how a ticket is admitted (one of the admission modes) and whether it
may land on its own. Four lanes ship by default:

| Lane | Admission | Lands |
| --- | --- | --- |
| ``unattended`` | ``auto`` | on its own once checked |
| ``fast`` | ``guarded`` | on its own once checked (the behaviour without lanes) |
| ``long`` | ``guarded`` | after a person reviews it, with a larger budget |
| ``always-human`` | ``strict`` | only when a person merges it |

Rules match path globs and labels. The strictest matching lane wins; with no
match, the default lane applies. Built-in rules send migrations, sign-in and
secrets, billing, dependency manifests and CI workflows to ``always-human``.

A project changes lanes and rules in ``.agent-forge/lanes.toml``. Admission
routes on the ticket's planned scope; landing routes again on the files the
change really touches, so a planned scope that missed a path cannot land alone.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import tomllib
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.agent.command_names import NAMED_LIKE_COMMAND_KEY, NamedLikeCommand

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path

    from agent_forge.orchestration.super_agent import (
        AdmissionPolicy,
        AttentionBudget,
        Ticket,
        TicketLedger,
    )

AdmissionMode = Literal["auto", "guarded", "strict"]
Landing = Literal["auto", "person"]

LANES_FILE = ".agent-forge/lanes.toml"
LANE_KEY = "lane"
"""Ticket metadata: ``{"name", "reasons"}`` from the last routing."""
ALWAYS_HUMAN = "always-human"
POLICY_SECTION_KEYS = ("default_lane", "default_rules", "rules")
"""Keys of the change-policy file's ``[lanes]`` table that are not lane names."""

_ADMISSION_RANK: dict[str, int] = {"auto": 0, "guarded": 1, "strict": 2}
_LANDING_RANK: dict[str, int] = {"auto": 0, "person": 1}


class LanePolicyError(ValueError):
    """The lanes file is invalid; the message names the problem."""


@dataclass(frozen=True)
class Lane:
    """How tickets in this lane are admitted and landed."""

    name: str
    admission: AdmissionMode
    landing: Landing
    max_iterations: int | None = None
    max_tokens: int | None = None

    @property
    def rank(self) -> tuple[int, int, int]:
        """Strictness: a person landing first, then admission, then budget size."""
        return (
            _LANDING_RANK[self.landing],
            _ADMISSION_RANK[self.admission],
            self.max_iterations or 0,
        )


@dataclass(frozen=True)
class LaneRule:
    """Sends a ticket to *lane* when it touches one of *paths* or carries one of *labels*."""

    lane: str
    paths: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()
    reason: str = ""
    owners: tuple[str, ...] = ()
    """People who answer for tickets this rule routes, in their queue (#842)."""

    def matches(self, paths: Iterable[str], labels: Iterable[str]) -> list[str]:
        """Return why this rule matches, one entry per path or label, or ``[]``."""
        wanted = {label.lower() for label in self.labels}
        hits = [f"label {label}" for label in labels if label.lower() in wanted]
        for path in paths:
            if any(glob_matches(pattern, path) for pattern in self.paths):
                hits.append(path)
        return hits


DEFAULT_LANES: tuple[Lane, ...] = (
    Lane("unattended", "auto", "auto"),
    Lane("fast", "guarded", "auto"),
    Lane("long", "guarded", "person", max_iterations=40, max_tokens=1_600_000),
    Lane(ALWAYS_HUMAN, "strict", "person"),
)

DEFAULT_RULES: tuple[LaneRule, ...] = (
    LaneRule(
        ALWAYS_HUMAN,
        paths=("**/migrations/**", "**/migrate/**", "**/alembic/**", "**/*.sql"),
        reason="database migrations",
    ),
    LaneRule(
        ALWAYS_HUMAN,
        paths=(
            "**/auth/**",
            "**/auth.*",
            "**/*_auth.*",
            "**/oauth*",
            "**/*secret*",
            "**/*credential*",
            "**/.env*",
        ),
        reason="sign-in, secrets and credentials",
    ),
    LaneRule(
        ALWAYS_HUMAN,
        paths=("**/payment*/**", "**/payment*.*", "**/billing/**", "**/billing.*"),
        reason="billing",
    ),
    LaneRule(
        ALWAYS_HUMAN,
        paths=(
            "**/package.json",
            "**/package-lock.json",
            "**/pnpm-lock.yaml",
            "**/yarn.lock",
            "**/pyproject.toml",
            "**/uv.lock",
            "**/poetry.lock",
            "**/requirements*.txt",
            "**/Pipfile*",
            "**/go.mod",
            "**/go.sum",
            "**/Cargo.toml",
            "**/Cargo.lock",
            "**/Gemfile*",
            "**/pom.xml",
            "**/build.gradle*",
            "**/composer.json",
            "**/composer.lock",
        ),
        reason="dependency changes",
    ),
    LaneRule(
        ALWAYS_HUMAN,
        paths=(".github/workflows/**", ".gitlab-ci.yml"),
        reason="CI workflows",
    ),
)


@lru_cache(maxsize=512)
def _glob_regex(pattern: str) -> re.Pattern[str]:
    out: list[str] = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def glob_matches(pattern: str, path: str) -> bool:
    """Return True when *path* matches *pattern* (``**`` spans folders, ``*`` does not).

    *path* may itself be a scope glob such as ``db/migrations/**``: its wildcards are
    matched as text, so a scope inside a ruled folder still matches.
    """
    cleaned = path.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return bool(_glob_regex(pattern).match(cleaned))


@dataclass(frozen=True)
class LaneChoice:
    """The lane a ticket goes to, and the paths or labels that sent it there."""

    lane: Lane
    reasons: tuple[str, ...] = ()
    owners: tuple[str, ...] = ()

    def to_metadata(self) -> dict[str, Any]:
        """Return the ticket metadata entry for this choice."""
        return {"name": self.lane.name, "reasons": list(self.reasons)}


@dataclass(frozen=True)
class LanePolicy:
    """Lanes, the rules that pick one, and the lane used when no rule matches."""

    lanes: dict[str, Lane] = field(default_factory=lambda: {ln.name: ln for ln in DEFAULT_LANES})
    rules: tuple[LaneRule, ...] = DEFAULT_RULES
    default_lane: str = "fast"

    def __post_init__(self) -> None:
        if self.default_lane not in self.lanes:
            raise LanePolicyError(f"default_lane '{self.default_lane}' is not a lane.")
        for rule in self.rules:
            if rule.lane not in self.lanes:
                raise LanePolicyError(f"A rule names lane '{rule.lane}', which is not defined.")

    def choose(self, paths: Iterable[str], labels: Iterable[str] = ()) -> LaneChoice:
        """Return the strictest lane whose rules match *paths* or *labels*."""
        path_list = [p for p in paths if p.strip() and p.strip() not in {"*", "**"}]
        label_list = list(labels)
        best: LaneChoice | None = None
        for rule in self.rules:
            hits = rule.matches(path_list, label_list)
            if not hits:
                continue
            lane = self.lanes[rule.lane]
            reasons = tuple(f"{rule.reason}: {hit}" if rule.reason else hit for hit in hits)
            if best is None or lane.rank > best.lane.rank:
                best = LaneChoice(lane, reasons, rule.owners)
            elif lane.name == best.lane.name:
                owners = (*best.owners, *(o for o in rule.owners if o not in best.owners))
                best = LaneChoice(lane, (*best.reasons, *reasons), owners)
        return best or LaneChoice(self.lanes[self.default_lane])

    def choose_for_ticket(self, ticket: Ticket, labels: Sequence[str] = ()) -> LaneChoice:
        """Route *ticket* on its planned scope globs and *labels*."""
        return self.choose(ticket.scope_globs, labels)

    def assign(self, ticket: Ticket, input_metadata: dict[str, Any]) -> LaneChoice:
        """Put *ticket* in its lane: lane metadata, and the lane's budget as a floor."""
        choice = self.choose_for_ticket(ticket, ticket_labels(ticket, input_metadata))
        ticket.metadata[LANE_KEY] = choice.to_metadata()
        if choice.owners:
            known = [str(o) for o in ticket.metadata.get("owners") or []]
            ticket.metadata["owners"] = [*known, *(o for o in choice.owners if o not in known)]
        lane = choice.lane
        ticket.budget = ticket.budget.model_copy(
            update={
                "max_iterations": max(ticket.budget.max_iterations, lane.max_iterations or 0),
                "max_tokens": max(ticket.budget.max_tokens, lane.max_tokens or 0),
            }
        )
        return choice

    def lane_of(self, ticket: Ticket) -> Lane | None:
        """Return the lane recorded on *ticket*, or ``None`` when it has none."""
        name = str((ticket.metadata.get(LANE_KEY) or {}).get("name", ""))
        return self.lanes.get(name)

    def admission_for_ticket(self, ticket: Ticket, base: AdmissionPolicy) -> AdmissionPolicy:
        """Return the admission policy of *ticket*'s lane, or *base* without one."""
        lane = self.lane_of(ticket)
        return base if lane is None else self.admission_for(lane, base)

    def admission_for(self, lane: Lane, base: AdmissionPolicy) -> AdmissionPolicy:
        """Return *base* with the lane's admission mode.

        A ``strict`` lane ignores ``strict_mutation`` in the auto-approved categories:
        the lane, not the folder's setting, decides that a person starts its work.
        """
        from agent_forge.orchestration.super_agent import AdmissionPolicy

        approved = set(base.auto_approved)
        if lane.admission == "strict":
            approved.discard("strict_mutation")
        return AdmissionPolicy(
            mode=lane.admission,
            max_total_tokens=base.max_total_tokens,
            auto_approve_categories=tuple(sorted(approved)),
        )

    @classmethod
    def from_toml(cls, text: str) -> LanePolicy:
        """Parse a lanes file. Its lanes replace built-in lanes of the same name.

        Rules come before the built-in ones; ``default_rules = false`` drops those.

        Raises:
            LanePolicyError: The file is not valid TOML or names an unknown lane.
        """
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            raise LanePolicyError(f"{LANES_FILE} is not valid TOML: {exc}") from exc
        return cls.from_data(data)

    @classmethod
    def from_data(cls, data: dict[str, Any]) -> LanePolicy:
        """Build a policy from a parsed lanes document (``lanes``, ``rules``, ``default_lane``).

        Raises:
            LanePolicyError: The document names an unknown lane or has a bad value.
        """
        lanes = {ln.name: ln for ln in DEFAULT_LANES}
        for name, raw in (data.get("lanes") or {}).items():
            lanes[name] = _parse_lane(name, raw, lanes.get(name))
        rules = tuple(_parse_rule(raw) for raw in data.get("rules") or [])
        if data.get("default_rules", True):
            rules = (*rules, *DEFAULT_RULES)
        return cls(lanes=lanes, rules=rules, default_lane=str(data.get("default_lane", "fast")))

    @classmethod
    def from_policy_section(cls, section: dict[str, Any]) -> LanePolicy:
        """Build a policy from the ``[lanes]`` table of the change-policy file (#853).

        ``default_lane``, ``default_rules`` and ``rules`` mean what they mean in a
        lanes file; every other key is a lane, as in ``[lanes.long]``.

        Raises:
            LanePolicyError: The section names an unknown lane or has a bad value.
        """
        data: dict[str, Any] = {k: section[k] for k in POLICY_SECTION_KEYS if k in section}
        data["lanes"] = {k: v for k, v in section.items() if k not in POLICY_SECTION_KEYS}
        return cls.from_data(data)

    @classmethod
    def load(cls, repo_root: Path) -> LanePolicy | None:
        """Return the folder's lane policy, or ``None`` when it sets none.

        The policy comes from the lanes file, or from the ``[lanes]`` table of the
        folder's change-policy file.

        Raises:
            LanePolicyError: A file is invalid, or both files set lanes.
        """
        from agent_forge.policy import PROJECT_POLICY_PATH, PolicyError, read_policy_file

        try:
            change_policy = read_policy_file(repo_root / PROJECT_POLICY_PATH)
        except PolicyError as exc:
            raise LanePolicyError(str(exc)) from exc
        section = None if change_policy is None else change_policy.lanes
        path = repo_root / LANES_FILE
        if not path.is_file():
            return None if section is None else cls.from_policy_section(section)
        if section is not None:
            msg = (
                f"Lanes are set in both {LANES_FILE} and [lanes] of "
                f"{PROJECT_POLICY_PATH.as_posix()}. Keep one of them."
            )
            raise LanePolicyError(msg)
        return cls.from_toml(path.read_text(encoding="utf-8"))


def lane_policy_for(repo_root: Path, *, enabled: bool) -> LanePolicy | None:
    """Return the folder's own lane policy, the built-in policy when *enabled*, else ``None``.

    Raises:
        LanePolicyError: The lanes file is invalid.
    """
    loaded = LanePolicy.load(repo_root)
    if loaded is not None:
        return loaded
    return LanePolicy() if enabled else None


def _parse_lane(name: str, raw: Any, base: Lane | None) -> Lane:
    if not isinstance(raw, dict):
        raise LanePolicyError(f"[lanes.{name}] must be a table.")
    admission = raw.get("admission", base.admission if base else None)
    landing = raw.get("landing", base.landing if base else None)
    if admission not in _ADMISSION_RANK:
        raise LanePolicyError(f"[lanes.{name}] admission must be auto, guarded or strict.")
    if landing not in _LANDING_RANK:
        raise LanePolicyError(f"[lanes.{name}] landing must be auto or person.")
    lane = Lane(name, admission, landing)
    if base is not None:
        lane = replace(base, admission=admission, landing=landing)
    limits: dict[str, int | None] = {
        "max_iterations": lane.max_iterations,
        "max_tokens": lane.max_tokens,
    }
    for key in limits:
        if key in raw:
            value = raw[key]
            if not isinstance(value, int) or value < 1:
                raise LanePolicyError(f"[lanes.{name}] {key} must be a positive integer.")
            limits[key] = value
    return replace(lane, max_iterations=limits["max_iterations"], max_tokens=limits["max_tokens"])


def _parse_rule(raw: Any) -> LaneRule:
    if not isinstance(raw, dict) or not isinstance(raw.get("lane"), str):
        raise LanePolicyError("Each [[rules]] entry needs a lane.")
    paths = tuple(str(p) for p in raw.get("paths") or [])
    labels = tuple(str(label) for label in raw.get("labels") or [])
    if not paths and not labels:
        raise LanePolicyError(f"The rule for lane '{raw['lane']}' needs paths or labels.")
    owners = tuple(str(o) for o in raw.get("owners") or [])
    return LaneRule(raw["lane"], paths, labels, str(raw.get("reason", "")), owners)


def ticket_labels(ticket: Ticket, input_metadata: dict[str, Any]) -> list[str]:
    """Return the labels routing sees: the input's ``labels`` plus the ticket's own."""
    labels = [str(x) for x in input_metadata.get("labels") or []]
    labels += [str(x) for x in ticket.metadata.get("labels") or [] if str(x) not in labels]
    return labels


def changed_paths(repo_root: Path, target: str, branch: str) -> list[str]:
    """Return the files *branch* changes since it left *target*, or ``[]`` when unknown."""
    from agent_forge.host_git import safe_git_argv

    proc = subprocess.run(  # noqa: S603
        safe_git_argv(repo_root, "diff", "--name-only", f"{target}...{branch}"),
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


async def needs_person_to_land(
    policy: LanePolicy,
    ledger: TicketLedger,
    ticket: Ticket,
    repo_root: Path | None,
    target: str | None,
) -> bool:
    """Route *ticket* again on the files its branch really changes, and say if a person lands it.

    The stricter of the planned lane and the lane of the real change wins, and is
    recorded on the ticket, so a scope that missed a ruled path cannot land alone.
    """
    paths: list[str] = []
    if repo_root is not None and ticket.branch:
        paths = await asyncio.to_thread(changed_paths, repo_root, target or "HEAD", ticket.branch)
    try:
        input_metadata = ledger.get_input(ticket.parent_input_id).metadata
    except KeyError:
        input_metadata = {}
    choice = policy.choose(paths, ticket_labels(ticket, input_metadata))
    recorded = policy.lane_of(ticket)
    if recorded is not None and recorded.rank > choice.lane.rank:
        reasons = (ticket.metadata.get(LANE_KEY) or {}).get("reasons") or []
        choice = LaneChoice(recorded, tuple(reasons))
    update: dict[str, Any] = {}
    if (ticket.metadata.get(LANE_KEY) or {}) != choice.to_metadata():
        update[LANE_KEY] = choice.to_metadata()
    known = [str(o) for o in ticket.metadata.get("owners") or []]
    if any(o not in known for o in choice.owners):
        update["owners"] = [*known, *(o for o in choice.owners if o not in known)]
    if update:
        ledger.update_ticket_metadata(ticket.ticket_id, update)
    return choice.lane.landing == "person"


async def hold_for_person(dispatcher: Any, ticket: Ticket, held: list[Ticket]) -> bool:
    """Add *ticket* to *held* and return True when its lane needs a person to land it.

    *dispatcher* supplies ``lanes``, ``ledger``, ``repo_root`` and ``_target_branch``.
    """
    # Whatever the lane, a person looks at new files named like the check command.
    alike = NamedLikeCommand.from_record(ticket.metadata.get(NAMED_LIKE_COMMAND_KEY) or None)
    if alike is not None and alike.waits_for_person and dispatcher.hold_listed_changes:
        held.append(ticket)
        return True
    if dispatcher.lanes is None:
        return False
    needs = await needs_person_to_land(
        dispatcher.lanes,
        dispatcher.ledger,
        ticket,
        dispatcher.repo_root,
        dispatcher._target_branch,
    )
    if needs:
        held.append(ticket)
    return needs


def ask_person_to_land(
    attention: AttentionBudget, ledger: TicketLedger, held: Sequence[Ticket]
) -> None:
    """Put *held* tickets in one review item, leaving out those an open one already has."""
    waiting = {
        tid
        for item in ledger.list_inbox(unresolved_only=True)
        if item.kind == "review_bundle"
        for tid in item.ticket_ids
    }
    new = [t for t in held if t.ticket_id not in waiting]
    if not new:
        return
    lines = []
    for ticket in new:
        metadata = ledger.get_ticket(ticket.ticket_id).metadata
        alike = NamedLikeCommand.from_record(metadata.get(NAMED_LIKE_COMMAND_KEY) or None)
        if alike is not None and alike.waits_for_person:
            lines.append(f"- {ticket.ticket_id} ({ticket.title}): {alike.summary()}")
            continue
        lane = (metadata.get(LANE_KEY) or {}).get("name", "")
        lines.append(f"- {ticket.ticket_id} ({ticket.title}): lane {lane}")
    attention.enqueue_escalation(
        ledger,
        kind="review_bundle",
        ticket_ids=[t.ticket_id for t in new],
        summary=f"{len(new)} checked change(s) wait for you to land them.",
        detail="\n".join(lines),
    )


__all__ = [
    "ALWAYS_HUMAN",
    "DEFAULT_LANES",
    "DEFAULT_RULES",
    "LANES_FILE",
    "LANE_KEY",
    "Lane",
    "LaneChoice",
    "LanePolicy",
    "LanePolicyError",
    "LaneRule",
    "ask_person_to_land",
    "changed_paths",
    "glob_matches",
    "hold_for_person",
    "lane_policy_for",
    "needs_person_to_land",
    "ticket_labels",
]
