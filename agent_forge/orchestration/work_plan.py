"""A plan written as Markdown tables: what waits for an answer, and what can start (#1041).

The format is the ``plan.md`` of the ``product-file`` skill. This module gives
the same answer as that skill's ``next_steps.py`` on the same file, so a person,
an agent and every interface of Agent Forge see one list. Reading never writes;
:func:`save_states` is the only function that changes the file.
"""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator

_HEADER_LINE = re.compile(r"^([A-Za-z0-9_-]+):\s*(.*)$")
_HEADING = re.compile(r"^##\s+(.+?)\s*$")
_FENCE = re.compile(r"^(```|~~~)")
_COMMAND = re.compile(r"`([^`]+)`")
_RULE = re.compile(r":?-+:?")
IDEA_QUESTION = "Build it, use something that exists, or stop?"
IDEA = "idea"
"""The id of that question among the decisions that wait."""
_MAX_BYTES = 1_000_000

_TABLES: dict[str, tuple[str, ...]] = {
    "People": ("Role", "Person"),
    "Decisions": ("#", "Question", "Recommended", "Role", "Answer", "Answered by"),
    "Assumptions": ("#", "Assumption"),
    "Backlog": ("#", "Outcome", "Check", "Needs", "Touches", "Taken by", "State"),
}

TODO = "todo"
DOING = "doing"
DONE = "done"
_STATES = (TODO, DOING, DONE, "dropped")


class WorkPlanError(ValueError):
    """The plan cannot be used; the message says why, in plain words."""


@dataclass(frozen=True)
class WorkItem:
    """One row of the plan's backlog."""

    id: str
    outcome: str
    check: str
    needs: tuple[str, ...] = ()
    touches: tuple[str, ...] = ()
    taken_by: str = ""
    state: str = TODO

    @property
    def command(self) -> str:
        """The command in the item's check, or an empty string for a check by hand."""
        found = _COMMAND.search(self.check)
        return found.group(1).strip() if found else ""


@dataclass(frozen=True)
class Decision:
    """One question of the plan, answered or not."""

    id: str
    question: str
    recommended: str
    role: str
    person: str
    answer: str = ""
    answered_by: str = ""


@dataclass(frozen=True)
class Idea:
    """The page that asks whether to build at all, kept beside the plan."""

    path: Path
    owner: str
    choice: str
    """``build``, ``use existing``, ``stop``, or empty while the owner has not chosen."""


@dataclass(frozen=True)
class WorkPlan:
    """A plan as it was read from *path*."""

    path: Path
    title: str
    items: tuple[WorkItem, ...]
    decisions: tuple[Decision, ...] = ()
    assumptions: tuple[str, ...] = ()
    idea: Idea | None = None
    """Only when it holds the plan back: not chosen yet, or chosen not to build."""
    non_goals: tuple[str, ...] = ()
    """What the direction record beside the plan says the product will not do."""

    def item(self, item_id: str) -> WorkItem:
        """Return one work item.

        Raises:
            WorkPlanError: The plan has no such item.
        """
        found = next((item for item in self.items if item.id == item_id), None)
        if found is None:
            raise WorkPlanError(f"No work item {item_id} in {self.path.name}.")
        return found

    def with_states(self, states: dict[str, str]) -> WorkPlan:
        """Return the plan as if the items in *states* had those states."""
        items = tuple(replace(i, state=states.get(i.id, i.state)) for i in self.items)
        return replace(self, items=items)


@dataclass
class NextSteps:
    """What to do next, the same for every reader of the same plan."""

    decide: list[dict[str, Any]] = field(default_factory=list)
    """Questions without an answer. The one that holds up the most work comes first."""
    doing: list[WorkItem] = field(default_factory=list)
    start: list[WorkItem] = field(default_factory=list)
    """Work that can start now, all of it at the same time."""
    hold: list[tuple[WorkItem, list[str]]] = field(default_factory=list)
    """Ready work that would edit the same place as the items named with it."""

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON shape of the skill's ``next_steps.py --json``."""
        return {
            "decide": self.decide,
            "doing": [
                {"id": i.id, "outcome": i.outcome, "taken_by": i.taken_by} for i in self.doing
            ],
            "start": [_entry(i) for i in self.start],
            "hold": [{**_entry(i), "after": after} for i, after in self.hold],
        }


def _entry(item: WorkItem) -> dict[str, Any]:
    return {
        "id": item.id,
        "outcome": item.outcome,
        "check": item.check,
        "command": item.command,
        "taken_by": item.taken_by,
        "touches": list(item.touches),
    }


# -- Reading ------------------------------------------------------------------


