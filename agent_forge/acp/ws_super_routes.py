"""Studio HTTP routes for the Super-Agent: tickets, threads and swarms."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from agent_forge.config import load_config
from agent_forge.orchestration.folder_lock import holding_folder
from agent_forge.orchestration.super_agent import (
    AttentionBudget,
    InvalidTicketTransitionError,
    TicketState,
    looks_like_question,
)
from agent_forge.orchestration.super_agent_dispatcher import (
    SuperAgentDispatcher,
    TicketExecutionContext,
    WorkerExecutionResult,
)
from agent_forge.orchestration.super_agent_kept import discard_kept_work
from agent_forge.orchestration.super_agent_store import (
    build_super_router,
    close_settled_inbox_items,
    load_super_ledger,
    load_ticket_diff_files,
    serialize_super_state,
    validate_ticket_id,
)
from agent_forge.orchestration.team_queue import TeamQueueError, require_may_answer
from agent_forge.people import Person
from agent_forge.super_agent.ownership import RUNS_ELSEWHERE_DETAIL, runs_elsewhere
from agent_forge.super_agent.shadow_repo import FolderCopyError, make_git_repository, thread_root
from agent_forge.super_agent.super_threads import ThreadError, ThreadService
from agent_forge.super_agent.thread_pr_text import MAX_BODY, MAX_TITLE, PullRequestText

if TYPE_CHECKING:
    from collections.abc import Awaitable
    from pathlib import Path

    from agent_forge.acp.ws_transport import ACPTransportAuth
    from agent_forge.acp.ws_workspace import WorkspaceHolder
    from agent_forge.super_agent.super_dispatch import SuperDispatchRunner
    from agent_forge.super_agent.super_swarms import SwarmService

_logger = logging.getLogger(__name__)


class SuperRouteBody(BaseModel):
    """Request body for routing a project prompt into Super-Agent tickets."""

    model_config = ConfigDict(extra="forbid")

    raw_text: str = Field(min_length=1, max_length=16_000)
    admission_mode: Literal["guarded", "strict", "auto"] | None = None
    allow_question: bool = False


class SwarmSelectBody(BaseModel):
    """Request body naming the swarm member the user chose."""

    model_config = ConfigDict(extra="forbid")

    thread_id: str = Field(min_length=1, max_length=64)


class ThreadMessageBody(BaseModel):
    """Request body for a follow-up instruction to a Super-Agent thread."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=16_000)


class ThreadApplyBody(BaseModel):
    """Files to apply; none applies the thread's whole change."""

    model_config = ConfigDict(extra="forbid")

    paths: list[str] | None = Field(default=None, max_length=500)
    markers: bool = False
    """Write clashing lines with conflict markers instead of refusing."""


class ThreadNetworkBody(BaseModel):
    """The user's answer to a thread's request to reach named hosts (ADR-055)."""

    model_config = ConfigDict(extra="forbid")

    allow: bool
    request_id: str = Field(default="", max_length=64)


class ThreadSignInBody(BaseModel):
    """How the user chose to sign in to GitHub before the pull request opens."""

    # Not constrained: a validation error would echo the token back.
    source: str = "token"
    token: str = ""


class ThreadRetryBody(BaseModel):
    """Options for retrying a failed thread."""

    model_config = ConfigDict(extra="forbid")

    model: str | None = Field(default=None, max_length=200)
    fresh: bool = False


class PullRequestBody(BaseModel):
    """What the user wants a thread's pull request to say."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=MAX_TITLE)
    body: str = Field(max_length=MAX_BODY)


class ThreadBatchBody(BaseModel):
    """Finished threads to apply to the user's files together."""

    thread_ids: list[str] = Field(min_length=1, max_length=200)
    #: Apply although the combined change failed its check: the user saw the output.
    skip_check: bool = False


class ThreadSettingsBody(BaseModel):
    """Request body for the defaults new Super-Agent threads use."""

    model_config = ConfigDict(extra="forbid")

    verify_command: str | None = Field(default=None, max_length=1000)
    provider: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, max_length=128)
    #: What happens to a thread's committed branch; None keeps the current choice.
    on_ready: Literal["ask", "apply", "merge", "pull_request"] | None = None
    #: What threads' sandboxes may reach; None keeps the current choice.
    network: Literal["off", "registries"] | None = None


