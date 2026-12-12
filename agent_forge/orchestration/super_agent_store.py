"""Shared workspace store, serializer, and branch diff loader for Super-Agent surfaces."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.config import USER_CONFIG_DIR, ForgeConfig, load_config
from agent_forge.host_git import safe_git_argv
from agent_forge.orchestration.super_agent import (
    START_SNAPSHOT_KEY,
    AdmissionPolicy,
    AttentionBudget,
    SuperAgentRouter,
    Ticket,
    TicketLedger,
    TicketState,
)

if TYPE_CHECKING:
    from agent_forge.orchestration.events import EventBus
    from agent_forge.orchestration.super_agent import TicketPlannerFn

DEFAULT_SUPER_LEDGER_RELPATH = ".agent-forge/super-agent"
_TICKET_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_MAX_DIFF_FILES = 20
_MAX_FILE_BYTES = 262_144
_MAX_PATCH_CHARS = 65_536


def _git_env() -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", os.defpath),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    }


def _git_cmd(repo_root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(  # noqa: S603
        safe_git_argv(repo_root, "-c", f"core.hooksPath={os.devnull}", *args),
        cwd=repo_root,
        env=_git_env(),
        capture_output=True,
        timeout=15,
        check=False,
    )


def validate_ticket_id(ticket_id: str) -> str:
    """Validate *ticket_id* against safe identifier characters."""
    cleaned = ticket_id.strip()
    if not cleaned or ".." in cleaned or not _TICKET_ID_RE.match(cleaned):
        msg = f"Invalid ticket ID: {ticket_id!r}"
        raise ValueError(msg)
    return cleaned


def _default_ledger_dir(repo_root: Path) -> Path:
    digest = hashlib.sha256(str(repo_root).encode("utf-8")).hexdigest()[:10]
    return USER_CONFIG_DIR / "super-agent" / f"{repo_root.name}-{digest}"


def resolve_ledger_dir(
    repo_path: str | Path,
    ledger_dir: str | Path | None = None,
    config: ForgeConfig | None = None,
) -> Path:
    """Resolve the Super-Agent durable ledger directory for *repo_path*."""
    if ledger_dir is not None and str(ledger_dir).strip():
        return Path(ledger_dir).expanduser().resolve()
    cfg = config or load_config()
    configured = getattr(cfg.super_agent, "ledger_dir", "")
    if isinstance(configured, str) and configured.strip():
        return Path(configured).expanduser().resolve()
    return _default_ledger_dir(Path(repo_path).resolve()).resolve()


def load_super_ledger(
    repo_path: str | Path,
    *,
    ledger_dir: str | Path | None = None,
    config: ForgeConfig | None = None,
) -> tuple[TicketLedger, Path]:
    """Load and recover the durable :class:`TicketLedger` for *repo_path*."""
    resolved = resolve_ledger_dir(repo_path, ledger_dir=ledger_dir, config=config)
    return TicketLedger.recover(resolved), resolved


def build_super_router(
    repo_path: str | Path,
    ledger: TicketLedger,
    *,
    config: ForgeConfig | None = None,
    admission_mode: Literal["guarded", "strict", "auto"] | None = None,
    event_bus: EventBus | None = None,
    planner_fn: TicketPlannerFn | None = None,
    verify_command: str | None = None,
) -> SuperAgentRouter:
    """Construct a configured :class:`SuperAgentRouter` wired to *ledger*.

    Pass *planner_fn* to supply the tickets yourself. Otherwise
    ``super_agent.planner`` picks the LLM planner or the heuristic split.
    *verify_command* overrides ``super_agent.verify_command``: the planner asks
    for a check per ticket, and a split no ticket check can pass becomes one ticket.

    Raises:
        RuntimeError: ``super_agent.planner = "llm"`` and its provider has no key.
    """
    from agent_forge.orchestration.super_planner import build_default_planner

    cfg = config or load_config()
    sa = cfg.super_agent
    verify = sa.verify_command if verify_command is None else verify_command
    if planner_fn is None:
        planner_fn = build_default_planner(cfg, verify_command=verify)
    mode = admission_mode or sa.admission_mode
    admission = AdmissionPolicy(mode=mode, max_total_tokens=sa.max_total_tokens)
    attention = AttentionBudget(
        max_active_interrupts=sa.max_active_interrupts,
        window_seconds=sa.interrupt_window_seconds,
        max_interrupts_per_window=sa.max_interrupts_per_window,
    )
    return SuperAgentRouter(
        repo_path=repo_path,
        ledger=ledger,
        admission=admission,
        attention_budget=attention,
        event_bus=event_bus,
        planner_fn=planner_fn,
        max_tickets_per_input=sa.max_tickets_per_input,
        default_ticket_max_iterations=sa.default_ticket_max_iterations,
        default_ticket_max_tokens=sa.default_ticket_max_tokens,
        verify_command=verify,
    )


_SETTLED_TICKET_STATES = frozenset(
    {TicketState.INTEGRATED, TicketState.FAILED, TicketState.CANCELLED}
)


def close_settled_inbox_items(ledger: TicketLedger) -> list[str]:
    """Resolve Inbox items that no longer need a decision.

    An item is settled when every linked ticket is integrated, failed, or
    cancelled. A ``review_bundle`` item is also settled once none of its tickets
    still awaits review. An ``input_check`` item never settles this way: its
    tickets are merged by definition, and the failed check still needs the user.

    Returns:
        IDs of the Inbox items this call resolved.
    """
    closed: list[str] = []
    budget = AttentionBudget()
    for item in ledger.list_inbox(unresolved_only=True):
        if item.kind == "input_check":
            # Its tickets are merged by definition; only the user or a fix closes it (#564).
            continue
        states = []
        for tid in item.ticket_ids:
            try:
                states.append(ledger.get_ticket(tid).state)
            except KeyError:
                continue
        settled = bool(states) and all(state in _SETTLED_TICKET_STATES for state in states)
        if item.kind == "review_bundle" and TicketState.READY_FOR_REVIEW not in states:
            settled = True
        if not settled:
            continue
        budget.resolve_item(ledger, item.item_id, "approve", resolution_note="settled")
        closed.append(item.item_id)
    return closed


def _count_states(tickets: list[Ticket]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in tickets:
        counts[item.state.value] = counts.get(item.state.value, 0) + 1
    return counts


def serialize_super_state(ledger: TicketLedger, ledger_dir: Path) -> dict[str, Any]:
    """Serialize tickets, Inbox items, and summary counters into a JSON-safe payload."""
    tickets = ledger.list_tickets()
    inbox = ledger.list_inbox(unresolved_only=False)
    by_state = _count_states(tickets)
    unresolved_inbox = sum(1 for item in inbox if not item.resolved)
    runnable_ids = [item.ticket_id for item in ledger.ready_to_dispatch()]
    return {
        "ledger_dir": str(ledger_dir),
        "runnable_ids": runnable_ids,
        "tickets": [item.model_dump(mode="json") for item in tickets],
        "inbox": [item.model_dump(mode="json") for item in inbox],
        "summary": {
            "total": len(tickets),
            "admitted": by_state.get(TicketState.ADMITTED.value, 0),
            "dispatched": by_state.get(TicketState.DISPATCHED.value, 0),
            "verifying": by_state.get(TicketState.VERIFYING.value, 0),
            "ready_for_review": by_state.get(TicketState.READY_FOR_REVIEW.value, 0),
            "unverified": sum(
                1
                for item in tickets
                if item.state == TicketState.READY_FOR_REVIEW
                and item.metadata.get("verification_reason") == "unverified"
            ),
            "integrated": by_state.get(TicketState.INTEGRATED.value, 0),
            "blocked": by_state.get(TicketState.BLOCKED_ON_HUMAN.value, 0),
            "conflict": by_state.get(TicketState.CONFLICT.value, 0),
            "failed": by_state.get(TicketState.FAILED.value, 0),
            "cancelled": by_state.get(TicketState.CANCELLED.value, 0),
            "unresolved_inbox": unresolved_inbox,
        },
    }


def _read_git_blob(repo_root: Path, rev_spec: str) -> str:
    proc = _git_cmd(repo_root, "show", rev_spec)
    if proc.returncode != 0:
        return ""
    raw = proc.stdout[:_MAX_FILE_BYTES]
    return raw.decode("utf-8", errors="replace")


_KEPT_CHANGE_REF = "refs/agent-forge/tickets"


def keep_ticket_change(
    repo_path: str | Path,
    ticket_id: str,
    branch: str,
    target: str | None = None,
    *,
    start: str = "",
) -> bool:
    """Record a ticket's change under private refs before its branch is merged and deleted.

    The refs keep the change's base and tip commits reachable, so the ticket's
    diff stays viewable after integration. *start*, when given, is the commit
    the change is measured from, such as the user's files the ticket started from.

    Returns:
        Whether both refs were written.
    """
    root = Path(repo_path).resolve()
    clean_id = validate_ticket_id(ticket_id)
    tip = _git_cmd(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}")
    base = (
        _git_cmd(root, "rev-parse", "--verify", "--quiet", f"{start}^{{commit}}")
        if start
        else _git_cmd(root, "merge-base", target or "HEAD", f"refs/heads/{branch}")
    )
    if tip.returncode != 0 or base.returncode != 0:
        return False
    ok = True
    for name, proc in (("base", base), ("tip", tip)):
        sha = proc.stdout.decode().strip()
        ref = f"{_KEPT_CHANGE_REF}/{clean_id}/{name}"
        ok = _git_cmd(root, "update-ref", ref, sha).returncode == 0 and ok
    return ok


def _start_snapshot(root: Path, ticket: Ticket) -> str:
    """The snapshot commit the ticket started from, when it is still an ancestor of its branch."""
    snapshot = str(ticket.metadata.get(START_SNAPSHOT_KEY) or "")
    branch = ticket.branch.strip()
    if not snapshot or not branch:
        return ""
    proc = _git_cmd(root, "merge-base", "--is-ancestor", snapshot, f"refs/heads/{branch}")
    return snapshot if proc.returncode == 0 else ""


def _diff_revisions(root: Path, ticket: Ticket) -> tuple[str, str, str] | None:
    """Return (old revision, new revision, diff range) for the ticket's change."""
    branch = ticket.branch.strip()
    if (
        branch
        and _git_cmd(root, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}").returncode
        == 0
    ):
        snapshot = _start_snapshot(root, ticket)
        if snapshot:
            # The thread started from the user's uncommitted files: show only its own work.
            return snapshot, branch, f"{snapshot}..{branch}"
        return "HEAD", branch, f"HEAD...{branch}"
    try:
        clean_id = validate_ticket_id(ticket.ticket_id)
    except ValueError:
        return None
    base = f"{_KEPT_CHANGE_REF}/{clean_id}/base"
    tip = f"{_KEPT_CHANGE_REF}/{clean_id}/tip"
    for ref in (base, tip):
        if _git_cmd(root, "show-ref", "--verify", "--quiet", ref).returncode != 0:
            return None
    return base, tip, f"{base}..{tip}"