def find_plan(path: Path) -> Path:
    """Return the plan at *path*: the file itself, or the one current plan of a folder.

    Raises:
        WorkPlanError: There is no current plan, or more than one.
    """
    if path.is_file():
        return path
    if not path.is_dir():
        raise WorkPlanError(f"No such file or folder: {path}")
    found = []
    for candidate in sorted(path.rglob("*.md")):
        try:
            fields = _split_header(_read(candidate))[0]
        except (OSError, UnicodeDecodeError, WorkPlanError):
            continue
        if fields.get("record") == "plan" and fields.get("status") in ("draft", "decided"):
            found.append(candidate)
    if len(found) != 1:
        names = ", ".join(str(p.relative_to(path)) for p in found) or "none"
        raise WorkPlanError(f"Need one current plan in {path}, found: {names}.")
    return found[0]


def _holding_idea(folder: Path) -> Idea | None:
    """Return the idea in *folder* that keeps its plan from starting, if any."""
    ideas = []
    for candidate in sorted(folder.rglob("*.md")):
        try:
            fields = _split_header(_read(candidate))[0]
        except (OSError, UnicodeDecodeError, WorkPlanError):
            continue
        if fields.get("record") == "idea" and fields.get("status") in ("draft", "decided"):
            chosen = fields.get("choice", "") if fields["status"] == "decided" else ""
            ideas.append((fields["status"], Idea(candidate, fields.get("owner", ""), chosen)))
    # One that waits comes before one that was answered.
    ideas.sort(key=lambda entry: entry[0] != "draft")
    if not ideas or ideas[0][1].choice == "build":
        return None
    status, idea = ideas[0]
    return idea if status == "draft" or idea.choice else replace(idea, choice="nothing written")


def _non_goals(folder: Path) -> tuple[str, ...]:
    """Return the non-goals of the direction records in *folder*, one per bullet."""
    found: list[str] = []
    for candidate in sorted(folder.rglob("*.md")):
        try:
            fields, body = _split_header(_read(candidate))
        except (OSError, UnicodeDecodeError, WorkPlanError):
            continue
        if fields.get("record") != "direction" or fields.get("status") not in ("draft", "decided"):
            continue
        bullet = False
        for line in _split_sections(body).get("Non-goals", "").splitlines():
            text = line.strip()
            if text[:2] in ("- ", "* "):
                # A line in angle brackets is the template's own text, still to fill in.
                bullet = not text[2:].lstrip().startswith("<")
                found += [text[2:].strip()] if bullet else []
            elif text and bullet:
                found[-1] += f" {text}"
            else:
                bullet = False
    return tuple(found)


def load_plan(path: Path) -> WorkPlan:
    """Read the plan at *path*, a file or a folder that holds one.

    Raises:
        WorkPlanError: The file is not a plan, lacks a table, or uses an id twice.
    """
    file = find_plan(path)
    try:
        fields, body = _split_header(_read(file))
    except (OSError, UnicodeDecodeError) as exc:
        raise WorkPlanError(f"{file} could not be read: {exc}") from exc
    if fields.get("record") != "plan":
        raise WorkPlanError(f"{file} is not a plan: its header needs `record: plan`.")
    sections = _split_sections(body)
    tables: dict[str, list[dict[str, str]]] = {}
    for name, columns in _TABLES.items():
        rows = _table_rows(sections.get(name, ""), columns)
        if rows is None:
            wanted = ", ".join(columns)
            raise WorkPlanError(
                f"{file.name}: section `{name}` needs a table with the columns {wanted}."
            )
        tables[name] = rows
    people = {row["Role"].lower(): row["Person"] for row in tables["People"]}
    plan = WorkPlan(
        path=file,
        title=fields.get("title", ""),
        items=tuple(
            WorkItem(
                id=row["#"],
                outcome=row["Outcome"],
                check=row["Check"],
                needs=_listed(row["Needs"]),
                touches=_listed(row["Touches"]),
                taken_by=row["Taken by"],
                state=row["State"].strip("*_ ").lower(),
            )
            for row in tables["Backlog"]
        ),
        decisions=tuple(
            Decision(
                id=row["#"],
                question=row["Question"],
                recommended=row["Recommended"],
                role=row["Role"].lower(),
                person=people.get(row["Role"].lower(), ""),
                answer=row["Answer"],
                answered_by=row["Answered by"],
            )
            for row in tables["Decisions"]
        ),
        assumptions=tuple(row["Assumption"] for row in tables["Assumptions"]),
        idea=_holding_idea(path if path.is_dir() else file.parent),
        non_goals=_non_goals(path if path.is_dir() else file.parent),
    )
    ids = [item.id for item in plan.items] + [decision.id for decision in plan.decisions]
    twice = sorted({name for name in ids if not name or ids.count(name) > 1})
    if twice:
        raise WorkPlanError(
            f"{file.name}: every work item and decision needs an id of its own. "
            f"Used twice or empty: {', '.join(name or '(empty)' for name in twice)}."
        )
    odd = [item for item in plan.items if item.state not in _STATES]
    if odd:
        raise WorkPlanError(
            f"{file.name}: the state of {odd[0].id} is `{odd[0].state}`. Use Todo, Doing, Done "
            "or Dropped. A `|` inside a cell splits it, so put such a command in a script."
        )
    return plan