class SwarmSettingsBody(BaseModel):
    """Request body turning swarms on or off for the open folder."""

    model_config = ConfigDict(extra="forbid")

    #: True or false; None follows ``super_agent.swarms_enabled``.
    enabled: bool | None


class SuperDispatchBody(BaseModel):
    """Request body for running admitted Super-Agent tickets with workers."""

    model_config = ConfigDict(extra="forbid")

    provider: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, max_length=128)
    verify_command: str | None = Field(default=None, max_length=1000)


class ThreadInboxAssignBody(BaseModel):
    """Request body for setting who owns a Needs you item."""

    model_config = ConfigDict(extra="forbid")

    owners: list[str] = Field(max_length=10)


def asking_person(request: Request) -> Person | None:
    """The invited person a request acts for; ``None`` for the owner."""
    person = getattr(request.state, "asking_person", None)
    return person if isinstance(person, Person) else None


def _require_may_answer(ledger: Any, item_id: str, request: Request) -> None:
    """Refuse an answer the asking person's role or ceiling does not allow (#876)."""
    try:
        require_may_answer(ledger, item_id, asking_person(request))
    except TeamQueueError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


class ThreadInboxBody(BaseModel):
    """Request body for answering a Needs you item from the thread chat."""

    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]


class IssueReportBody(BaseModel):
    """Request body for posting, or not, the result a person read on its issue."""

    model_config = ConfigDict(extra="forbid")

    digest: str = Field(min_length=64, max_length=64)
    post: bool


class SuperInboxResolveBody(BaseModel):
    """Request body for approving or rejecting a Super-Agent Inbox item."""

    model_config = ConfigDict(extra="forbid")

    item_id: str = Field(min_length=1, max_length=64)
    decision: Literal["approve", "reject"]
    note: str = Field(default="", max_length=1000)


class SuperIntegrateBody(BaseModel):
    """Request body for integrating verified Super-Agent tickets."""

    model_config = ConfigDict(extra="forbid")

    target_branch: str | None = Field(default=None, max_length=256)
    strategy: Literal["merge", "rebase"] = "merge"
    ticket_ids: list[str] | None = Field(default=None, max_length=64)


def _super_state_payload(workspace: WorkspaceHolder, runner: SuperDispatchRunner) -> dict[str, Any]:
    root = workspace.require().root
    ledger, ledger_dir = load_super_ledger(root)
    return {
        **serialize_super_state(ledger, ledger_dir),
        "dispatch": runner.snapshot(root),
        "configured_verify_command": _configured_verify_command(),
    }


def _configured_verify_command() -> str:
    """Return ``super_agent.verify_command``, which a run uses when Studio sends none."""
    try:
        return load_config().super_agent.verify_command.strip()
    except Exception:  # noqa: BLE001 — a bad config must not break the board
        return ""


