"""Start coding agents from a plan: one ticket per work item (#1041).

:mod:`agent_forge.orchestration.work_plan` says which items can start. This
module joins that answer with the Super-Agent's ledger, so an item an agent is
working on counts as being done and one that landed counts as done, and turns
the chosen items into tickets:

- the ticket's task is the item's brief, with every decision already taken;
- the item's command is the ticket's own check, which runs on a clean copy in
  the sandbox, never in the agent's folder;
- the commands of finished items run on the change too, so new work cannot
  break earlier work (:mod:`agent_forge.orchestration.earlier_checks`);
- items without a command are routed one at a time, checked with the folder's
  verify command, and stay open until a person has done the check by hand.

The plan grants no permission. Its text is the task, and its commands run only
where any check runs.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from agent_forge.orchestration.earlier_checks import EARLIER_CHECKS_KEY, earlier_checks
from agent_forge.orchestration.super_agent import (
    RiskLevel,
    Ticket,
    TicketBudget,
    TicketDraft,
    TicketKind,
    TicketState,
)
from agent_forge.orchestration.super_agent_work import (
    CHECK_COMMAND_KEY,
    _git_sync,
    verify_patch_independently,
)
from agent_forge.orchestration.work_plan import (
    DOING,
    DONE,
    IDEA_QUESTION,
    TODO,
    Idea,
    NextSteps,
    WorkItem,
    WorkPlan,
    WorkPlanError,
    brief,
    load_plan,
    next_steps,
    places_overlap,
    save_states,
    waits_for,
    wrong_answers,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from agent_forge.orchestration.super_agent import (
        ProjectContextSnapshot,
        ProjectInput,
        RouteResult,
        SuperAgentRouter,
        TicketLedger,
        TicketPlannerFn,
    )
    from agent_forge.orchestration.super_agent_dispatcher import SuperAgentDispatcher
    from agent_forge.sandbox.base import Sandbox, SandboxConfig

PLAN_ITEM_KEY = "plan_item"
"""Ticket metadata: the plan and the work item a ticket came from."""

TAKEN_BY = "Agent Forge"
"""Written in **Taken by** when an agent took an item that nobody had taken."""

_SAVED_KEY = "plan_item_saved"
"""Ticket metadata: the plan's file says this ticket's item is done, so it decides from now on."""

_ENDED = frozenset({TicketState.FAILED, TicketState.CANCELLED})

_WAITS = frozenset(
    {TicketState.READY_FOR_REVIEW, TicketState.BLOCKED_ON_HUMAN, TicketState.CONFLICT}
)

_RULES = """

How this is judged:
- `{command}` runs on a clean copy of your change, without you. It must pass.
- If a test that the command names does not exist yet, write it. It must fail when
  the outcome above is missing. Do not edit or delete tests that exist already.
- Stay in the places named above. If the work needs another place, say why."""

_EARLIER = """

Work that is finished already must keep working: the checks of {names} run on your
change too. If one of them has to change, say why instead of editing its tests."""

_CONTINUE = """

An earlier agent was cut short, and its work is already in your working tree. Look at
what it did, then finish it. How it ended: {why}"""

RESUME_FROM_KEY = "resume_from"
"""Ticket metadata: the commit of unfinished work that the ticket's agent starts from."""