def _read(path: Path) -> str:
    if path.stat().st_size > _MAX_BYTES:
        raise WorkPlanError(f"{path} is too large to be a plan.")
    with path.open(encoding="utf-8", newline="") as handle:
        return handle.read()


def _split_header(text: str) -> tuple[dict[str, str], str]:
    lines = text.replace("\r\n", "\n").split("\n")
    if lines[0].strip() != "---":
        return {}, text
    fields: dict[str, str] = {}
    for index, line in enumerate(lines[1:], start=1):
        if line == "---":
            return fields, "\n".join(lines[index + 1 :])
        match = _HEADER_LINE.match(line)
        if match:
            fields[match.group(1)] = match.group(2).strip().strip("\"'")
    return {}, text


def _split_sections(body: str) -> dict[str, str]:
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    fenced = False
    for line in body.split("\n"):
        if _FENCE.match(line.strip()):
            fenced = not fenced
        heading = None if fenced else _HEADING.match(line)
        if heading:
            current = sections.setdefault(heading.group(1), [])
        elif current is not None:
            current.append(line)
    return {name: "\n".join(lines) for name, lines in sections.items()}


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _is_rule(cells: list[str]) -> bool:
    return all(_RULE.fullmatch(cell) for cell in cells if cell)


def _table_rows(text: str, columns: tuple[str, ...]) -> list[dict[str, str]] | None:
    """Return the rows of the first table that has every column, or ``None``."""
    rows = [_cells(line) for line in text.split("\n") if line.strip().startswith("|")]
    for index, header in enumerate(rows):
        if not set(columns) <= set(header):
            continue
        places = {column: header.index(column) for column in columns}
        return [
            {column: row[at] if at < len(row) else "" for column, at in places.items()}
            for row in rows[index + 1 :]
            if not _is_rule(row)
        ]
    return None


def _listed(cell: str) -> tuple[str, ...]:
    """Split a cell such as ``D1, B2``; a dash or ``none`` is an empty list."""
    parts = (part.strip("` ") for part in cell.split(","))
    return tuple(part for part in parts if part.lower() not in ("", "-", "none"))


# -- What comes next ----------------------------------------------------------


def places_overlap(one: tuple[str, ...], other: tuple[str, ...]) -> bool:
    """Whether two lists of files or folders share a place to edit.

    A work item that names no place may touch anything.
    """
    if not one or not other:
        return True
    for first in one:
        for second in other:
            a, b = (name.strip("/").casefold().split("/") for name in (first, second))
            shorter = min(len(a), len(b))
            if "." in (first, second) or a[:shorter] == b[:shorter]:
                return True
    return False


def waits_for(plan: WorkPlan, item: WorkItem) -> list[str]:
    """Return what *item* still needs: decisions without an answer, work not done."""
    met = {d.id for d in plan.decisions if d.answer}
    met |= {i.id for i in plan.items if i.state == DONE}
    first = [IDEA] if plan.idea is not None else []
    return first + [need for need in item.needs if need not in met]


def wrong_answers(plan: WorkPlan) -> dict[str, str]:
    """Return the decisions answered by someone else than the person who decides, and why."""
    return {
        d.id: f"{d.id} was answered by {d.answered_by or 'nobody named'}, "
        f"but {d.person} decides for {d.role}"
        for d in plan.decisions
        if d.answer and d.person and d.answered_by.casefold() != d.person.casefold()
    }


def _held_up(plan: WorkPlan, decision: str) -> list[str]:
    waiting = {decision}
    while True:
        more = {i.id for i in plan.items if waiting & set(i.needs)} - waiting
        if not more:
            break
        waiting |= more
    return [i.id for i in plan.items if i.id in waiting and i.state in (TODO, DOING)]


def next_steps(plan: WorkPlan) -> NextSteps:
    """Work out the decisions that wait, and the work that can start together."""
    steps = NextSteps()
    steps.decide = [
        {
            "id": d.id,
            "question": d.question,
            "recommended": d.recommended,
            "role": d.role,
            "person": d.person,
            "blocks": _held_up(plan, d.id),
        }
        for d in plan.decisions
        if not d.answer
    ]
    steps.decide.sort(key=lambda entry: -len(entry["blocks"]))
    if plan.idea is not None:
        steps.decide = [] if plan.idea.choice else [_idea_question(plan, plan.idea), *steps.decide]
    steps.doing = [item for item in plan.items if item.state == DOING]
    chosen = list(steps.doing)
    for item in plan.items:
        if item.state != TODO or waits_for(plan, item):
            continue
        clash = [other.id for other in chosen if places_overlap(item.touches, other.touches)]
        if clash:
            steps.hold.append((item, clash))
        else:
            steps.start.append(item)
            chosen.append(item)
    return steps