def ticket_diff_revisions(repo_path: str | Path, ticket: Ticket) -> tuple[str, str] | None:
    """Return the (base, tip) revisions of the ticket's change, or ``None`` when it is gone."""
    revisions = _diff_revisions(Path(repo_path).resolve(), ticket)
    if revisions is None:
        return None
    old_rev, new_rev, _range = revisions
    if old_rev == "HEAD":
        # Compare from where the branch left the current branch, as the diff view does.
        branch = ticket.branch.strip()
        base = _git_cmd(Path(repo_path).resolve(), "merge-base", "HEAD", f"refs/heads/{branch}")
        if base.returncode != 0:
            return None
        old_rev = base.stdout.decode().strip()
    return old_rev, new_rev


def load_ticket_diff_files(repo_path: str | Path, ticket: Ticket) -> dict[str, Any]:
    """Return structured old/new file contents and unified patch for the ticket's change.

    A merged ticket's branch is gone; its change is read from the refs that
    :func:`keep_ticket_change` wrote before the merge.
    """
    root = Path(repo_path).resolve()
    branch = ticket.branch.strip()
    empty_payload: dict[str, Any] = {
        "ticket_id": ticket.ticket_id,
        "branch": branch,
        "verification_summary": ticket.verification_summary,
        "files": [],
        "patch": "",
    }
    revisions = _diff_revisions(root, ticket)
    if revisions is None:
        return empty_payload
    old_rev, new_rev, diff_range = revisions

    names_proc = _git_cmd(root, "diff", "--name-only", diff_range, "--")
    if names_proc.returncode != 0:
        return empty_payload

    changed_paths = [
        line.strip()
        for line in names_proc.stdout.decode(errors="replace").splitlines()
        if line.strip()
    ][:_MAX_DIFF_FILES]

    files: list[dict[str, str]] = []
    for rel_path in changed_paths:
        files.append(
            {
                "path": rel_path,
                "oldText": _read_git_blob(root, f"{old_rev}:{rel_path}"),
                "newText": _read_git_blob(root, f"{new_rev}:{rel_path}"),
            }
        )

    patch_proc = _git_cmd(root, "diff", "--no-ext-diff", "--no-textconv", diff_range, "--")
    patch_text = patch_proc.stdout.decode("utf-8", errors="replace")[:_MAX_PATCH_CHARS]
    return {
        "ticket_id": ticket.ticket_id,
        "branch": branch,
        "verification_summary": ticket.verification_summary,
        "files": files,
        "patch": patch_text,
    }


__all__ = [
    "DEFAULT_SUPER_LEDGER_RELPATH",
    "build_super_router",
    "close_settled_inbox_items",
    "load_super_ledger",
    "load_ticket_diff_files",
    "resolve_ledger_dir",
    "serialize_super_state",
    "validate_ticket_id",
]