def _register_super_read_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    runner: SuperDispatchRunner,
) -> None:
    @app.get("/workspace/super/state")
    async def workspace_super_state(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request)
        return await asyncio.to_thread(_super_state_payload, workspace, runner)

    @app.get("/workspace/super/ticket/{ticket_id}/diff")
    async def workspace_super_ticket_diff(request: Request, ticket_id: str) -> dict[str, Any]:
        auth.authenticate_http(request)
        try:
            clean_id = validate_ticket_id(ticket_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        root = await asyncio.to_thread(thread_root, workspace.require().root)
        ledger, _dir = await asyncio.to_thread(load_super_ledger, root)
        try:
            ticket = ledger.get_ticket(clean_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"Ticket not found: {clean_id}") from exc
        return await asyncio.to_thread(load_ticket_diff_files, root, ticket)


_DISPATCH_BUSY_DETAIL = "Workers are running tickets. Wait for them to finish, then try again."
_QUESTION_HINT = (
    "This reads like a question, not a goal to split into tickets. "
    "Ask the Agent panel instead, or create a ticket anyway."
)


def _clean_ticket_ids(raw: list[str] | None) -> list[str] | None:
    """Validate optional ticket ids from a request body, as HTTP 400 on a bad id."""
    if raw is None:
        return None
    try:
        return [validate_ticket_id(tid) for tid in raw]
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _require_here(root: Path) -> None:
    if runs_elsewhere(root):
        raise HTTPException(status_code=409, detail=RUNS_ELSEWHERE_DETAIL)


def _register_super_write_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    runner: SuperDispatchRunner,
) -> None:
    def _require_idle() -> Path:
        root = workspace.require().root
        if runner.running_for(root):
            raise HTTPException(status_code=409, detail=_DISPATCH_BUSY_DETAIL)
        _require_here(root)
        return root

    @app.post("/workspace/super/route")
    async def workspace_super_route(request: Request, body: SuperRouteBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        root = _require_idle()
        if not body.allow_question and looks_like_question(body.raw_text):
            state = await asyncio.to_thread(_super_state_payload, workspace, runner)
            return {"routed": False, "suggestion": "agent", "message": _QUESTION_HINT, **state}
        ledger, ledger_dir = await asyncio.to_thread(load_super_ledger, root)
        router = build_super_router(root, ledger, admission_mode=body.admission_mode)
        try:
            route = await router.route_input(body.raw_text, source="studio")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        state = {
            **serialize_super_state(ledger, ledger_dir),
            "configured_verify_command": _configured_verify_command(),
        }
        return {
            "routed": True,
            "dispatch": runner.snapshot(root),
            "input_id": route.project_input.input_id,
            "admitted_ids": list(route.admitted_ids),
            "blocked_ids": list(route.blocked_ids),
            **state,
        }

    @app.post("/workspace/super/inbox/resolve")
    async def workspace_super_inbox_resolve(
        request: Request, body: SuperInboxResolveBody
    ) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        root = _require_idle()
        ledger, ledger_dir = await asyncio.to_thread(load_super_ledger, root)
        _require_may_answer(ledger, body.item_id, request)
        person = asking_person(request)
        # An invited person's note is theirs: it always says who wrote it.
        note = f"answered by {person.name}: {body.note}".strip(": ") if person else body.note
        try:
            changed = AttentionBudget().resolve_item(
                ledger, body.item_id, body.decision, resolution_note=note
            )
        except KeyError as exc:
            raise HTTPException(
                status_code=404, detail=f"Inbox item not found: {body.item_id}"
            ) from exc
        state = {
            **serialize_super_state(ledger, ledger_dir),
            "configured_verify_command": _configured_verify_command(),
        }
        return {
            "resolved": True,
            "transitioned_ids": [t.ticket_id for t in changed],
            **state,
        }

    @app.post("/workspace/super/integrate")
    async def workspace_super_integrate(
        request: Request, body: SuperIntegrateBody
    ) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        root = _require_idle()
        ledger, ledger_dir = await asyncio.to_thread(load_super_ledger, root)

        async def _noop(_ctx: TicketExecutionContext) -> WorkerExecutionResult:
            return WorkerExecutionResult(success=False, error="No worker execution configured")

        dispatcher = SuperAgentDispatcher(
            repo_path=root,
            ledger=ledger,
            worker_fn=_noop,
            merge_strategy=body.strategy,
            target_branch=body.target_branch,
        )
        with holding_folder(ledger_dir):
            outcomes = await dispatcher.integrate_ready_tickets(
                ticket_ids=_clean_ticket_ids(body.ticket_ids)
            )
        await asyncio.to_thread(close_settled_inbox_items, ledger)
        state = {
            **serialize_super_state(ledger, ledger_dir),
            "configured_verify_command": _configured_verify_command(),
        }
        return {
            "integrated_ids": [
                o.ticket.ticket_id for o in outcomes if o.ticket.state == TicketState.INTEGRATED
            ],
            "blocked_ids": [
                o.ticket.ticket_id for o in outcomes if o.ticket.state != TicketState.INTEGRATED
            ],
            **state,
        }


def _register_super_run_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    runner: SuperDispatchRunner,
) -> None:
    @app.post("/workspace/super/dispatch")
    async def workspace_super_dispatch(request: Request, body: SuperDispatchBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        root = workspace.require().root
        ledger, _dir = await asyncio.to_thread(load_super_ledger, root)
        if not ledger.ready_to_dispatch():
            raise HTTPException(
                status_code=409,
                detail=(
                    "No tickets are ready to run. Admitted tickets wait until the tickets "
                    "they depend on are integrated."
                ),
            )
        try:
            runner.start(
                root,
                provider=body.provider,
                model=body.model,
                verify_command=body.verify_command,
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return await asyncio.to_thread(_super_state_payload, workspace, runner)

    @app.post("/workspace/super/ticket/{ticket_id}/cancel")
    async def workspace_super_ticket_cancel(request: Request, ticket_id: str) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        root = workspace.require().root
        if runner.running_for(root):
            raise HTTPException(status_code=409, detail=_DISPATCH_BUSY_DETAIL)
        _require_here(root)
        try:
            clean_id = validate_ticket_id(ticket_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        ledger, _dir = await asyncio.to_thread(load_super_ledger, root)
        try:
            ledger.get_ticket(clean_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"Ticket not found: {clean_id}") from exc
        try:
            cancelled = await asyncio.to_thread(
                ledger.transition_ticket,
                clean_id,
                TicketState.CANCELLED,
                blocked_reason="Cancelled from Studio",
            )
            await asyncio.to_thread(discard_kept_work, root, ledger, cancelled)
        except InvalidTicketTransitionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await asyncio.to_thread(close_settled_inbox_items, ledger)
        return await asyncio.to_thread(_super_state_payload, workspace, runner)


async def _thread_root(workspace: WorkspaceHolder) -> Path:
    """The repository threads use for the open folder: the folder, or its private git copy.

    It starts git, which can be slow just after Studio opens, so it stays off
    the event loop. Otherwise every other request waits for it (#1002).
    """
    return await asyncio.to_thread(thread_root, workspace.require().root)


def _register_thread_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    threads: ThreadService,
) -> None:
    async def _root() -> Path:
        return await _thread_root(workspace)

    @app.get("/workspace/super/threads")
    async def super_threads(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request)
        return await asyncio.to_thread(threads.snapshot, await _root())

    @app.post("/workspace/super/threads/settings")
    async def super_thread_settings(request: Request, body: ThreadSettingsBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        threads.update_settings(
            await _root(),
            verify_command=body.verify_command,
            provider=body.provider,
            model=body.model,
            on_ready=body.on_ready,
            network=body.network,
        )
        return await asyncio.to_thread(threads.snapshot, await _root())

    @app.get("/workspace/super/threads/{thread_id}")
    async def super_thread_detail(request: Request, thread_id: str) -> dict[str, Any]:
        auth.authenticate_http(request)
        try:
            return await asyncio.to_thread(threads.detail, await _root(), thread_id)
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


async def _swarm_with_candidates(swarms: SwarmService, root: Path, swarm_id: str) -> dict[str, Any]:
    """One swarm, plus the members a user can pick from once a best-of-N swarm finished."""
    item = await asyncio.to_thread(swarms.detail, root, swarm_id)
    candidates: list[dict[str, Any]] = []
    if item["pattern"] == "best_of_n" and item["state"] in ("selecting", "ready"):
        candidates = await swarms.candidates(root, swarm_id)
    return {"swarm": item, "candidates": candidates}


def _register_swarm_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    swarms: SwarmService,
) -> None:
    async def _root() -> Path:
        return await _thread_root(workspace)

    @app.get("/workspace/super/swarms")
    async def super_swarms(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request)
        root = await _root()
        items = await asyncio.to_thread(swarms.list_swarms, root)
        return {"enabled": swarms.enabled(root), "swarms": items}

    @app.post("/workspace/super/swarms/settings")
    async def super_swarm_settings(request: Request, body: SwarmSettingsBody) -> dict[str, Any]:
        """Turn swarms on or off for this folder; ``enabled: null`` follows the config."""
        auth.authenticate_http(request, require_csrf=True)
        root = await _root()
        swarms.set_enabled(root, body.enabled)
        items = await asyncio.to_thread(swarms.list_swarms, root)
        return {"enabled": swarms.enabled(root), "swarms": items}

    @app.get("/workspace/super/swarms/selection-log")
    async def super_swarm_selection_log(request: Request) -> dict[str, Any]:
        """The judge's pick next to the final pick, one row per judged swarm."""
        auth.authenticate_http(request)
        rows = await asyncio.to_thread(swarms.selection_log, await _root())
        return {"rows": rows}

    @app.get("/workspace/super/swarms/{swarm_id}")
    async def super_swarm_detail(request: Request, swarm_id: str) -> dict[str, Any]:
        auth.authenticate_http(request)
        try:
            return await _swarm_with_candidates(swarms, await _root(), swarm_id)
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


def _register_swarm_action_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    swarms: SwarmService,
) -> None:
    async def _root() -> Path:
        return await _thread_root(workspace)

    async def _act(call: Awaitable[dict[str, Any]], swarm_id: str) -> dict[str, Any]:
        try:
            await call
            return await _swarm_with_candidates(swarms, await _root(), swarm_id)
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @app.post("/workspace/super/swarms/{swarm_id}/select")
    async def super_swarm_select(
        request: Request, swarm_id: str, body: SwarmSelectBody
    ) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        call = swarms.select(
            await _root(), swarm_id, body.thread_id, by="user", reason="chosen in Studio"
        )
        return await _act(call, swarm_id)

    @app.post("/workspace/super/swarms/{swarm_id}/judge")
    async def super_swarm_judge(request: Request, swarm_id: str) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _act(swarms.judge(await _root(), swarm_id), swarm_id)

    @app.post("/workspace/super/swarms/{swarm_id}/integrate")
    async def super_swarm_integrate(request: Request, swarm_id: str) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _act(swarms.integrate(await _root(), swarm_id), swarm_id)

    @app.post("/workspace/super/swarms/{swarm_id}/cancel")
    async def super_swarm_cancel(request: Request, swarm_id: str) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _act(swarms.cancel(await _root(), swarm_id), swarm_id)


def _register_thread_landing_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    threads: ThreadService,
) -> None:
    """Routes that bring a thread's work into the user's folder: apply, and pull after a PR."""

    async def _root() -> Path:
        return await _thread_root(workspace)

    async def _act(call: Awaitable[dict[str, Any]]) -> dict[str, Any]:
        try:
            item = await call
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        return {"thread": item, **await asyncio.to_thread(threads.snapshot, await _root())}

    @app.post("/workspace/super/threads/{thread_id}/apply")
    async def super_thread_apply(
        request: Request, thread_id: str, body: ThreadApplyBody | None = None
    ) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        paths = body.paths if body else None
        markers = body.markers if body else False
        return await _act(
            threads.apply_thread(await _root(), thread_id, paths=paths, markers=markers)
        )

    @app.post("/workspace/super/threads/{thread_id}/resolve")
    async def super_thread_resolve(request: Request, thread_id: str) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _act(threads.resolve_thread(await _root(), thread_id))

    @app.post("/workspace/super/threads/refresh-pull-requests")
    async def super_thread_refresh_prs(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        await threads.refresh_pull_requests(await _root())
        return await asyncio.to_thread(threads.snapshot, await _root())

    @app.post("/workspace/super/threads/pull")
    async def super_thread_pull(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        try:
            summary = await threads.pull(await _root())
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        return {"summary": summary, **await asyncio.to_thread(threads.snapshot, await _root())}


def _register_thread_batch_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    threads: ThreadService,
) -> None:
    """Routes that apply several finished threads together, and undo it."""

    async def _root() -> Path:
        return await _thread_root(workspace)

    async def _batch(call: Awaitable[None]) -> dict[str, Any]:
        try:
            await call
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        return await asyncio.to_thread(threads.snapshot, await _root())

    @app.post("/workspace/super/threads/apply-batch")
    async def super_threads_apply_batch(request: Request, body: ThreadBatchBody) -> dict[str, Any]:
        """Apply the named finished threads together; ``batch`` in the answer says how it goes."""
        auth.authenticate_http(request, require_csrf=True)
        return await _batch(
            threads.start_batch(await _root(), body.thread_ids, skip_check=body.skip_check)
        )

    @app.post("/workspace/super/threads/undo-batch")
    async def super_threads_undo_batch(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _batch(threads.undo_batch(await _root()))


def _register_folder_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    threads: ThreadService,
) -> None:
    """Routes about the folder itself, such as making it a git repository."""

    async def _root() -> Path:
        return await _thread_root(workspace)

    @app.post("/workspace/super/folder/make-git")
    async def super_folder_make_git(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        try:
            summary = await asyncio.to_thread(make_git_repository, workspace.require().root)
        except FolderCopyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        root = await _root()
        threads.folder(root, fresh=True)
        return {"summary": summary, **await asyncio.to_thread(threads.snapshot, root)}


def _register_issue_report_route(
    app: FastAPI, auth: ACPTransportAuth, workspace: WorkspaceHolder, threads: ThreadService
) -> None:
    @app.post("/workspace/super/threads/issue-reports/{input_id}")
    async def super_issue_report(
        request: Request, input_id: str, body: IssueReportBody
    ) -> dict[str, Any]:
        """Post the exact comment the person read on its issue, or leave it out (#843)."""
        auth.authenticate_http(request, require_csrf=True)
        root = await _thread_root(workspace)
        try:
            await threads.answer_issue_report(root, input_id, digest=body.digest, post=body.post)
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        return await asyncio.to_thread(threads.snapshot, root)


def _register_thread_inbox_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    threads: ThreadService,
) -> None:
    """Routes that answer the Super-Agent's Needs you items from Studio (#564)."""
    _register_issue_report_route(app, auth, workspace, threads)

    async def _root() -> Path:
        return await _thread_root(workspace)

    @app.post("/workspace/super/threads/inbox/{item_id}/resolve")
    async def super_thread_inbox_resolve(
        request: Request, item_id: str, body: ThreadInboxBody
    ) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        root = await _root()
        try:
            await threads.resolve_inbox(root, item_id, body.decision, person=asking_person(request))
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        return await asyncio.to_thread(threads.snapshot, root)

    @app.post("/workspace/super/threads/inbox/{item_id}/assign")
    async def super_thread_inbox_assign(
        request: Request, item_id: str, body: ThreadInboxAssignBody
    ) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        root = await _root()
        try:
            await threads.assign_inbox(root, item_id, body.owners, person=asking_person(request))
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        return await asyncio.to_thread(threads.snapshot, root)

    @app.post("/workspace/super/threads/inbox/{item_id}/fix")
    async def super_thread_inbox_fix(request: Request, item_id: str) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        root = await _root()
        try:
            thread = await threads.fix_inbox(root, item_id)
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        return {"thread": thread, **await asyncio.to_thread(threads.snapshot, root)}

    @app.post("/workspace/super/threads/{thread_id}/network")
    async def super_thread_network(
        request: Request, thread_id: str, body: ThreadNetworkBody
    ) -> dict[str, Any]:
        """Allow or decline a running thread's request to reach named hosts (ADR-055)."""
        auth.authenticate_http(request, require_csrf=True)
        root = await _root()
        try:
            thread = await threads.answer_host_request(
                root, thread_id, allow=body.allow, request_id=body.request_id
            )
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        return {"thread": thread, **await asyncio.to_thread(threads.snapshot, root)}


def _register_thread_message_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    threads: ThreadService,
) -> None:
    @app.post("/workspace/super/threads/{thread_id}/message/withdraw")
    async def super_thread_withdraw_message(
        request: Request, thread_id: str, body: ThreadMessageBody
    ) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        root = await _thread_root(workspace)
        try:
            item = await threads.withdraw_message(root, thread_id, body.text)
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        return {"thread": item, **await asyncio.to_thread(threads.snapshot, root)}


