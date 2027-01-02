"""Ticket work for the Super-Agent dispatcher: contexts, results, workers and verification."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.agent.approvals import ApprovalGate
from agent_forge.agent.budget import stop_on_cancel
from agent_forge.agent.check_integrity import CHECK_TAMPERED_REASON, describe_protected_paths
from agent_forge.agent.command_names import NAMED_LIKE_COMMAND_KEY
from agent_forge.agent.core import react_loop
from agent_forge.agent.cut_turn import begin_turn, end_turn
from agent_forge.agent.frozen_spec import write_frozen_files
from agent_forge.agent.models import AgentConfig, RunState
from agent_forge.agent.prompts import build_system_prompt
from agent_forge.agent.refusals import refusal_stop
from agent_forge.agent.session import DevSession, SessionStore
from agent_forge.agent.subagent import (
    _collect_modified_files,
    _extract_last_assistant_text,
    build_investigate_registry,
    build_read_only_registry,
    build_worker_registry,
)
from agent_forge.host_git import isolated_git_env, safe_git_argv
from agent_forge.orchestration.check_record import CHECK_RECORD_KEY, record_check
from agent_forge.orchestration.inner_git import describe_repositories, inner_git
from agent_forge.orchestration.super_agent import (
    _READ_ONLY_KINDS,
    InboxItem,
    Ticket,
    TicketKind,
)
from agent_forge.orchestration.super_agent_guards import (
    TEST_FIRST,
    GuardError,
    GuardVerdict,
    changed_files,
    check_mode,
    edited_existing_tests,
    named_like_command,
    new_tests,
    new_tests_fail_first,
    original_tests,
    removed_code,
    restore_originals,
    tamper_summary,
)
from agent_forge.orchestration.super_spec import TicketSpec, judge
from agent_forge.orchestration.thread_outside_text import thread_read_outside
from agent_forge.orchestration.thread_outside_text import worker_session_id as worker_session_id
from agent_forge.sandbox.base import ExecResult, SandboxConfig, sanitize_sandbox_env
from agent_forge.sandbox.devcontainer import describe_skipped_setup
from agent_forge.sandbox.factory import create_sandbox, workspace_dir_for
from agent_forge.sandbox.network_policy import EXACT_HOSTS_MODE, describe_egress
from agent_forge.sandbox.output_stream import TIMEOUT_EXIT_CODE, exec_keeping_output
from agent_forge.sandbox.project_toolchains import describe_tools
from agent_forge.tools.base import ToolRegistry
from agent_forge.tools.report_problem import has_environment_problem, problems_from_run
from agent_forge.tools.sandbox_permission import HOST_ACCESS_CATEGORY, RequestHostAccessTool

if TYPE_CHECKING:
    from agent_forge.agent.command_names import NamedLikeCommand
    from agent_forge.agent.frozen_spec import SpecOutcome
    from agent_forge.agent.original_tests import OriginalTests
    from agent_forge.agent.removed_code import RemovedCode
    from agent_forge.config import VerifySettings
    from agent_forge.llm.base import LLMProvider
    from agent_forge.orchestration.check_record import CheckRecord
    from agent_forge.orchestration.events import EventBus
    from agent_forge.orchestration.passing_work import PassingWork
    from agent_forge.orchestration.worktree import IntegrationResult
    from agent_forge.sandbox.base import Sandbox


_INVESTIGATE_SCOPE = (
    "You are a Super-Agent investigator in a throwaway copy of the repository. Gather "
    "evidence for the question you were given: read code, and run commands such as tests "
    "in your sandbox (no network). Do not fix the code: anything you change is discarded "
    "when you finish. Return a concise answer backed by what you ran and read."
)

_OFFLINE_THREAD_NOTE = (
    " Your sandbox has no network. When a build or check cannot run because a dependency "
    "or plugin is not in the host's caches, do not retry it offline: say in your report "
    "that the user can pick Package registries only under Thread network, in Threads > "
    "Thread settings at the top of Studio, then ask for a rerun."
)
"""Worker note for threads with the network off whose user cannot be asked (ADR-052)."""

_OFFLINE_ASK_NOTE = (
    " Your sandbox has no network yet, but the user can open it for you. When a command "
    "needs something to download that the host's caches lack, do not retry it offline, "
    "settle for another version or skip the check: call request_host_access for the hosts "
    "it downloads from, then retry. A host can redirect a download to another one: when a "
    "result names a refused host, ask for that one too. Only after a decline, say in your "
    "report what you could not check, and that the user can also pick Package registries "
    "only under Thread network, in Threads > Thread settings at the top of Studio."
)
"""Worker note for threads with the network off that can ask the user (ADR-055)."""

_WORKER_SCOPE = (
    "You are an isolated Super-Agent worker executing in your own Git worktree. "
    "Complete only the assigned ticket goal within its scope; "
    "never push branches or open PRs. Leave your changes uncommitted: the "
    "harness commits them on this ticket's branch when you finish, so do not "
    "run git add or git commit, and do not report a missing commit as a problem. "
    "Read-only git commands such as git status and git diff work. "
    "End with a short report for someone who reviews the change and has not seen this "
    "conversation: what changed, why, how you checked it and what you skipped. Cover all "
    "the work on this ticket, not only this run. State only what you did and saw. The "
    "report becomes the pull request's description."
)

_READ_ONLY_SCOPE = (
    "You are a read-only Super-Agent research worker. Gather factual evidence and return "
    "a concise summary without modifying workspace files. You have no shell: this thread "
    "kind only reads files. When the goal asks you to run commands, answer what the files "
    "can tell you, then say plainly that a read-only thread cannot run commands and that "
    "the Super-Agent can rerun this goal as an investigate thread, which runs them in a "
    "throwaway copy. Never present results of commands you did not run."
)


_HOST_ACCESS_NOTE = (
    " When a command needs a specific public host that the sandbox blocks, such as an API "
    "or a file download, call request_host_access with the exact hostnames and why; the "
    "user approves or declines, and a grant lasts until this run ends."
)
"""Worker note for threads whose user can answer a host request (ADR-055)."""


def _long_command_note(seconds: int) -> str:
    """Worker note on how long one command may run, so a slow build is not cut short."""
    return (
        f" A run_shell command here may take up to {seconds} seconds when you pass "
        "timeout_seconds; without it, it stops after 30. A first full build or test run "
        "of a project can take many minutes: give it the time in one command, do not "
        "detach it with nohup or &, and do not start it over because it is slow."
    )


def _worker_scope(
    *,
    is_read_only: bool,
    is_investigation: bool,
    thread_network: str,
    can_request_hosts: bool = False,
    command_limit_seconds: int = 300,
    repositories_note: str = "",
) -> str:
    """Return the prompt scope of a thread's worker for its kind and network."""
    if is_read_only:
        return _READ_ONLY_SCOPE
    scope = _INVESTIGATE_SCOPE if is_investigation else _WORKER_SCOPE
    scope += _long_command_note(command_limit_seconds)
    scope += repositories_note
    if thread_network == "off":
        scope += _OFFLINE_ASK_NOTE if can_request_hosts else _OFFLINE_THREAD_NOTE
    return scope + _HOST_ACCESS_NOTE if can_request_hosts else scope