def _idea_question(plan: WorkPlan, idea: Idea) -> dict[str, Any]:
    return {
        "id": IDEA,
        "question": IDEA_QUESTION,
        "recommended": "",
        "role": "sponsor",
        "person": idea.owner,
        "blocks": [item.id for item in plan.items if item.state in (TODO, DOING)],
    }


_LOOK = (
    "If a person sees the result, open it as they would and look at it, also with missing or "
    "damaged data. Say what you saw, or that you could not look."
)


def brief(plan: WorkPlan, item: WorkItem) -> str:
    """Write one work item as a task that a coding agent can carry out."""
    lines = [f"{item.id}: {item.outcome}", "", f"Done when: {item.check}"]
    if item.touches:
        lines.append(f"Expected to change: {', '.join(item.touches)}")
    answers = [d for d in plan.decisions if d.answer]
    if answers:
        lines += ["", "Decided, do not reopen:"]
        lines += [f"- {d.question} {d.answer} ({d.answered_by})" for d in answers]
    if plan.assumptions:
        lines += ["", "Assumed, say so if the work shows otherwise:"]
        lines += [f"- {text}" for text in plan.assumptions]
    if plan.non_goals:
        lines += ["", "Not part of this product, even if it looks useful:"]
        lines += [f"- {text}" for text in plan.non_goals]
    lines += ["", "If a choice is missing that a user would notice, stop and ask. Do not guess."]
    lines += [_LOOK]
    return "\n".join(lines)


# -- Writing ------------------------------------------------------------------


def save_states(path: Path, states: dict[str, str], *, taken_by: str) -> list[str]:
    """Write the State of some work items into the plan's file, and nothing else.

    The file is read again first, so what a person changed meanwhile stays.
    *taken_by* fills an empty **Taken by** cell, because work that is being done
    or is done needs a name; work that goes back to todo loses that name.

    Returns:
        The ids whose row changed.
    """
    lines = _read(path).splitlines(keepends=True)
    changed: list[str] = []
    for index, columns in _backlog_rows(lines):
        line = lines[index]
        cells = _cells(line)
        item_id, now = cells[columns["#"]], cells[columns["State"]].strip("*_ ").lower()
        wanted = states.get(item_id, now)
        if wanted == now or now not in _STATES:
            continue
        cells[columns["State"]] = wanted.capitalize()
        who = columns["Taken by"]
        if wanted == TODO and cells[who] == taken_by:
            cells[who] = ""
        elif wanted != TODO:
            cells[who] = cells[who] or taken_by
        ending = line[len(line.rstrip("\r\n")) :]
        lines[index] = "|" + "|".join(f" {cell} " for cell in cells) + "|" + ending
        changed.append(item_id)
    if changed:
        _replace_file(path, "".join(lines))
    return changed


def _backlog_rows(lines: list[str]) -> Iterator[tuple[int, dict[str, int]]]:
    """Yield the line number of each backlog row, with the place of every column."""
    columns: dict[str, int] | None = None
    fenced = inside = False
    for index, line in enumerate(lines):
        if _FENCE.match(line.strip()):
            fenced = not fenced
        heading = None if fenced else _HEADING.match(line.rstrip("\r\n"))
        if heading:
            inside, columns = heading.group(1) == "Backlog", None
        if not inside or not line.strip().startswith("|"):
            continue
        cells = _cells(line)
        if columns is None:
            if set(_TABLES["Backlog"]) <= set(cells):
                columns = {name: cells.index(name) for name in _TABLES["Backlog"]}
        elif not _is_rule(cells) and len(cells) > max(columns.values()):
            yield index, columns


def _replace_file(path: Path, text: str) -> None:
    """Write *text* beside *path*, then swap, so a stop midway leaves the old file."""
    target = path.resolve()
    handle, name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as out:
            out.write(text)
        os.chmod(name, target.stat().st_mode & 0o777)
        os.replace(name, target)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


__all__ = [
    "DOING",
    "DONE",
    "IDEA",
    "IDEA_QUESTION",
    "TODO",
    "Decision",
    "Idea",
    "NextSteps",
    "WorkItem",
    "WorkPlan",
    "WorkPlanError",
    "brief",
    "find_plan",
    "load_plan",
    "next_steps",
    "places_overlap",
    "save_states",
    "waits_for",
    "wrong_answers",
]