def _register_kept_work_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    threads: ThreadService,
) -> None:
    async def _root() -> Path:
        return await _thread_root(workspace)

    async def _act(call: Awaitable[dict[str, Any]]) -> dict[str, Any]:
        try:
            item = await call
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        return {"thread": item, **await asyncio.to_thread(threads.snapshot, await _root())}

    @app.post("/workspace/super/threads/{thread_id}/earlier-result")
    async def super_thread_earlier_result(request: Request, thread_id: str) -> dict[str, Any]:
        """Go back to the finished work a failed rerun would have replaced."""
        auth.authenticate_http(request, require_csrf=True)
        return await _act(threads.use_earlier_result(await _root(), thread_id))

    @app.post("/workspace/super/threads/{thread_id}/recheck")
    async def super_thread_recheck(request: Request, thread_id: str) -> dict[str, Any]:
        """Run only the failed check again, on the change the thread kept."""
        auth.authenticate_http(request, require_csrf=True)
        return await _act(threads.recheck_thread(await _root(), thread_id))


def _register_thread_action_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    threads: ThreadService,
) -> None:
    _register_thread_pr_routes(app, auth, workspace, threads)

    async def _root() -> Path:
        return await _thread_root(workspace)

    async def _act(call: Awaitable[dict[str, Any]]) -> dict[str, Any]:
        try:
            item = await call
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        return {"thread": item, **await asyncio.to_thread(threads.snapshot, await _root())}

    @app.post("/workspace/super/threads/{thread_id}/message")
    async def super_thread_message(
        request: Request, thread_id: str, body: ThreadMessageBody
    ) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _act(threads.message_thread(await _root(), thread_id, body.text, by_user=True))

    @app.post("/workspace/super/threads/{thread_id}/approve")
    async def super_thread_approve(request: Request, thread_id: str) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _act(threads.approve_thread(await _root(), thread_id))

    @app.post("/workspace/super/threads/{thread_id}/retry")
    async def super_thread_retry(
        request: Request, thread_id: str, body: ThreadRetryBody | None = None
    ) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        model = body.model if body else None
        fresh = body.fresh if body else False
        return await _act(threads.retry_thread(await _root(), thread_id, model=model, fresh=fresh))

    @app.post("/workspace/super/threads/{thread_id}/cancel")
    async def super_thread_cancel(request: Request, thread_id: str) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _act(threads.cancel_thread(await _root(), thread_id))

    @app.post("/workspace/super/threads/{thread_id}/integrate")
    async def super_thread_integrate(request: Request, thread_id: str) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _act(threads.integrate_thread(await _root(), thread_id))