FOLLOW_UPS_KEY = "follow_ups"
"""Ticket metadata key holding instructions added after the ticket was created."""


@dataclass(frozen=True)
class ConflictContext:
    """Context passed to a conflict remediator when target integration collides."""

    target_branch: str
    source_branch: str
    conflicted_files: tuple[str, ...]
    detail: str
    source_patch: str = ""


@dataclass(frozen=True)
class TicketExecutionContext:
    """Isolated execution environment provided to a ticket worker invocation."""

    ticket: Ticket
    worktree_path: Path
    branch: str
    base_revision: str
    attempt: int
    approval_gate: ApprovalGate
    prior_verification_feedback: str = ""
    conflict_context: ConflictContext | None = None
    spec_text: str = ""
    """The approved spec the ticket belongs to, in words for the worker (#837)."""
    passing: PassingWork | None = None
    """Notes the change each time the ticket's check passes inside the run (#1057)."""


@dataclass(frozen=True)
class WorkerExecutionResult:
    """Outcome produced by a single worker execution inside an isolated worktree."""

    success: bool
    summary: str = ""
    error: str = ""
    tokens_used: int = 0
    iterations: int = 0
    files_modified: tuple[str, ...] = ()
    session_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


_MAX_WORKER_ANSWER = 20_000
"""Characters of a read-only worker's final answer kept in ticket metadata."""

NO_CHANGE_SUMMARY = "Nothing to change: the worker found the work already done."
NO_VERIFIER_SUMMARY = "Not checked: no verify command is set. Review the diff before you merge it."
"""Summary for a ticket whose change ran with no verifier or verify command."""

UNVERIFIED_REASON = "unverified"
"""``verification_reason`` metadata for a ticket that is ready but was never checked."""

CHECK_TIMED_OUT_REASON = "check_timed_out"
"""``verification_reason`` for a ticket whose check was stopped at its time limit.

Nothing is known about the change: it is kept for review and never counts as checked."""

CHECK_FAILED_KEY = "check_failed"
"""Ticket metadata key holding the blocked reason a failed check gave a thread.

The thread waits because its check failed, not for permission, only while this
still equals the ticket's ``blocked_reason``.
"""

CHECK_OUTPUT_KEY = "check_output"
"""Ticket metadata: the end of a failed check's output."""

REPORTED_PROBLEMS_KEY = "reported_problems"
"""Ticket metadata: problems the worker reported on its last run (#733)."""

GRANTED_HOSTS_KEY = "granted_hosts"
"""Worker result metadata: hosts the user allowed for that run (ADR-055).

Its own check reaches them too. Never kept on the ticket, so a later run asks again."""

CHECK_COMMAND_KEY = "check_command"
"""Ticket metadata that replaces the folder's verify command for this ticket's own check.

An empty value skips the ticket's own check: the ticket ends ready, marked unchecked.
A split swarm sets it on each part, because the folder's whole check would also run
the tests of parts that have not landed yet."""

INPUT_CHECK_KEY = "input_check"
"""Project input metadata: the folder's verify command run once on the merged result.

Holds ``passed``, ``revision``, ``command``, ``exit_code`` and ``summary``."""

USAGE_PROMPT_TOKENS_KEY = "usage_prompt_tokens"
"""Ticket metadata: prompt tokens of every worker attempt so far."""
USAGE_COMPLETION_TOKENS_KEY = "usage_completion_tokens"
"""Ticket metadata: completion tokens of every worker attempt so far."""
USAGE_COST_KEY = "usage_cost_usd"
"""Ticket metadata: estimated cost of every worker attempt so far."""

PART_UNCHECKED_SUMMARY = (
    "Not checked on its own: this part has no check command. "
    "The whole goal is checked once every part is merged."
)


ORIGINAL_TESTS_KEY = "original_tests"
"""Ticket metadata: what the originals of the tests a passing change edited say (#920)."""


