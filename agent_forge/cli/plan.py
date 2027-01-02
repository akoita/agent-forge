"""`agent-forge plan`: what a plan waits for, and start its work items."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click

from agent_forge.cli._console import console, err_console
from agent_forge.config import load_config

if TYPE_CHECKING:
    from agent_forge.orchestration.plan_intake import PlanView
    from agent_forge.orchestration.work_plan import NextSteps

_MOST_QUESTIONS = 3


def _say(text: str) -> None:
    console.print(text, markup=False, highlight=False, soft_wrap=True)


def _fail(message: object) -> None:
    err_console.print(str(message), markup=False, style="red", soft_wrap=True)
    sys.exit(1)


@click.group("plan")
def plan_group() -> None:
    """Work from a plan: see what comes next, and start coding agents on it."""


def _options(command: Any) -> Any:
    for option in (
        click.argument("path", type=click.Path(exists=True, path_type=Path)),
        click.option("--repo", default=".", type=click.Path(exists=True, file_okay=False)),
        click.option("--ledger-dir", type=click.Path(file_okay=False, path_type=Path)),
        click.option(
            "--output-format",
            default="text",
            type=click.Choice(["text", "json"], case_sensitive=False),
        ),
    ):
        command = option(command)
    return command


@plan_group.command("next")
@_options
@click.option("--save", is_flag=True, help="Write what agents have done into the plan's file.")
def plan_next(
    path: Path, repo: str, ledger_dir: Path | None, output_format: str, save: bool
) -> None:
    """Say who must decide what, and which work can start. No model is used.

    PATH is the plan, or the folder that holds it.
    """
    from agent_forge.orchestration.plan_intake import read_plan, save_plan
    from agent_forge.orchestration.super_agent_store import load_super_ledger
    from agent_forge.orchestration.work_plan import WorkPlanError

    ledger, _dir = load_super_ledger(repo, ledger_dir=ledger_dir, config=load_config())
    try:
        if save:
            save_plan(Path(repo), ledger, path)
        view = read_plan(Path(repo), ledger, path)
    except (WorkPlanError, OSError) as exc:
        _fail(exc)
    if output_format.lower() == "json":
        click.echo(json.dumps(view.to_dict(), indent=2, ensure_ascii=False))
        return
    _render_view(view)


def _questions(steps: NextSteps) -> list[str]:
    lines = []
    for entry in steps.decide[:_MOST_QUESTIONS]:
        who = entry["person"] or entry["role"]
        lines.append(f"  {entry['id']}  {who} ({entry['role']}): {entry['question']}")
        lines.append(f"      Recommended: {entry['recommended'] or 'none, this one is theirs'}")
        if entry["blocks"]:
            lines.append(f"      Holds up: {', '.join(entry['blocks'])}")
    if len(steps.decide) > _MOST_QUESTIONS:
        lines.append(f"  {len(steps.decide) - _MOST_QUESTIONS} more can wait.")
    return lines


def _render_view(view: PlanView) -> None:
    from agent_forge.orchestration.work_plan import wrong_answers

    if view.plan.idea is not None and view.plan.idea.choice:
        _say(f"Not built: {view.plan.idea.choice} ({view.plan.idea.path.name}).")
        return
    steps = view.steps
    shown = {i.id for i in view.by_hand} | {item.id for item, _id, _why in view.waiting}
    together = ", at the same time" if len(steps.start) > 1 else ""
    blocks = {
        "Fix first:": [f"  {problem}" for problem in wrong_answers(view.plan).values()],
        "Waiting for an answer:": _questions(steps),
        "Landed, check by hand and then mark it Done:": [
            f"  {item.id}  {item.check}" for item in view.by_hand
        ],
        "Waiting for you (`agent-forge super inbox`):": [
            f"  {item.id}  {item.outcome}\n      {ticket_id}: {why}"
            for item, ticket_id, why in view.waiting
        ],
        "Being done:": [
            f"  {i.id}  {i.outcome} ({i.taken_by or 'Agent Forge'})"
            for i in steps.doing
            if i.id not in shown
        ],
        f"Can start now{together}:": [
            f"  {i.id}  {i.outcome}\n      Done when: {i.check}"
            + (
                f"\n      Continues the unfinished work on {view.unfinished[i.id]}"
                if i.id in view.unfinished
                else ""
            )
            for i in steps.start
        ],
        "Ready, but would edit the same place as other work:": [
            f"  {item.id}  after {', '.join(after)}: {item.outcome}" for item, after in steps.hold
        ],
    }
    text = "\n\n".join("\n".join([title, *lines]) for title, lines in blocks.items() if lines)
    _say(text or "Nothing waits. Add the next work to the plan.")
    if view.unsaved:
        _say(
            f"\nNot in the plan's file yet: {', '.join(view.unsaved)}. "
            "`agent-forge plan next --save` writes it."
        )


@plan_group.command("start")
@_options
@click.argument("items", nargs=-1)
@click.option("--dry-run", is_flag=True, help="Print each agent's task and start nothing.")
@click.option("--keep-going", is_flag=True, help="When work lands, start what it made possible.")
@click.option(
    "--even-if-passing", is_flag=True, help="Start an item whose check passes before any work."
)
@click.option(
    "--from-scratch", is_flag=True, help="Ignore the work of an agent that a limit cut short."
)
@click.option("--verify-command", default=None, help="The project's whole check.")
@click.option(
    "--auto-integrate/--no-auto-integrate",
    default=None,
    help="Merge verified work into the current branch without asking.",
)
@click.option("--max-workers", type=int, default=None, help="Most agents at the same time.")
@click.option("--provider", default=None, help="LLM provider override.")
@click.option("--model", default=None, help="LLM model override.")
@click.option(
    "--sandbox-backend",
    default=None,
    type=click.Choice(
        ["docker", "bwrap", "seatbelt", "native", "auto", "remote"], case_sensitive=False
    ),
    help="Sandbox backend for the agents and the checks.",
)
@click.option(
    "--max-cost", default=None, type=float, help="USD cap for each attempt at an item (estimate)."
)
def plan_start(
    path: Path,
    repo: str,
    ledger_dir: Path | None,
    output_format: str,
    items: tuple[str, ...],
    dry_run: bool,
    keep_going: bool,
    even_if_passing: bool,
    from_scratch: bool,
    verify_command: str | None,
    auto_integrate: bool | None,
    max_workers: int | None,
    provider: str | None,
    model: str | None,
    sandbox_backend: str | None,
    max_cost: float | None,
) -> None:
    """Give work items to coding agents: ``agent-forge plan start PATH B1 B2``.

    Without ITEMS, everything that can start now starts. An item that waits for
    an answer never starts. Each agent works in its own copy, and its change
    lands only when the item's command passes on a clean copy.
    """
    from agent_forge.agent.runner import build_sandbox_config
    from agent_forge.cli.run_support import _build_cli_overrides
    from agent_forge.cli.super_agent import (
        _build_super_dispatcher,
        _render_super_tickets_table,
        _super_tickets_need_attention,
    )
    from agent_forge.orchestration.folder_lock import holding_folder
    from agent_forge.orchestration.plan_intake import (
        choose_items,
        item_draft,
        plan_key,
        read_plan,
        run_plan,
    )
    from agent_forge.orchestration.super_agent_store import build_super_router, load_super_ledger

    overrides = _build_cli_overrides(
        model=model,
        provider=provider,
        max_iterations=None,
        max_cost=max_cost,
        sandbox_backend=sandbox_backend.lower() if sandbox_backend else None,
    )
    cfg = load_config(cli_overrides=overrides or None)
    root = Path(repo)
    ledger, resolved_dir = load_super_ledger(repo, ledger_dir=ledger_dir, config=cfg)
    try:
        if dry_run:
            view = read_plan(root, ledger, path)
            key = plan_key(root, view.plan)
            goals = [item_draft(view.plan, i, key).goal for i in choose_items(view, items)]
            _say("\n\n---\n\n".join(goals) or "Nothing can start now.")
            return
        with holding_folder(resolved_dir):
            dispatcher, _bus = _build_super_dispatcher(
                repo,
                ledger,
                cfg,
                max_workers=max_workers,
                verify_command=verify_command,
                auto_integrate=auto_integrate,
                provider_override=provider,
            )
            result = asyncio.run(
                run_plan(
                    root,
                    ledger,
                    path,
                    items,
                    build_router=lambda planner: build_super_router(
                        repo,
                        ledger,
                        config=cfg,
                        planner_fn=planner,
                        verify_command=verify_command,
                    ),
                    dispatcher=dispatcher,
                    limit=cfg.super_agent.max_tickets_per_input,
                    sandbox_config=build_sandbox_config(cfg, repo_path=repo),
                    thread_network=cfg.super_agent.thread_network,
                    even_if_passing=even_if_passing,
                    keep_going=keep_going,
                    from_scratch=from_scratch,
                )
            )
        view = read_plan(root, ledger, path)
    except (RuntimeError, ValueError, OSError) as exc:
        _fail(exc)

    tickets = [ledger.get_ticket(i).model_dump(mode="json") for i in result.ticket_ids]
    if output_format.lower() == "json":
        click.echo(
            json.dumps(
                {
                    "started": result.started,
                    "already_passing": result.already_passing,
                    "saved": result.saved,
                    "tickets": tickets,
                    "next": view.to_dict(),
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        for item_id in result.already_passing:
            _say(
                f"{item_id} was not started: its check passes already. Mark it Done, give it "
                "a check that fails today, or add --even-if-passing."
            )
        if tickets:
            _render_super_tickets_table(tickets, "Work items")
        elif not result.already_passing:
            _say("Nothing can start now.")
        if result.saved:
            _say(f"Updated in {view.plan.path}: {', '.join(result.saved)}. Commit it to share it.")
        _say("")
        _render_view(view)
    if _super_tickets_need_attention(tickets):
        err_console.print(
            "Some work failed or needs you. See `agent-forge super inbox` to answer it."
        )
        sys.exit(1)