@dataclass
class PlanView:
    """A plan joined with what the ledger knows about its items."""

    plan: WorkPlan
    steps: NextSteps
    by_hand: list[WorkItem] = field(default_factory=list)
    """Landed items whose check a person still has to do."""
    waiting: list[tuple[WorkItem, str, str]] = field(default_factory=list)
    """Work an agent handed over and a person has to land: item, ticket id, why."""
    unsaved: dict[str, str] = field(default_factory=dict)
    """States the ledger knows and the plan's file does not say yet."""
    unfinished: dict[str, str] = field(default_factory=dict)
    """Items whose agent was cut short, with the branch that holds its work."""

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready summary."""
        return {
            "plan": str(self.plan.path),
            "not_built": self.plan.idea.choice if self.plan.idea else "",
            "wrong_answers": wrong_answers(self.plan),
            **self.steps.to_dict(),
            "by_hand": [{"id": i.id, "check": i.check} for i in self.by_hand],
            "waiting": [{"id": i.id, "ticket_id": t, "why": why} for i, t, why in self.waiting],
            "unsaved": self.unsaved,
            "unfinished": self.unfinished,
        }


def plan_key(repo: Path, plan: WorkPlan) -> str:
    """Return the name of a plan in the ledger: its path inside *repo*, or its full path."""
    path = plan.path.resolve()
    try:
        return path.relative_to(repo.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _latest_tickets(ledger: TicketLedger, key: str) -> dict[str, Ticket]:
    found: dict[str, Ticket] = {}
    for ticket in ledger.list_tickets():
        link = ticket.metadata.get(PLAN_ITEM_KEY)
        if isinstance(link, dict) and link.get("plan") == key:
            found[str(link.get("item"))] = ticket
    return found


def unfinished_work(repo: Path, ledger: TicketLedger, plan: WorkPlan) -> dict[str, Ticket]:
    """Return the tickets that left work behind when a limit cut them short, by item."""
    found = {}
    for item_id, ticket in _latest_tickets(ledger, plan_key(repo, plan)).items():
        commit = str(ticket.metadata.get("partial_commit") or "")
        if ticket.state != TicketState.FAILED or not commit:
            continue
        if _git_sync(repo, "cat-file", "-e", f"{commit}^{{commit}}").returncode == 0:
            found[item_id] = ticket
    return found


def read_plan(repo: Path, ledger: TicketLedger, path: Path) -> PlanView:
    """Read the plan at *path* and say what comes next, counting the work of agents.

    The plan's file decides for an item no agent worked on, and for one it
    calls done or dropped. Otherwise the item's latest ticket decides.

    Raises:
        WorkPlanError: The plan cannot be used.
    """
    plan = load_plan(path)
    states: dict[str, str] = {}
    by_hand: list[WorkItem] = []
    waiting: list[tuple[WorkItem, str, str]] = []
    for item_id, ticket in _latest_tickets(ledger, plan_key(repo, plan)).items():
        item = next((i for i in plan.items if i.id == item_id), None)
        if item is None or item.state not in (TODO, DOING) or ticket.metadata.get(_SAVED_KEY):
            continue
        if ticket.state == TicketState.INTEGRATED and item.command:
            states[item_id] = DONE
        elif ticket.state == TicketState.INTEGRATED:
            states[item_id] = DOING
            by_hand.append(item)
        elif ticket.state not in _ENDED:
            states[item_id] = DOING
            if ticket.state in _WAITS:
                why = ticket.blocked_reason or ticket.verification_summary
                waiting.append((item, ticket.ticket_id, why))
        elif item.taken_by == TAKEN_BY:
            states[item_id] = TODO
    unsaved = {i.id: states[i.id] for i in plan.items if states.get(i.id, i.state) != i.state}
    seen = plan.with_states(states)
    cut = unfinished_work(repo, ledger, plan)
    return PlanView(
        plan=seen,
        steps=next_steps(seen),
        by_hand=by_hand,
        waiting=waiting,
        unsaved=unsaved,
        unfinished={i.id: cut[i.id].branch for i in seen.items if i.id in cut and i.state == TODO},
    )


def save_plan(repo: Path, ledger: TicketLedger, path: Path) -> list[str]:
    """Write what the ledger knows into the plan's file, for the people who share it.

    Returns:
        The ids whose row changed.
    """
    view = read_plan(repo, ledger, path)
    changed = save_states(view.plan.path, view.unsaved, taken_by=TAKEN_BY)
    tickets = _latest_tickets(ledger, plan_key(repo, view.plan))
    for item_id in changed:
        if view.unsaved[item_id] == DONE:
            ledger.update_ticket_metadata(tickets[item_id].ticket_id, {_SAVED_KEY: True})
    return changed


def choose_items(view: PlanView, wanted: Sequence[str]) -> list[WorkItem]:
    """Return the items to start: the *wanted* ones, or all that can start now.

    Raises:
        WorkPlanError: A wanted item cannot start; the message says what it waits for.
    """
    wrong = wrong_answers(view.plan)
    if not wanted:
        return [item for item in view.steps.start if not wrong.keys() & set(item.needs)]
    chosen: list[WorkItem] = []
    for item_id in dict.fromkeys(wanted):
        item = view.plan.item(item_id)
        if item.state != TODO:
            raise WorkPlanError(f"{item_id} is {item.state}, so it cannot start.")
        if view.plan.idea is not None:
            raise WorkPlanError(f"{item_id} cannot start: {idea_says(view.plan.idea)}")
        missing = waits_for(view.plan, item)
        if missing:
            raise WorkPlanError(f"{item_id} waits for {_named(view.plan, missing)}.")
        for need in item.needs:
            if need in wrong:
                raise WorkPlanError(f"{item_id} cannot start: {wrong[need]}.")
        others = [
            other.id
            for other in (*view.steps.doing, *chosen)
            if places_overlap(item.touches, other.touches)
        ]
        if others:
            raise WorkPlanError(
                f"{item_id} would edit the same place as {', '.join(others)}. "
                "Start it once that has landed."
            )
        chosen.append(item)
    return chosen


def idea_says(idea: Idea) -> str:
    """Say in one sentence why *idea* holds its plan back."""
    if idea.choice:
        return f"{idea.path.name} says not to build it ({idea.choice})."
    return f'{idea.path.name} waits for an answer from {idea.owner}: "{IDEA_QUESTION}"'


def _named(plan: WorkPlan, needs: list[str]) -> str:
    questions = {d.id: d for d in plan.decisions}
    parts = []
    for need in needs:
        question = questions.get(need)
        if question is None:
            parts.append(need)
        else:
            who = question.person or question.role
            parts.append(f'{need}, an answer from {who}: "{question.question}"')
    return "; ".join(parts)


def item_draft(
    plan: WorkPlan, item: WorkItem, key: str, *, budget: TicketBudget | None = None
) -> TicketDraft:
    """Return the ticket that carries out *item*, limited by *budget*."""
    finished = {i.id: i.command for i in plan.items if i.state == DONE and i.command}
    metadata: dict[str, Any] = {
        PLAN_ITEM_KEY: {"plan": key, "item": item.id},
        **earlier_checks(key, item.id, finished),
    }
    goal = brief(plan, item)
    if item.command:
        metadata[CHECK_COMMAND_KEY] = item.command
        goal += _RULES.format(command=item.command)
    if metadata[EARLIER_CHECKS_KEY]["checks"]:
        goal += _EARLIER.format(names=", ".join(metadata[EARLIER_CHECKS_KEY]["checks"]))
    title = f"{item.id}: {item.outcome}"
    return TicketDraft(
        title=title if len(title) <= 100 else title[:97].rstrip() + "...",
        goal=goal,
        kind=TicketKind.IMPLEMENT,
        scope_globs=_globs(item.touches),
        risk_level=RiskLevel.MEDIUM,
        budget=budget or TicketBudget(),
        metadata=metadata,
    )


def _globs(touches: Sequence[str]) -> list[str]:
    """Return the scope of a list of places: a folder and everything in it, or a file."""
    globs: list[str] = []
    for place in touches:
        name = place.strip("/")
        if name in ("", "."):
            return ["**"]
        globs += [f"{name}/**"] if place.endswith("/") else [name, f"{name}/**"]
    return globs or ["**"]


def item_groups(items: Sequence[WorkItem], limit: int) -> list[list[WorkItem]]:
    """Split *items* into inputs that run one after the other.

    Items with a command share an input, so their agents run together, at most
    *limit* each. An item checked by hand goes alone: its ticket is checked with
    the folder's whole check, which another unfinished item could break.
    """
    size = max(1, limit)
    checked = [item for item in items if item.command]
    groups = [checked[i : i + size] for i in range(0, len(checked), size)]
    return groups + [[item] for item in items if not item.command]


async def route_items(
    build_router: Callable[[TicketPlannerFn], SuperAgentRouter],
    repo: Path,
    plan: WorkPlan,
    items: Sequence[WorkItem],
    unfinished: Mapping[str, Ticket] | None = None,
) -> RouteResult:
    """Admit *items* as the tickets of one input. The plan is the split: no model runs.

    Args:
        build_router: Builds the router around the planner it is given.
        repo: The folder the plan is about.
        plan: The plan, for the decisions each ticket carries.
        items: One group of :func:`item_groups`.
        unfinished: The ticket an item's earlier agent was cut short on, by item. The
            new agent continues from its work.
    """
    key = plan_key(repo, plan)
    drafts: list[TicketDraft] = []

    async def _from_plan(
        _input: ProjectInput, _context: ProjectContextSnapshot, _limit: int
    ) -> list[TicketDraft]:
        return drafts

    router = build_router(_from_plan)
    budget = TicketBudget(
        max_iterations=router._default_ticket_max_iterations,
        max_tokens=router._default_ticket_max_tokens,
    )
    for item in items:
        draft = item_draft(plan, item, key, budget=budget)
        cut = (unfinished or {}).get(item.id)
        if cut is not None:
            draft.metadata[RESUME_FROM_KEY] = cut.metadata["partial_commit"]
            draft.goal += _CONTINUE.format(why=cut.blocked_reason)
        drafts.append(draft)
    names = ", ".join(item.id for item in items)
    return await router.route_input(
        f"{names} of {key}",
        source="cli",
        idempotency_key=f"plan:{key}#{names}:{uuid.uuid4().hex[:8]}",
        metadata={"plan": key, "plan_items": [item.id for item in items]},
    )


async def already_passing(
    repo: Path,
    plan: WorkPlan,
    items: Sequence[WorkItem],
    *,
    revision: str,
    sandbox_config: SandboxConfig | None,
    thread_network: str = "off",
    sandbox_factory: Callable[[SandboxConfig], Sandbox] | None = None,
) -> list[str]:
    """Return the items whose command passes on the code as it is now.

    Such a check cannot show that the work was done: the work exists already, or
    the command does not test it. A person decides which before an agent starts.
    """
    key = plan_key(repo, plan)
    passing = []
    for item in items:
        if not item.command:
            continue
        draft = item_draft(plan, item, key)
        result = await verify_patch_independently(
            repo_root=repo,
            base_revision=revision,
            patch="",
            ticket=Ticket(parent_input_id="plan", title=draft.title, goal=draft.goal),
            verify_command=item.command,
            sandbox_config=sandbox_config,
            sandbox_factory=sandbox_factory,
            thread_network=thread_network,
            allow_empty=True,
        )
        if result.passed:
            passing.append(item.id)
    return passing


@dataclass
class PlanRun:
    """What one run over a plan did."""

    ticket_ids: list[str] = field(default_factory=list)
    started: list[str] = field(default_factory=list)
    already_passing: list[str] = field(default_factory=list)
    """Items left alone because their check passes before any work."""
    saved: list[str] = field(default_factory=list)
    """Items whose row of the plan's file changed."""