@dataclass(frozen=True)
class TicketVerificationResult:
    """Independent verification outcome on a clean detached candidate checkout."""

    passed: bool
    summary: str
    command: str = ""
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    reason: str = ""
    spec: SpecOutcome | None = None
    """How the change did against the approved spec, when the input has one."""
    original_tests: OriginalTests | None = None
    """What the originals of the tests this change edited say; ``None`` when not compared."""
    named_like_command: NamedLikeCommand | None = None
    """What a passing change adds under a name its check commands use; ``None`` when nothing."""
    check_record: CheckRecord | None = None
    """What the change did to its own check; ``None`` when no change was checked (#843)."""

    def evidence(self) -> dict[str, Any]:
        """The ticket metadata that says how far this result can be trusted."""
        compared, alike, record = self.original_tests, self.named_like_command, self.check_record
        return {
            ORIGINAL_TESTS_KEY: asdict(compared) if compared is not None else {},
            NAMED_LIKE_COMMAND_KEY: asdict(alike) if alike else {},
            CHECK_RECORD_KEY: record.to_metadata() if record is not None else {},
        }


@dataclass(frozen=True)
class TicketDispatchOutcome:
    """Complete execution, verification, and integration outcome for one ticket."""

    ticket: Ticket
    worker_result: WorkerExecutionResult | None = None
    verification: TicketVerificationResult | None = None
    integration: IntegrationResult | None = None
    remediation_attempts: int = 0


@dataclass(frozen=True)
class DispatchBatchResult:
    """Aggregate summary returned when ``run_until_idle`` finishes."""

    outcomes: tuple[TicketDispatchOutcome, ...]
    integrated_ids: tuple[str, ...]
    ready_for_review_ids: tuple[str, ...]
    blocked_ids: tuple[str, ...]
    failed_ids: tuple[str, ...]
    inbox_items: tuple[InboxItem, ...]
    input_check: dict[str, Any] | None = None
    """The whole check on the merged result (see :data:`INPUT_CHECK_KEY`), once it ran."""


TicketWorkerFn = Callable[[TicketExecutionContext], Awaitable[WorkerExecutionResult]]
TicketVerifierFn = Callable[["Ticket", "Path", str, str], Awaitable[TicketVerificationResult]]
ConflictRemediatorFn = Callable[[TicketExecutionContext], Awaitable[WorkerExecutionResult]]