def _register_thread_pr_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    threads: ThreadService,
) -> None:
    async def _root() -> Path:
        return await _thread_root(workspace)

    async def _act(call: Awaitable[dict[str, Any]]) -> dict[str, Any]:
        try:
            item = await call
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        return {"thread": item, **await asyncio.to_thread(threads.snapshot, await _root())}

    @app.get("/workspace/super/threads/{thread_id}/pull-request")
    async def super_thread_pull_request_text(request: Request, thread_id: str) -> dict[str, str]:
        """What the pull request would say, for the user to read and change first."""
        auth.authenticate_http(request)
        try:
            text = await threads.pull_request_text(await _root(), thread_id)
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        return {"title": text.title, "body": text.body}

    @app.post("/workspace/super/threads/{thread_id}/pull-request")
    async def super_thread_pull_request(
        request: Request, thread_id: str, body: PullRequestBody | None = None
    ) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        text = PullRequestText(title=body.title, body=body.body) if body else None
        return await _act(threads.open_thread_pr(await _root(), thread_id, text=text))

    @app.post("/workspace/super/threads/{thread_id}/pull-request/sign-in")
    async def super_thread_sign_in(
        request: Request, thread_id: str, body: ThreadSignInBody
    ) -> dict[str, Any]:
        """Sign in to GitHub the way the user chose, then open the pull request."""
        auth.authenticate_http(request, require_csrf=True)
        if body.source not in ("token", "gh"):
            raise HTTPException(status_code=400, detail="Choose a token or the GitHub CLI.")
        source: Literal["token", "gh"] = "gh" if body.source == "gh" else "token"
        return await _act(
            threads.sign_in_and_open_pr(await _root(), thread_id, source=source, token=body.token)
        )


def _register_workspace_super_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    runner: SuperDispatchRunner,
) -> None:
    _register_super_read_routes(app, auth, workspace, runner)
    _register_super_write_routes(app, auth, workspace, runner)
    _register_super_run_routes(app, auth, workspace, runner)
