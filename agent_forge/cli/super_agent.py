"""`agent-forge super`: Super-Agent tickets."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click
from rich.markup import escape
from rich.table import Table

from agent_forge.config import ForgeConfig, load_config

if TYPE_CHECKING:
    from typing import Literal

from agent_forge.cli._console import console, err_console
from agent_forge.cli.run_support import _build_approval_gate, _build_cli_overrides, _load_spec

# ---------------------------------------------------------------------------
# super
# ---------------------------------------------------------------------------


def _build_super_dispatcher(
    repo: str,
    ledger: Any,
    cfg: ForgeConfig,
    *,
    max_workers: int | None = None,
    verify_command: str | None = None,
    auto_integrate: bool | None = None,
    merge_strategy: Literal["merge", "rebase"] | None = None,
    target_branch: str | None = None,
    provider_override: str | None = None,
    build_worker: bool = True,
) -> Any:
    from agent_forge.orchestration.super_agent_runtime import build_super_dispatcher

    return build_super_dispatcher(
        repo,
        ledger,
        cfg,
        approval_gate=_build_approval_gate(cfg.super_agent.approval_mode),
        max_workers=max_workers,
        verify_command=verify_command,
        auto_integrate=auto_integrate,
        merge_strategy=merge_strategy,
        target_branch=target_branch,
        provider_override=provider_override,
        build_worker=build_worker,
    )


def _super_tickets_need_attention(tickets: list[dict[str, Any]]) -> bool:
    """Return True when any ticket failed or waits on a human decision."""
    return any(item.get("state") in {"failed", "blocked_on_human"} for item in tickets)


def _render_super_tickets_table(tickets: list[dict[str, Any]], title: str) -> None:
    if not tickets:
        console.print("[dim]No Super-Agent tickets recorded.[/dim]")
        return
    table = Table(title=title)
    table.add_column("Ticket", style="cyan")
    table.add_column("State", style="green")
    table.add_column("Kind")
    table.add_column("Risk")
    table.add_column("Title")
    table.add_column("Scope")
    for item in tickets:
        table.add_row(
            str(item.get("ticket_id", "")),
            str(item.get("state", "")),
            str(item.get("kind", "")),
            str(item.get("risk_level", "")),
            str(item.get("title", "")),
            ", ".join(item.get("scope_globs") or []) or "*",
        )
    console.print(table)
    # Show why a ticket stopped, so users need not dig through the ledger JSON.
    for item in tickets:
        reason = str(item.get("blocked_reason") or "").strip()
        if reason and item.get("state") in {"failed", "blocked_on_human"}:
            console.print(
                f"[yellow]{item.get('ticket_id', '')}[/yellow] {item.get('state')}: {reason}",
                soft_wrap=True,
            )


def _render_spec(report: dict[str, Any] | None) -> None:
    """Print how each ticket did against the approved spec, and what a person checks."""
    if report is None:
        return
    lines = [
        f"{ticket_id} {line}" for ticket_id, found in report["tickets"].items() for line in found
    ]
    lines += [f"Check by hand: {item['id']}: {item['requirement']}" for item in report["by_hand"]]
    for line in lines or [f"Spec: {report['title']} ({report['digest'][:12]})"]:
        console.print(line, soft_wrap=True, markup=False)


@click.group("super")
def super_group() -> None:
    """Orchestrate multi-ticket project inputs via the Super-Agent engine."""


@super_group.command("run")
@click.argument("prompt")
@click.option(
    "--repo",
    default=".",
    type=click.Path(exists=True, file_okay=False),
    help="Git repository to work in (default: current directory).",
)
@click.option(
    "--ledger-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Ticket ledger directory (default: super_agent.ledger_dir, else per repo).",
)
@click.option(
    "--admission-mode",
    type=click.Choice(["guarded", "strict", "auto"], case_sensitive=False),
    default=None,
    help="guarded asks before high-risk tickets, strict before any change, auto admits "
    "the rest (destructive work always asks).",
)
@click.option("--max-workers", type=int, default=None, help="Tickets worked on at once.")
@click.option(
    "--verify-command",
    default=None,
    help="Check that proves the work, for example 'python -m pytest -q'.",
)
@click.option(
    "--spec",
    "spec_file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="An approved change spec. Every ticket is held to its acceptance checks.",
)
@click.option(
    "--spec-digest",
    default=None,
    metavar="SHA256",
    help="The digest you approved. Nothing is planned if --spec has another one.",
)
@click.option(
    "--auto-integrate/--no-auto-integrate",
    default=None,
    help="Merge verified tickets into the target branch without asking.",
)
@click.option("--plan-only", is_flag=True, help="Route and admit tickets without running workers.")
@click.option(
    "--idempotency-key",
    default=None,
    help="Reuse the earlier result when the same key is sent again.",
)
@click.option("--provider", default=None, help="LLM provider override.")
@click.option("--model", default=None, help="LLM model override.")
@click.option(
    "--sandbox-backend",
    default=None,
    type=click.Choice(
        ["docker", "bwrap", "seatbelt", "native", "auto", "remote"], case_sensitive=False
    ),
    help="Sandbox backend for ticket workers.",
)
@click.option(
    "--max-cost",
    default=None,
    type=float,
    help="USD cap for each ticket attempt (estimate).",
)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    help="Print a table (text) or the full state (json).",
)
def super_run(
    prompt: str,
    repo: str,
    ledger_dir: Path | None,
    admission_mode: str | None,
    max_workers: int | None,
    verify_command: str | None,
    spec_file: Path | None,
    spec_digest: str | None,
    auto_integrate: bool | None,
    plan_only: bool,
    idempotency_key: str | None,
    provider: str | None,
    model: str | None,
    sandbox_backend: str | None,
    max_cost: float | None,
    output_format: str,
) -> None:
    """Split a project prompt into tickets and work on them in parallel worktrees."""
    from agent_forge.git_freshness import check_branch
    from agent_forge.orchestration.event_stream import JournalEventSink
    from agent_forge.orchestration.events import EventBus
    from agent_forge.orchestration.folder_lock import holding_folder
    from agent_forge.orchestration.super_agent_store import (
        build_super_router,
        load_super_ledger,
        serialize_super_state,
    )
    from agent_forge.orchestration.super_spec import report_spec

    spec = _load_spec(spec_file, spec_digest, repo, None)
    overrides = _build_cli_overrides(
        model=model,
        provider=provider,
        max_iterations=None,
        max_cost=max_cost,
        sandbox_backend=sandbox_backend.lower() if sandbox_backend else None,
    )
    cfg = load_config(cli_overrides=overrides or None)
    ledger, resolved_dir = load_super_ledger(repo, ledger_dir=ledger_dir, config=cfg)
    bus = EventBus()
    normalized_mode: Literal["guarded", "strict", "auto"] | None = (
        admission_mode.lower()  # type: ignore[assignment]
        if admission_mode
        else None
    )
    router = build_super_router(
        repo,
        ledger,
        config=cfg,
        admission_mode=normalized_mode,
        event_bus=bus,
        verify_command=verify_command,
    )

    if cfg.super_agent.check_remote and not plan_only:
        notice = check_branch(Path(repo)).sentence()
        if notice:
            err_console.print(f"[yellow]{escape(notice)}[/yellow]")

    async def _run() -> dict[str, Any]:
        sink = JournalEventSink()
        await sink.attach(bus)
        try:
            route = await router.route_input(
                prompt, source="cli", idempotency_key=idempotency_key, spec=spec
            )
            if not plan_only and route.admitted_ids:
                dispatcher, _disp_bus = _build_super_dispatcher(
                    repo,
                    ledger,
                    cfg,
                    max_workers=max_workers,
                    verify_command=verify_command,
                    auto_integrate=auto_integrate,
                    provider_override=provider,
                    build_worker=True,
                )
                await dispatcher.run_until_idle(parent_input_id=route.project_input.input_id)
        finally:
            await sink.detach(bus)
        state = serialize_super_state(ledger, resolved_dir)
        state["input_id"] = route.project_input.input_id
        state["admitted_ids"] = list(route.admitted_ids)
        state["blocked_ids"] = list(route.blocked_ids)
        input_meta = ledger.get_input(route.project_input.input_id).metadata
        state["input_check"] = input_meta.get("input_check")
        state["spec"] = report_spec(ledger, route.project_input.input_id)
        record = input_meta.get("planner") or {}
        state["planner"] = {
            key: record.get(key)
            for key in (
                "planner",
                "model",
                "prompt_tokens",
                "completion_tokens",
                "cost_usd",
                "fallback_reason",
                "split_merged",
            )
            if key in record
        }
        return state

    try:
        with holding_folder(resolved_dir):
            payload = asyncio.run(_run())
    except (RuntimeError, ValueError) as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)

    if output_format.lower() == "json":
        click.echo(json.dumps(payload, indent=2))
        return
    console.print(
        f"[bold]Super-Agent Input:[/bold] {payload['input_id']} "
        f"(admitted={len(payload['admitted_ids'])}, blocked={len(payload['blocked_ids'])})"
    )
    # Show this input's tickets only; `super status` lists the whole ledger.
    input_tickets = [
        item for item in payload["tickets"] if item.get("parent_input_id") == payload["input_id"]
    ]
    _render_super_tickets_table(input_tickets, "Super-Agent Tickets")
    _render_spec(payload["spec"])
    whole = payload.get("input_check") or {}
    if whole:
        colour = "green" if whole.get("passed") else "red"
        console.print(f"[{colour}]Whole check:[/{colour}] {whole.get('summary', '')}")
    if _super_tickets_need_attention(input_tickets) or whole.get("passed") is False:
        err_console.print(
            "Some tickets failed or need you. See `agent-forge super inbox` to resolve them."
        )
        sys.exit(1)


@super_group.command("intake")
@click.option("--repo", default=".", type=click.Path(exists=True, file_okay=False))
@click.option("--ledger-dir", type=click.Path(file_okay=False, path_type=Path), default=None)
@click.option(
    "--label", default=None, help="Issue label to read (default: super_agent.intake_label)."
)
@click.option("--github-repo", default=None, help="owner/name (default: the folder's origin).")
@click.option(
    "--admission-mode",
    type=click.Choice(["guarded", "strict", "auto"], case_sensitive=False),
    default=None,
)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def super_intake(
    repo: str,
    ledger_dir: Path | None,
    label: str | None,
    github_repo: str | None,
    admission_mode: str | None,
    output_format: str,
) -> None:
    """Bring labelled GitHub issues into the ticket ledger, once each.

    Closing an issue cancels its tickets that have not started. Run it again at
    any time: issues already in the ledger are left alone.
    """
    from agent_forge.orchestration.folder_lock import FolderBusyError, holding_folder
    from agent_forge.orchestration.issue_intake import (
        IssueIntakeError,
        github_source_for_folder,
        sync_issues,
    )
    from agent_forge.orchestration.super_agent_store import build_super_router, load_super_ledger

    cfg = load_config()
    ledger, resolved_dir = load_super_ledger(repo, ledger_dir=ledger_dir, config=cfg)
    router = build_super_router(
        repo,
        ledger,
        config=cfg,
        admission_mode=admission_mode.lower() if admission_mode else None,  # type: ignore[arg-type]
    )
    wanted = label or cfg.super_agent.intake_label
    try:
        source = github_source_for_folder(Path(repo).resolve(), cfg, github_repo=github_repo)
        with holding_folder(resolved_dir):
            result = asyncio.run(
                sync_issues(
                    router,
                    source,
                    label=wanted,
                    incident_label=cfg.super_agent.incident_label,
                    verify_command=cfg.super_agent.verify_command,
                )
            )
    except (IssueIntakeError, FolderBusyError, ValueError) as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)
    if output_format.lower() == "json":
        click.echo(json.dumps(result.to_dict(), indent=2))
        return
    for number in result.incidents_without_check:
        console.print(
            f"[yellow]Issue #{number} is an incident and was left alone:[/yellow] its check "
            "must show a failing test, and no verify command is set. Set "
            "super_agent.verify_command and run the intake again."
        )
    for item in result.created:
        console.print(
            f"Issue #{item['number']}{' (incident)' if item.get('incident') else ''}: "
            f"{len(item['ticket_ids'])} ticket(s), "
            f"{len(item['admitted_ids'])} admitted, {len(item['blocked_ids'])} waiting on you."
        )
    if result.cancelled_ticket_ids:
        console.print(f"Cancelled {len(result.cancelled_ticket_ids)} ticket(s) of closed issues.")
    console.print(
        f"[bold]Label '{wanted}':[/bold] {len(result.created)} new, "
        f"{len(result.already_known)} already in the ledger."
    )


@super_group.command("report")
@click.option("--repo", default=".", type=click.Path(exists=True, file_okay=False))
@click.option("--ledger-dir", type=click.Path(file_okay=False, path_type=Path), default=None)
@click.option("--github-repo", default=None, help="owner/name (default: the folder's origin).")
@click.option("--yes", is_flag=True, help="Post every comment without asking, as in a schedule.")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def super_report(
    repo: str,
    ledger_dir: Path | None,
    github_repo: str | None,
    yes: bool,
    output_format: str,
) -> None:
    """Report each intake issue's result on the issue, in one comment kept up to date.

    Shows each comment and asks before it posts. With nobody at the terminal it
    posts nothing unless you pass --yes, and exits 1 when comments are waiting.
    """
    from agent_forge.orchestration.folder_lock import FolderBusyError, holding_folder
    from agent_forge.orchestration.issue_intake import IssueIntakeError, github_source_for_folder
    from agent_forge.orchestration.super_agent_store import load_super_ledger
    from agent_forge.super_agent.issue_report import draft_reports, post_report
    from agent_forge.super_agent.result_facts import review_policy
    from agent_forge.super_agent.thread_pr import IssueComments, PullRequestError
    from agent_forge.visible_text import quoted_lines

    cfg = load_config()
    folder = Path(repo).resolve()
    done: dict[str, list[int]] = {"created": [], "updated": [], "declined": [], "waiting": []}
    asks = sys.stdin.isatty() and not yes
    try:
        source = github_source_for_folder(folder, cfg, github_repo=github_repo)
        ledger, resolved_dir = load_super_ledger(repo, ledger_dir=ledger_dir, config=cfg)
        drafts, unchanged = draft_reports(
            ledger, source.repo, project_folder=folder, policy=review_policy(folder)
        )
        approved = []
        for draft in drafts:
            if yes:
                approved.append(draft)
                continue
            action = "Update the comment" if draft.comment_id else "Post this comment"
            click.echo("\n".join(["", *quoted_lines(draft.body.rstrip()), ""]), err=True)
            if not asks:
                done["waiting"].append(draft.number)
            elif click.confirm(f"{action} on {draft.url}?", default=False, err=True):
                approved.append(draft)
            else:
                done["declined"].append(draft.number)
        if approved:
            comments = IssueComments(source.repo, api_url=cfg.super_agent.github_api_url)
            with holding_folder(resolved_dir):
                ledger, _dir = load_super_ledger(repo, ledger_dir=ledger_dir, config=cfg)
                for draft in approved:
                    done[asyncio.run(post_report(ledger, comments, draft))].append(draft.number)
    except (IssueIntakeError, PullRequestError, FolderBusyError) as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)
    if output_format.lower() == "json":
        click.echo(json.dumps({**done, "unchanged": unchanged}, indent=2))
    else:
        console.print(
            f"Reported on {len(done['created'])} new and {len(done['updated'])} updated "
            f"issue(s); {len(unchanged)} unchanged, {len(done['declined'])} not posted."
        )
    if done["waiting"]:
        err_console.print(
            f"{len(done['waiting'])} comment(s) wait for your approval. Run this in a terminal "
            "to read and post them, or pass --yes to post without asking."
        )
        sys.exit(1)


@super_group.command("status")
@click.option("--repo", default=".", type=click.Path(exists=True, file_okay=False))
@click.option("--ledger-dir", type=click.Path(file_okay=False, path_type=Path), default=None)
@click.option("--state", "state_filter", default=None)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def super_status(
    repo: str,
    ledger_dir: Path | None,
    state_filter: str | None,
    output_format: str,
) -> None:
    """Show persisted Super-Agent ticket DAG state and counters."""
    from agent_forge.orchestration.super_agent_store import load_super_ledger, serialize_super_state

    cfg = load_config()
    ledger, resolved_dir = load_super_ledger(repo, ledger_dir=ledger_dir, config=cfg)
    payload = serialize_super_state(ledger, resolved_dir)
    if state_filter:
        wanted = state_filter.strip().lower()
        payload["tickets"] = [t for t in payload["tickets"] if t["state"] == wanted]
    if output_format.lower() == "json":
        click.echo(json.dumps(payload, indent=2))
        return
    _render_super_tickets_table(payload["tickets"], "Super-Agent Status")


@super_group.command("assign")
@click.argument("item_id")
@click.argument("owners", nargs=-1)
@click.option("--repo", default=".", type=click.Path(exists=True, file_okay=False))
@click.option("--ledger-dir", type=click.Path(file_okay=False, path_type=Path), default=None)
def super_assign(item_id: str, owners: tuple[str, ...], repo: str, ledger_dir: Path | None) -> None:
    """Set who owns an open item: ``agent-forge super assign ITEM_ID ben dee``.

    With no name the item is for anyone again. See the ids with
    ``agent-forge super inbox --team``.
    """
    from agent_forge.orchestration.person_queue import current_person
    from agent_forge.orchestration.super_agent_store import load_super_ledger
    from agent_forge.orchestration.team_queue import TeamQueueError, assign

    cfg = load_config()
    ledger, _resolved_dir = load_super_ledger(repo, ledger_dir=ledger_dir, config=cfg)
    try:
        now = assign(ledger, item_id, list(owners), by=None, by_name=current_person(cfg))
    except TeamQueueError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)
    console.print(f"{item_id} is now for {', '.join(now) if now else 'anyone'}.")


@super_group.command("inbox")
@click.option("--repo", default=".", type=click.Path(exists=True, file_okay=False))
@click.option("--ledger-dir", type=click.Path(file_okay=False, path_type=Path), default=None)
@click.option("--all", "include_resolved", is_flag=True, help="Include resolved Inbox items.")
@click.option(
    "--person", default=None, help="Show this person's queue (default: super_agent.person)."
)
@click.option("--everyone", is_flag=True, help="Show every open item, whoever it waits on.")
@click.option("--team", is_flag=True, help="The team's queue: every open item with its owners.")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def super_inbox(
    repo: str,
    ledger_dir: Path | None,
    include_resolved: bool,
    person: str | None,
    everyone: bool,
    team: bool,
    output_format: str,
) -> None:
    """List what the Super-Agent waits on: your approvals, reviews and questions.

    With a person (``--person`` or ``super_agent.person``), only items they own
    or that nobody owns are listed. Answer one with ``agent-forge super approve``.
    """
    from agent_forge.orchestration.person_queue import (
        current_person,
        item_owners,
        person_queue,
    )
    from agent_forge.orchestration.super_agent_store import load_super_ledger

    cfg = load_config()
    ledger, _resolved_dir = load_super_ledger(repo, ledger_dir=ledger_dir, config=cfg)
    who = "" if everyone or team else (person if person is not None else current_person(cfg))
    if include_resolved:
        rows = [(item, "", item_owners(ledger, item)) for item in ledger.list_inbox()]
    else:
        rows = [(e.item, e.group, e.owners) for e in person_queue(ledger, who)]
    items = [
        {**item.model_dump(mode="json"), "group": group, "owners": list(owners)}
        for item, group, owners in rows
    ]
    if output_format.lower() == "json":
        click.echo(json.dumps({"person": who, "items": items}, indent=2))
        return
    if not items:
        console.print(
            f"[dim]Nothing waits on {who}.[/dim]" if who else "[dim]Nothing waits on anyone.[/dim]"
        )
        return
    table = Table(title=f"Waiting on {who}" if who else "Super-Agent Attention Inbox")
    table.add_column("Item ID", style="cyan")
    table.add_column("Group")
    table.add_column("For")
    table.add_column("Resolved")
    table.add_column("Tickets")
    table.add_column("Summary")
    for item in items:
        table.add_row(
            item["item_id"],
            item["group"] or item["kind"],
            escape(", ".join(item["owners"]) or "anyone"),
            "yes" if item["resolved"] else "no",
            ", ".join(item["ticket_ids"]),
            item["summary"],
        )
    console.print(table)


@super_group.command("approve")
@click.argument("item_id")
@click.option("--repo", default=".", type=click.Path(exists=True, file_okay=False))
@click.option("--ledger-dir", type=click.Path(file_okay=False, path_type=Path), default=None)
@click.option(
    "--decision",
    default="approve",
    type=click.Choice(["approve", "reject"], case_sensitive=False),
)
@click.option("--note", default="")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def super_approve(
    item_id: str,
    repo: str,
    ledger_dir: Path | None,
    decision: str,
    note: str,
    output_format: str,
) -> None:
    """Resolve a Super-Agent Attention Inbox escalation item."""
    from agent_forge.orchestration.folder_lock import FolderBusyError, holding_folder
    from agent_forge.orchestration.super_agent import AttentionBudget
    from agent_forge.orchestration.super_agent_kept import discard_kept_work
    from agent_forge.orchestration.super_agent_store import load_super_ledger, serialize_super_state

    cfg = load_config()
    ledger, resolved_dir = load_super_ledger(repo, ledger_dir=ledger_dir, config=cfg)
    normalized: Literal["approve", "reject"] = (
        "approve" if decision.lower() == "approve" else "reject"
    )
    try:
        with holding_folder(resolved_dir):
            updated = AttentionBudget().resolve_item(
                ledger, item_id, normalized, resolution_note=note
            )
            if normalized == "reject":
                updated = [discard_kept_work(Path(repo), ledger, ticket) for ticket in updated]
    except FolderBusyError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)
    except KeyError:
        err_console.print(f"[red]Inbox item not found:[/red] {item_id}")
        sys.exit(1)

    if output_format.lower() == "json":
        payload = serialize_super_state(ledger, resolved_dir)
        payload["transitioned_ids"] = [t.ticket_id for t in updated]
        click.echo(json.dumps(payload, indent=2))
        return
    console.print(
        f"[green]Resolved[/green] {item_id} ({normalized}); updated {len(updated)} ticket(s)."
    )


@super_group.command("integrate")
@click.option("--repo", default=".", type=click.Path(exists=True, file_okay=False))
@click.option("--ledger-dir", type=click.Path(file_okay=False, path_type=Path), default=None)
@click.option("--target", default=None, help="Target branch (defaults to current HEAD).")
@click.option(
    "--strategy",
    type=click.Choice(["merge", "rebase"], case_sensitive=False),
    default=None,
)
@click.option(
    "--ticket",
    "ticket_ids",
    multiple=True,
    help="Integrate only this ticket, even one no verifier checked. Repeat for more.",
)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def super_integrate(
    repo: str,
    ledger_dir: Path | None,
    target: str | None,
    strategy: str | None,
    ticket_ids: tuple[str, ...],
    output_format: str,
) -> None:
    """Integrate verified READY_FOR_REVIEW Super-Agent tickets in dependency order.

    Tickets that ran with no verify command are skipped unless named with --ticket.
    """
    from agent_forge.orchestration.folder_lock import FolderBusyError, holding_folder
    from agent_forge.orchestration.super_agent import TicketState
    from agent_forge.orchestration.super_agent_store import load_super_ledger, serialize_super_state

    cfg = load_config()
    ledger, resolved_dir = load_super_ledger(repo, ledger_dir=ledger_dir, config=cfg)
    chosen_strategy: Literal["merge", "rebase"] | None = (
        strategy.lower()  # type: ignore[assignment]
        if strategy
        else None
    )
    dispatcher, _bus = _build_super_dispatcher(
        repo,
        ledger,
        cfg,
        merge_strategy=chosen_strategy,
        target_branch=target,
        build_worker=False,
    )
    try:
        with holding_folder(resolved_dir):
            outcomes = asyncio.run(
                dispatcher.integrate_ready_tickets(
                    ticket_ids=list(ticket_ids) if ticket_ids else None
                )
            )
    except FolderBusyError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)
    integrated_ids = [
        o.ticket.ticket_id for o in outcomes if o.ticket.state == TicketState.INTEGRATED
    ]
    blocked_ids = [o.ticket.ticket_id for o in outcomes if o.ticket.state != TicketState.INTEGRATED]
    if output_format.lower() == "json":
        payload = serialize_super_state(ledger, resolved_dir)
        payload["integrated_ids"] = integrated_ids
        payload["blocked_ids"] = blocked_ids
        click.echo(json.dumps(payload, indent=2))
    else:
        console.print(
            f"[bold]Integrated:[/bold] {len(integrated_ids)} | "
            f"[yellow]Blocked:[/yellow] {len(blocked_ids)}"
        )
    if blocked_ids:
        sys.exit(1)