def _git_sync(
    cwd: Path,
    *args: str,
    input_bytes: bytes | None = None,
    timeout: int = 30,
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(  # noqa: S603
        safe_git_argv(cwd, "-c", f"core.hooksPath={os.devnull}", *args),
        cwd=cwd,
        input=input_bytes,
        env=isolated_git_env(),
        capture_output=True,
        timeout=timeout,
        check=False,
    )


THREAD_NETWORK_MODES: tuple[str, ...] = ("off", "registries")
"""What a ticket's sandbox may reach: nothing, or the package registries only."""


def _isolated_sandbox_config(
    base: SandboxConfig | None, network: str = "off", granted_hosts: Sequence[str] = ()
) -> SandboxConfig:
    """Sandbox settings for a ticket's worker or check.

    The session's own network settings never carry over. *network* is ``off``
    or ``registries``: the package registries of the project's ecosystems,
    read-only, through the egress proxy, with a cache for the downloads.
    *granted_hosts* are the hosts the user allowed for this run; its check
    reaches them too, and nothing else opens (ADR-055).
    One command may run as long as a check, so a worker can run the full check too.
    """
    cfg = replace(base) if base is not None else SandboxConfig()
    registries = network == "registries"
    mode = "registries" if registries else "off"
    if granted_hosts:
        # The same modes the grant gave the worker (RequestHostAccessTool).
        mode = "allowlist" if registries else EXACT_HOSTS_MODE
    return replace(
        cfg,
        timeout_seconds=cfg.check_timeout_cap_seconds,
        network_enabled=False,
        network_mode=mode,
        writable_cache_mounts=registries,
        published_ports=[],
        allowed_egress_domains=list(granted_hosts),
        setup_command="",
        env_vars=sanitize_sandbox_env(dict(cfg.env_vars)),
    )


#: The harness commits a ticket's work on its branch; the worker must not.
_HARNESS_GIT_TOOLS = frozenset({"git_commit", "git_create_branch"})


def _without_git_writes(tools: ToolRegistry) -> ToolRegistry:
    """Drop the tools that commit or branch: the worktree's git data is read-only."""
    kept = ToolRegistry()
    for tool_def in tools.list_definitions():
        if tool_def.name not in _HARNESS_GIT_TOOLS:
            kept.register(tools.get(tool_def.name))
    return kept


def _format_ticket_prompt(ctx: TicketExecutionContext) -> str:
    lines = [
        f"Ticket: {ctx.ticket.title}",
        f"Kind: {ctx.ticket.kind.value}",
    ]
    if ctx.ticket.scope_globs:
        lines.append("Owned scope globs: " + ", ".join(ctx.ticket.scope_globs))
    lines.extend(["", "Goal:", ctx.ticket.goal])
    if ctx.spec_text:
        lines.extend(["", ctx.spec_text.strip()])
    follow_ups = [
        str(note).strip()
        for note in ctx.ticket.metadata.get(FOLLOW_UPS_KEY) or []
        if str(note).strip()
    ]
    if follow_ups:
        lines.extend(["", "Follow-up instructions (newest last; they refine the goal):"])
        lines.extend(f"- {note}" for note in follow_ups)
    if ctx.prior_verification_feedback:
        lines.extend(
            [
                "",
                "Previous verification attempt failed. Address the failures below:",
                ctx.prior_verification_feedback,
            ]
        )
    if ctx.conflict_context is not None:
        files_text = ", ".join(ctx.conflict_context.conflicted_files) or "(unspecified)"
        target_branch = ctx.conflict_context.target_branch
        lines.extend(
            [
                "",
                f"Integration against target branch '{target_branch}' conflicted on: {files_text}",
                f"Git conflict detail: {ctx.conflict_context.detail}",
            ]
        )
        if ctx.conflict_context.source_patch:
            lines.extend(
                ["", "Original verified patch to port cleanly:", ctx.conflict_context.source_patch]
            )
    return "\n".join(lines)


def _run_cost_usd(model: str, usage: Any) -> float:
    """Price a worker run from its token counts; 0 when the model has no known pricing."""
    from agent_forge.observability.cost import lookup_model_pricing

    pricing = lookup_model_pricing(model)
    if pricing is None:
        return 0.0
    return round(
        float(
            usage.prompt_tokens * pricing["input_cost_per_token"]
            + usage.completion_tokens * pricing["output_cost_per_token"]
        ),
        6,
    )


class SubagentTicketWorker:
    """Execute bounded tickets using DevSession, filtered tools, and isolated sandboxes."""

    def __init__(
        self,
        *,
        parent_config: AgentConfig,
        sandbox_config: SandboxConfig,
        llm_factory: Callable[[], LLMProvider],
        sandbox_factory: Callable[[SandboxConfig], Sandbox],
        parent_tools: ToolRegistry,
        react_loop_fn: Any = None,
        event_bus: EventBus | None = None,
        session_store: SessionStore | None = None,
        thread_network: str = "off",
        repo_root: Path | None = None,
    ) -> None:
        self._repo_root = repo_root
        self._parent_config = parent_config
        self._session_store = session_store
        self._sandbox_config = sandbox_config
        self._thread_network = thread_network
        self._llm_factory = llm_factory
        self._sandbox_factory = sandbox_factory
        self._parent_tools = parent_tools
        self._react_loop_fn = react_loop_fn or react_loop
        self._event_bus = event_bus
        self._active_sandboxes: set[Sandbox] = set()

    async def cleanup_active_sandboxes(self) -> None:
        """Stop any still-active sandboxes defensively after cancellation."""
        for sb in list(self._active_sandboxes):
            try:
                await sb.stop()
            finally:
                self._active_sandboxes.discard(sb)

    async def __call__(self, ctx: TicketExecutionContext) -> WorkerExecutionResult:
        """Run one ticket turn inside its isolated worktree and sandbox."""
        config = _isolated_sandbox_config(self._sandbox_config, self._thread_network)
        # A read-only worker has no shell and no worktree of its own.
        root = None if ctx.ticket.kind in _READ_ONLY_KINDS else self._repo_root
        async with inner_git(root, ctx.base_revision, ctx.worktree_path, config) as with_git:
            return await self._run_ticket(ctx, with_git)

    async def _run_ticket(
        self, ctx: TicketExecutionContext, child_sb_cfg: SandboxConfig
    ) -> WorkerExecutionResult:
        is_read_only = ctx.ticket.kind in _READ_ONLY_KINDS
        is_investigation = ctx.ticket.kind == TicketKind.INVESTIGATE
        if is_read_only:
            child_tools = build_read_only_registry(self._parent_tools)
        elif is_investigation:
            child_tools = build_investigate_registry(self._parent_tools)
        else:
            child_tools = _without_git_writes(
                build_worker_registry(self._parent_tools, allow_nested_subagents=False)
            )
        # A thread may ask for named hosts only when someone can answer (ADR-055).
        # A fresh tool per run keeps one run's grants out of every other run.
        can_request_hosts = not is_read_only and ctx.approval_gate.can_ask(HOST_ACCESS_CATEGORY)
        host_access = RequestHostAccessTool()
        if can_request_hosts:
            child_tools.register(host_access, replace=True)
        if ctx.passing is not None and not is_read_only:
            ctx.passing.watch(child_tools)
        prompt = _format_ticket_prompt(ctx)
        if not is_read_only and not is_investigation:
            prompt += describe_protected_paths(
                self._parent_config.protected_paths,
                allowed=self._parent_config.allow_check_changes,
            )
        scope_text = _worker_scope(
            is_read_only=is_read_only,
            is_investigation=is_investigation,
            thread_network=self._thread_network,
            can_request_hosts=can_request_hosts,
            command_limit_seconds=child_sb_cfg.timeout_seconds,
            repositories_note=describe_repositories(self._repo_root, child_sb_cfg.git_folders),
        )
        system_prompt = build_system_prompt(
            prompt,
            child_tools.list_definitions(),
            sandbox_backend=child_sb_cfg.backend,
            sandbox_image=child_sb_cfg.image,
            network_enabled=False,
            network_egress=describe_egress(child_sb_cfg, ctx.worktree_path),
            toolchains=describe_tools(child_sb_cfg),
            command_timeout_seconds=child_sb_cfg.timeout_seconds,
            prompt_scope=scope_text,
            workspace_dir=workspace_dir_for(
                child_sb_cfg.backend, str(ctx.worktree_path), runtime=child_sb_cfg.runtime
            ),
        )
        effective_approval = "auto" if is_read_only else ctx.approval_gate.mode
        # The ticket's budget is the explicit bound for its worker; the parent
        # chat's own per-run limit is sized for one conversation turn instead.
        budget = ctx.ticket.budget
        child_cfg = replace(
            self._parent_config,
            max_iterations=budget.max_iterations,
            max_tokens_per_run=budget.max_tokens,
            max_cost_usd=(
                budget.max_cost_usd
                if budget.max_cost_usd is not None
                else self._parent_config.max_cost_usd
            ),
            max_duration_seconds=(
                budget.max_duration_seconds
                if budget.max_duration_seconds is not None
                else self._parent_config.max_duration_seconds
            ),
            system_prompt=system_prompt,
            approval_mode=effective_approval,
        )
        session = DevSession(
            repo_path=str(ctx.worktree_path),
            id=worker_session_id(ctx.ticket.ticket_id, ctx.attempt),
            title=ctx.ticket.title,
            provider=child_cfg.provider,
            model=child_cfg.model,
            approval_mode=effective_approval,
        )
        run_id = f"{ctx.ticket.ticket_id}-a{ctx.attempt}"
        run = session.prepare_next_run(prompt, config=child_cfg, run_id=run_id)
        # A chat that read outside text wrote this task, or an earlier attempt read some.
        run.outside_text = thread_read_outside(ctx.ticket, self._session_store)
        sandbox = self._sandbox_factory(child_sb_cfg)
        llm = self._llm_factory()
        if self._session_store is not None:
            # Killed mid-run, the thread still shows the steps it finished (#901).
            begin_turn(session, prompt, run_id=run_id)
            with contextlib.suppress(OSError):
                self._session_store.save(session)
        started = False
        try:
            await sandbox.start(str(ctx.worktree_path), child_sb_cfg)
            started = True
            self._active_sandboxes.add(sandbox)
            await stop_on_cancel(
                lambda token: self._react_loop_fn(
                    run,
                    llm,
                    child_tools,
                    sandbox,
                    event_bus=self._event_bus,
                    emit_lifecycle=False,
                    approval_gate=ApprovalGate(mode="auto") if is_read_only else ctx.approval_gate,
                    base_revision=ctx.base_revision,
                    cancellation_token=token,
                    raise_on_cancel=True,
                ),
                "The thread was stopped",
            )
            session.record_turn(prompt=prompt, run=run)
            success = run.state == RunState.COMPLETED
            return WorkerExecutionResult(
                success=success,
                summary=_extract_last_assistant_text(run),
                error=run.error or ("" if success else f"Run ended with state {run.state.value}"),
                tokens_used=run.total_tokens.total_tokens,
                iterations=run.iterations,
                files_modified=tuple(_collect_modified_files(run)),
                session_id=session.id,
                # A token, cost, time or step limit stopped a healthy run: its work is kept.
                metadata={
                    "stopped_on_limit": run.state in (RunState.TIMEOUT, RunState.PAUSED),
                    "stopped_on_refusals": bool(refusal_stop(run)),
                    "budget_tokens": run.total_tokens.budget_tokens,
                    "prompt_tokens": run.total_tokens.prompt_tokens,
                    "completion_tokens": run.total_tokens.completion_tokens,
                    "cost_usd": _run_cost_usd(child_cfg.model, run.total_tokens),
                    # A broken environment fails a retry the same way (#755).
                    REPORTED_PROBLEMS_KEY: problems_from_run(run),
                    GRANTED_HOSTS_KEY: list(host_access.granted_hosts),
                },
            )
        finally:
            self._save_session(session, prompt, run)
            try:
                if started:
                    await sandbox.stop()
            finally:
                self._active_sandboxes.discard(sandbox)
                await llm.close()

    def _save_session(self, session: DevSession, prompt: str, run: Any) -> None:
        """Keep the worker's conversation so Studio can show it after the run."""
        if self._session_store is None:
            return
        try:
            if not session.turns:
                session.record_turn(prompt=prompt, run=run)
            end_turn(session)
            self._session_store.save(session)
        except Exception:  # noqa: BLE001 — a lost transcript must not fail the ticket
            return


async def _run_check(sandbox: Sandbox, command: str, limit: int) -> TicketVerificationResult:
    """Run the check *command* for at most *limit* seconds and say what it proved."""
    began = time.monotonic()
    result = await exec_keeping_output(sandbox, command, timeout_seconds=limit)
    if result.exit_code == 0:
        reason, summary = "verified", f"Independent check passed: `{command}`"
    elif result.exit_code == TIMEOUT_EXIT_CODE and time.monotonic() - began >= limit:
        # The clock decides, not only the status: a command can exit 124 by itself.
        reason = CHECK_TIMED_OUT_REASON
        summary = (
            f"Not checked: `{command}` did not finish in {_duration(limit)} and was stopped. "
            "Review the diff, or open a pull request and let your CI judge it."
        )
    else:
        reason = "check_failed"
        summary = f"Independent check failed (exit {result.exit_code}): `{command}`"
    return TicketVerificationResult(
        passed=result.exit_code == 0,
        summary=summary,
        command=command,
        exit_code=result.exit_code,
        stdout=result.stdout,
        stderr=result.stderr,
        reason=reason,
    )


async def _checkout_revision(
    repo_root: Path, revision: str, destination: Path
) -> TicketVerificationResult | None:
    """Clone *repo_root* at *revision* into *destination*; return a result when git fails."""
    clone_proc = await asyncio.to_thread(
        _git_sync,
        destination.parent,
        "clone",
        "--no-local",
        "--no-checkout",
        "--template=",
        "--",
        str(repo_root),
        str(destination),
    )
    if clone_proc.returncode != 0:
        return TicketVerificationResult(
            passed=False,
            summary="Failed to clone repository for independent verification.",
            stderr=clone_proc.stderr.decode(errors="replace").strip(),
            reason="verification_error",
        )
    checkout_proc = await asyncio.to_thread(
        _git_sync, destination, "checkout", "--detach", revision
    )
    if checkout_proc.returncode != 0:
        return TicketVerificationResult(
            passed=False,
            summary=f"Failed to check out base revision {revision}.",
            stderr=checkout_proc.stderr.decode(errors="replace").strip(),
            reason="verification_error",
        )
    return None


async def _apply_candidate(checkout: Path, patch: str) -> TicketVerificationResult | None:
    """Apply *patch* in *checkout*; return a result when it does not apply."""
    if not patch.strip():
        return None
    apply_proc = await asyncio.to_thread(
        _git_sync,
        checkout,
        "apply",
        "-",
        input_bytes=patch.encode(errors="surrogateescape"),
    )
    if apply_proc.returncode == 0:
        return None
    return TicketVerificationResult(
        passed=False,
        summary="Candidate patch failed to apply cleanly on independent checkout.",
        stderr=apply_proc.stderr.decode(errors="replace").strip(),
        reason="verification_error",
    )


async def _check_in_sandbox(
    checkout: Path,
    command: str,
    config: SandboxConfig,
    factory: Callable[[SandboxConfig], Sandbox],
    active_sandboxes: set[Sandbox] | None,
) -> TicketVerificationResult:
    """Run the check *command* on *checkout* in a sandbox of its own."""
    sandbox = factory(config)
    started = False
    if active_sandboxes is not None:
        active_sandboxes.add(sandbox)
    try:
        await sandbox.start(str(checkout), config)
        started = True
        return await _run_check(sandbox, command, config.timeout_seconds)
    finally:
        try:
            if started:
                await sandbox.stop()
        finally:
            if active_sandboxes is not None:
                active_sandboxes.discard(sandbox)


async def _check_spec(
    spec: TicketSpec,
    prepared: Path,
    repo_root: Path,
    base_revision: str,
    run: Callable[[Path, str], Awaitable[TicketVerificationResult]],
) -> TicketVerificationResult:
    """Judge the change in *prepared* by the approved spec's checks (#837)."""
    timed_out: list[str] = []

    async def _base() -> Path:
        base = prepared.parent / "base"
        failure = await _checkout_revision(repo_root, base_revision, base)
        if failure is not None:
            raise RuntimeError(failure.summary)
        write_frozen_files(spec.spec, base)
        return base

    async def _run(checkout: Path, command: str) -> ExecResult:
        done = await run(checkout, command)
        if done.reason == CHECK_TIMED_OUT_REASON:
            timed_out.append(command)
        return ExecResult(done.exit_code or 0, done.stdout, done.stderr)

    verdict = await judge(spec, prepared, _base, _run)
    passed = [str(item["id"]) for item in verdict.outcome.checks if item["exit_code"] == 0]
    label = f"{spec.spec.title} ({spec.spec.digest[:12]})"
    if not verdict.failed:
        return TicketVerificationResult(
            passed=True,
            summary=f"Spec {label}: checks passed: {', '.join(passed) or 'none due yet'}",
            exit_code=0,
            reason="verified",
            spec=verdict.outcome,
        )
    failed = verdict.failed
    # A check stopped at its limit says nothing, unless another one really failed.
    unknown = all(item.check.command in timed_out for item in failed)
    return TicketVerificationResult(
        passed=False,
        summary=(
            f"Spec {label}: checks {'not finished' if unknown else 'failed'}: "
            + ", ".join(item.check.id for item in failed)
        ),
        command=failed[0].check.command,
        exit_code=failed[0].exit_code,
        stderr="".join(item.output for item in failed),
        reason=CHECK_TIMED_OUT_REASON if unknown else "check_failed",
        spec=verdict.outcome,
    )


@dataclass(frozen=True)
class _Candidate:
    """A change to check, and where its check runs."""

    repo_root: Path
    base_revision: str
    patch: str
    spec: TicketSpec | None
    command: str
    limit: int
    """Seconds the check may take."""
    run: Callable[[Path, str, int], Awaitable[TicketVerificationResult]]
    """Runs a command on a checkout for at most some seconds."""


def _protected_change(
    candidate: _Candidate, checkout: Path, rules: VerifySettings | None, *, always: bool = False
) -> tuple[dict[str, str], TicketVerificationResult | None]:
    """Return what the candidate changes, and a failed result when the user protects it.

    Without *rules*, a list that cannot be made is left empty, unless *always*: a check
    mode needs the list, so its failure ends the check.
    """
    try:
        changed = changed_files(checkout, candidate.base_revision, candidate.patch)
    except (GuardError, OSError, subprocess.TimeoutExpired) as exc:
        if rules is None and not always:
            return {}, None
        return {}, TicketVerificationResult(
            passed=False,
            summary="Could not list the files the change touches.",
            stderr=str(exc),
            reason="verification_error",
        )
    why = tamper_summary(changed, rules) if rules is not None else ""
    if not why:
        return changed, None
    return changed, TicketVerificationResult(
        passed=False, summary=why, reason=CHECK_TAMPERED_REASON
    )


def _refuse_empty(patch: str, mode: str, *, allow_empty: bool) -> TicketVerificationResult | None:
    """Fail a change that is empty where one is needed. ``None`` lets the check go on."""
    if patch.strip() or (allow_empty and not mode):
        return None
    summary = "Worker produced no repository diff to verify."
    if mode:
        summary = "Nothing was changed, so no test shows the incident and nothing fixes it."
    return TicketVerificationResult(passed=False, summary=summary, reason="empty_patch")


async def _check_by_mode(
    mode: str,
    candidate: _Candidate,
    checkout: Path,
    changed: dict[str, str],
    rules: VerifySettings | None,
) -> tuple[TicketVerificationResult | None, str]:
    """Apply a ticket's check mode (#863).

    Returns a result that ends the check, or ``None`` and what the mode showed,
    which the usual check's summary then starts with.
    """
    if mode != TEST_FIRST:
        return None, ""
    if why := edited_existing_tests(changed, rules):
        return TicketVerificationResult(passed=False, summary=why, reason=CHECK_TAMPERED_REASON), ""
    if not candidate.command:
        return TicketVerificationResult(
            passed=False,
            summary=f"{NO_VERIFIER_SUMMARY} So no new test was shown to fail.",
            reason="no_verifier",
        ), ""
    verdict = await _test_first(candidate, checkout, changed, rules)
    if verdict.passed:
        return None, verdict.summary
    return TicketVerificationResult(
        passed=False,
        summary=verdict.summary,
        command=candidate.command,
        exit_code=verdict.exit_code,
        stdout=verdict.stdout,
        stderr=verdict.stderr,
        reason=verdict.reason,
    ), ""


async def _test_first(
    candidate: _Candidate, checkout: Path, changed: dict[str, str], rules: VerifySettings | None
) -> GuardVerdict:
    """Run the check on the base, then on the base with only the change's new tests."""
    base = checkout.parent / "base"
    texts: dict[str, str] = {}
    for rel in new_tests(changed, rules):
        source = checkout / rel
        if source.is_symlink() or not source.is_file():
            return GuardVerdict(False, f"The new test {rel} is not a regular file.", "check_failed")
        texts[rel] = source.read_text(encoding="utf-8", errors="replace")

    async def _on_base(folder: Path, tests: Sequence[str] = ()) -> TicketVerificationResult:
        # Each run gets a checkout of its own, so nothing one run leaves reaches the other.
        failure = await _checkout_revision(candidate.repo_root, candidate.base_revision, folder)
        if failure is not None:
            return failure
        for rel in tests:
            target = folder / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(checkout / rel, target, follow_symlinks=False)  # bytes and mode
        return await candidate.run(folder, candidate.command, candidate.limit)

    async def _base() -> TicketVerificationResult:
        return await _on_base(base)

    async def _with_tests(tests: list[str]) -> TicketVerificationResult:
        return await _on_base(checkout.parent / "base-with-tests", tests)

    return await new_tests_fail_first(
        changed, rules, texts, _base, _with_tests, timed_out_reason=CHECK_TIMED_OUT_REASON
    )


async def _check_command(
    candidate: _Candidate, checkout: Path, changed: dict[str, str], rules: VerifySettings | None
) -> TicketVerificationResult:
    """Run the candidate's check command, then the user's comparison when it passes."""
    if not candidate.command:
        return TicketVerificationResult(
            passed=False, summary=NO_VERIFIER_SUMMARY, reason="no_verifier"
        )
    deadline = time.monotonic() + candidate.limit
    # Read before the check runs: the check could alter the files.
    removed = await asyncio.to_thread(
        removed_code, changed, rules, checkout, candidate.base_revision
    )
    own = await candidate.run(checkout, candidate.command, candidate.limit)
    if not own.passed or rules is None:
        return own
    return await _with_original_tests(
        own, candidate, changed, rules, removed, checkout.parent, deadline
    )


async def _with_original_tests(
    passed: TicketVerificationResult,
    candidate: _Candidate,
    changed: dict[str, str],
    rules: VerifySettings,
    removed: RemovedCode | None,
    folder: Path,
    deadline: float,
) -> TicketVerificationResult:
    """Add to a passing result what the originals of the edited tests say."""

    async def _run_with_originals(files: list[str], limit: int) -> ExecResult:
        # A new checkout each time: build output of the edited tests must not be reused.
        with tempfile.TemporaryDirectory(dir=folder) as again:
            fresh = Path(again) / "checkout"
            failure = await _checkout_revision(
                candidate.repo_root, candidate.base_revision, fresh
            ) or await _apply_candidate(fresh, candidate.patch)
            if failure is not None:
                raise GuardError(failure.summary)
            await asyncio.to_thread(restore_originals, fresh, candidate.base_revision, files)
            if candidate.spec is not None:
                # An approved check file wins over the original, as in the first check.
                write_frozen_files(candidate.spec.spec, fresh)
            done = await candidate.run(fresh, candidate.command, limit)
            return ExecResult(done.exit_code or 0, done.stdout, done.stderr)

    compared = await original_tests(
        changed, rules, _run_with_originals, deadline=deadline, removed=removed
    )
    if compared is None:
        return passed
    summary = f"{passed.summary}. Original tests: {compared.summary()}"
    return replace(passed, summary=summary, original_tests=compared)


async def verify_patch_independently(
    *,
    repo_root: Path,
    base_revision: str,
    patch: str,
    ticket: Ticket,
    verifier_fn: TicketVerifierFn | None = None,
    verify_command: str = "",
    sandbox_config: SandboxConfig | None = None,
    sandbox_factory: Callable[[SandboxConfig], Sandbox] | None = None,
    active_sandboxes: set[Sandbox] | None = None,
    allow_empty: bool = False,
    thread_network: str = "off",
    granted_hosts: Sequence[str] = (),
    spec: TicketSpec | None = None,
    rules: VerifySettings | None = None,
) -> TicketVerificationResult:
    """Apply *patch* to a clean detached checkout at *base_revision* and verify independently.

    With ``allow_empty=True`` an empty *patch* verifies *base_revision* unchanged.
    The dispatcher uses this to detect a ticket that earlier work already satisfied.
    With *spec*, its approved check files replace the patch's, its checks run
    first, and *verifier_fn* or *verify_command* then has to pass as well.
    *rules* are the user's ``[verify]`` settings: a change to a protected file
    fails before any check runs, and a change that passes *verify_command* can
    be checked again with the tests it edits as they were before.
    """
    mode = check_mode(getattr(ticket, "metadata", None) or {})
    empty = _refuse_empty(patch, mode, allow_empty=allow_empty)
    if empty is not None:
        return empty
    cleaned_cmd = verify_command.strip()
    sandbox_cfg = _isolated_sandbox_config(sandbox_config, thread_network, granted_hosts)

    async def _run(
        checkout: Path, command: str, limit: int = sandbox_cfg.timeout_seconds
    ) -> TicketVerificationResult:
        factory = sandbox_factory or create_sandbox
        config = replace(sandbox_cfg, timeout_seconds=limit)
        # Every check gets git folders of its own, never the ones a worker could write.
        async with inner_git(repo_root, base_revision, checkout, config) as with_git:
            return await _check_in_sandbox(checkout, command, with_git, factory, active_sandboxes)

    limit = sandbox_cfg.timeout_seconds
    candidate = _Candidate(repo_root, base_revision, patch, spec, cleaned_cmd, limit, _run)

    with tempfile.TemporaryDirectory(prefix="af-super-verify-") as tmp_dir:
        verifier_dir = Path(tmp_dir) / "checkout"
        failure = await _checkout_revision(
            repo_root, base_revision, verifier_dir
        ) or await _apply_candidate(verifier_dir, patch)
        if failure is not None:
            return failure
        changed, failure = await asyncio.to_thread(
            _protected_change, candidate, verifier_dir, rules, always=bool(mode)
        )
        seen = record_check(changed, rules, _commands(candidate), unknown=_unlisted(patch, changed))
        finished = partial(_finished, seen, sandbox_cfg)
        if failure is not None:
            return replace(failure, check_record=seen)
        decided, shown = await _check_by_mode(mode, candidate, verifier_dir, changed, rules)
        if decided is not None:
            return finished(decided)

        # Read before any check runs: a check could alter the files.
        alike = await asyncio.to_thread(_named_like_command, candidate, verifier_dir, changed)

        judged: TicketVerificationResult | None = None
        if spec is not None:
            write_frozen_files(spec.spec, verifier_dir)
            judged = await _check_spec(spec, verifier_dir, repo_root, base_revision, _run)
            if not judged.passed or (spec.required and not (verifier_fn or cleaned_cmd)):
                return finished(_with_named_like_command(judged, alike))
        if verifier_fn is not None:
            own = await verifier_fn(ticket, verifier_dir, patch, base_revision)
        else:
            own = await _check_command(candidate, verifier_dir, changed, rules)
        if judged is not None:
            own = replace(own, summary=f"{judged.summary}. {own.summary}", spec=judged.spec)
        return finished(_with_named_like_command(_after(shown, own), alike))


def _finished(
    seen: CheckRecord, config: SandboxConfig, result: TicketVerificationResult
) -> TicketVerificationResult:
    """Add to *result* what the change did to its own check, and which setup was skipped."""
    return _with_setup_note(replace(result, check_record=seen), config)


def _after(shown: str, result: TicketVerificationResult) -> TicketVerificationResult:
    """Put what a check mode *shown* at the start of *result*'s summary."""
    return replace(result, summary=f"{shown}. {result.summary}") if shown else result


def _with_setup_note(
    result: TicketVerificationResult, config: SandboxConfig
) -> TicketVerificationResult:
    """Add to a failed *result* which setup of the project's container did not run."""
    note = "" if result.passed else describe_skipped_setup(config)
    return replace(result, summary=f"{result.summary.rstrip('.')}. {note}") if note else result


def _named_like_command(
    candidate: _Candidate, checkout: Path, changed: dict[str, str]
) -> NamedLikeCommand | None:
    """List what the candidate adds under a name its spec's or its own command uses."""
    if not candidate.patch.strip():
        return None
    return named_like_command(changed, _commands(candidate), checkout, candidate.base_revision)


def _unlisted(patch: str, changed: dict[str, str]) -> bool:
    """Whether the files of a change that is not empty could not be listed."""
    return bool(patch.strip()) and not changed


def _commands(candidate: _Candidate) -> list[str]:
    """Every command that checks the candidate: its spec's, then its own."""
    spec = candidate.spec
    commands = [check.command for check in spec.spec.commands] if spec is not None else []
    return [*commands, candidate.command]


def _with_named_like_command(
    result: TicketVerificationResult, alike: NamedLikeCommand | None
) -> TicketVerificationResult:
    """Add to a passing *result* what the change adds under a name of its check."""
    if not result.passed or not alike:
        return result
    return replace(result, summary=f"{result.summary}. {alike.summary()}", named_like_command=alike)


def _duration(seconds: int) -> str:
    """*seconds* in words: whole minutes when it is that, else seconds."""
    number, unit = (seconds // 60, "minute") if seconds % 60 == 0 else (seconds, "second")
    return f"{number} {unit}" if number == 1 else f"{number} {unit}s"


def is_unverified(ticket: Ticket) -> bool:
    """Return True when *ticket* is ready for review but no check finished on it."""
    reason = ticket.metadata.get("verification_reason")
    return reason in (UNVERIFIED_REASON, CHECK_TIMED_OUT_REASON)


def check_timed_out(ticket: Ticket) -> bool:
    """Return True when *ticket*'s own check was stopped at its time limit."""
    return ticket.metadata.get("verification_reason") == CHECK_TIMED_OUT_REASON


_FAILURE_OUTPUT_TAIL = 1500


def check_output_tail(verification: TicketVerificationResult) -> str:
    """The end of the check's output, which usually names what failed, or ``""``."""
    output = "\n".join(part.strip() for part in (verification.stdout, verification.stderr) if part)
    return output.strip()[-_FAILURE_OUTPUT_TAIL:]


def _failure_detail(verification: TicketVerificationResult) -> str:
    """Summary plus the end of the check output, which usually names what failed."""
    tail = check_output_tail(verification)
    return f"{verification.summary}\n\n{tail}" if tail else verification.summary


def _retry_skip_note(worker_result: WorkerExecutionResult) -> str:
    """Why a failed check is not retried, or ``""`` when a retry may help.

    A retry runs in the same environment, so when the worker reported that the
    environment is broken it would fail the same way at full cost (#755).
    """
    if has_environment_problem(worker_result.metadata.get(REPORTED_PROBLEMS_KEY) or []):
        return (
            " Not retried: the worker reported a problem with its environment,"
            " which a retry would hit again."
        )
    return ""


def _review_bundle_summary(ready_tickets: Sequence[Ticket]) -> str:
    unchecked = sum(1 for t in ready_tickets if is_unverified(t))
    total = len(ready_tickets)
    text = f"{total} ticket{'s' if total != 1 else ''} ready for review"
    if unchecked:
        text += f" ({unchecked} not checked)"
    return text