async def run_plan(
    repo: Path,
    ledger: TicketLedger,
    path: Path,
    wanted: Sequence[str] = (),
    *,
    build_router: Callable[[TicketPlannerFn], SuperAgentRouter],
    dispatcher: SuperAgentDispatcher,
    limit: int,
    sandbox_config: SandboxConfig | None,
    thread_network: str = "off",
    sandbox_factory: Callable[[SandboxConfig], Sandbox] | None = None,
    target: str = "HEAD",
    even_if_passing: bool = False,
    keep_going: bool = False,
    from_scratch: bool = False,
) -> PlanRun:
    """Start work items, wait for their agents, and write the result into the plan.

    Args:
        repo: The folder the plan is about.
        ledger: Where the tickets are kept.
        path: The plan, or the folder that holds it.
        wanted: The items to start; empty means all that can start now.
        build_router: Builds a router around the planner it is given.
        dispatcher: Runs the agents, checks their changes and lands them.
        limit: The most items that go into one input.
        sandbox_config: Where the items' commands run before any work.
        thread_network: The network those commands get, as threads do.
        sandbox_factory: A sandbox for tests.
        target: The branch the work starts from.
        even_if_passing: Start an item whose check passes already.
        keep_going: Once the work has landed, start what it made possible, until
            nothing more can start. Each item is started at most once.
        from_scratch: Ignore the work of an agent that a limit cut short.

    Raises:
        WorkPlanError: The plan cannot be used, or a wanted item cannot start.
    """
    run = PlanRun()
    try:
        while True:
            view = read_plan(repo, ledger, path)
            seen = {*run.started, *run.already_passing}
            items = [i for i in choose_items(view, wanted) if i.id not in seen]
            if items and not even_if_passing:
                passing = await already_passing(
                    repo,
                    view.plan,
                    items,
                    revision=await dispatcher.worktree_manager.revision(target),
                    sandbox_config=sandbox_config,
                    sandbox_factory=sandbox_factory,
                    thread_network=thread_network,
                )
                run.already_passing += passing
                items = [item for item in items if item.id not in passing]
            if not items:
                break
            for group in item_groups(items, limit):
                # Read again: what an earlier group finished is checked from now on.
                plan = read_plan(repo, ledger, path).plan
                cut = {} if from_scratch else unfinished_work(repo, ledger, plan)
                route = await route_items(build_router, repo, plan, group, cut)
                run.started += [item.id for item in group]
                run.ticket_ids += [ticket.ticket_id for ticket in route.tickets]
                if route.admitted_ids:
                    await dispatcher.run_until_idle(parent_input_id=route.project_input.input_id)
            if not keep_going:
                break
            wanted = ()
    finally:
        if run.started:
            run.saved = save_plan(repo, ledger, path)
    return run


__all__ = [
    "PLAN_ITEM_KEY",
    "TAKEN_BY",
    "PlanRun",
    "PlanView",
    "already_passing",
    "choose_items",
    "idea_says",
    "item_draft",
    "item_groups",
    "plan_key",
    "read_plan",
    "route_items",
    "run_plan",
    "save_plan",
]
