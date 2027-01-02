"""Public Python API: run Agent Forge from your own code (#287).

Everything a host needs is importable from the top-level package::

    from agent_forge import Agent

    result = Agent(provider="anthropic", model="claude-haiku-5-5").run_sync(
        "Make the failing test pass", repo="path/to/repo", verify_command="pytest -q"
    )
    print(result.verified, result.patch)

The API has three replaceable seams:

- **Model loop** — :func:`agent_forge.react_loop`, or a ``react_loop_fn`` passed
  to :class:`Agent` with the same signature.
- **Execution sandbox** — any :class:`agent_forge.Sandbox` subclass, through
  ``sandbox_factory``.
- **Durable session log** — any :class:`agent_forge.SessionStore`, which opens a
  :class:`agent_forge.RunJournal` per run.

Names exported from ``agent_forge`` are covered by a compatibility test
(``tests/unit/test_public_api.py``); changing one is a breaking change.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import os
import shutil
import tempfile
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
    from datetime import timedelta

    from agent_forge.agent.approvals import ApprovalRequest
    from agent_forge.agent.contracts import CompletionContract
    from agent_forge.agent.frozen_spec import FrozenSpec
    from agent_forge.agent.journal import RunJournal
    from agent_forge.agent.models import AgentConfig, AgentRun
    from agent_forge.agent.structured_output import SubmitResultTool
    from agent_forge.agent.waiting_approvals import ApprovalAnswer, WaitingApproval, WaitingGate
    from agent_forge.config import ForgeConfig
    from agent_forge.llm.base import LLMProvider
    from agent_forge.orchestration.events import EventBus
    from agent_forge.sandbox.base import Sandbox, SandboxConfig
    from agent_forge.sdk_session import Session
    from agent_forge.stream import StreamEvent
    from agent_forge.tools.agent_tool import AgentTool
    from agent_forge.tools.base import Tool, ToolRegistry


class SessionStore(ABC):
    """Where a run's durable, append-only journal lives.

    Subclass it to keep journals somewhere other than local files, for example
    a database. The journal is what makes a run resumable and replayable.
    """

    @abstractmethod
    def open_journal(self, run_id: str) -> RunJournal:
        """Return the journal for *run_id*, creating it if needed."""


class FileSessionStore(SessionStore):
    """Journals as JSON Lines files under a folder (``~/.agent-forge/runs`` by default)."""

    def __init__(self, base_dir: str | Path | None = None) -> None:
        """Keep journals under *base_dir*, or the default runs folder."""
        self.base_dir = Path(base_dir).expanduser() if base_dir else None

    def open_journal(self, run_id: str) -> RunJournal:
        """Open ``<base_dir>/<run_id>/journal.jsonl``."""
        from agent_forge.agent.journal import RunJournal

        return RunJournal(run_id, base_dir=self.base_dir)


@dataclass(frozen=True)
class RunResult:
    """Outcome of one run.

    Attributes:
        run_id: The run's identifier (also its journal folder name).
        state: Final state: ``completed``, ``verification_failed``, ``failed``,
            ``timeout``, ``paused`` or ``cancelled``.
        verified: ``True`` when a verify command passed on a clean checkout.
        patch: The change as a Git patch, when the run was verified.
        artifacts: For a run with declared ``outputs``: each output file's
            content by workspace-relative path, as checked by the verifier.
        message: The model's last reply.
        error: Why the run did not complete, if it did not.
        iterations: Loop steps used.
        total_tokens: Tokens used across all model calls, those of delegated runs included.
        run: The full :class:`AgentRun`, for anything not summarized here.
        output: For a run with ``output_type``: the validated result, or
            ``None`` when the run ended without one.
        workspace: The folder the run worked on: *repo*, or the scratch
            folder (removed after the run unless kept).
        waiting_approval: What a ``paused`` run waits for, with
            ``Agent(wait_for_approval=True)``. Show it to a person, then call
            :meth:`Agent.resume`.
        cost_usd: Estimated cost, that of delegated runs included; 0 when the
            model's price is unknown.
        delegated: Runs of other agents that this run's tools started, in the
            order they ended.

    ``print(result)`` says in plain words how the run ended.
    """

    run_id: str
    state: str
    verified: bool
    patch: str
    message: str
    error: str | None
    iterations: int
    total_tokens: int
    run: AgentRun = field(repr=False)
    artifacts: dict[str, bytes] = field(default_factory=dict, repr=False)
    output: Any = None
    workspace: str = ""
    waiting_approval: WaitingApproval | None = None
    cost_usd: float = 0.0
    delegated: list[DelegatedResult] = field(default_factory=list, repr=False)

    @property
    def ok(self) -> bool:
        """Whether the run completed (and passed verification when one was set)."""
        return self.state == "completed"

    @classmethod
    def from_run(
        cls,
        run: AgentRun,
        *,
        output: Any = None,
        workspace: str = "",
        waiting_approval: WaitingApproval | None = None,
    ) -> RunResult:
        """Summarize a finished :class:`AgentRun`, with its structured *output* if any."""
        message = next(
            (
                m.content
                for m in reversed(run.messages)
                if m.role.value == "assistant" and m.content
            ),
            "",
        )
        verification = run.verification
        return cls(
            run_id=run.id,
            state=run.state.value,
            verified=bool(verification is not None and verification.passed),
            patch=verification.patch if verification is not None else "",
            message=message,
            error=run.error,
            iterations=run.iterations,
            total_tokens=run.total_tokens.total_tokens,
            run=run,
            artifacts=verification.artifact_bytes() if verification is not None else {},
            output=output,
            workspace=workspace,
            waiting_approval=waiting_approval,
            cost_usd=run.cost_usd,
            delegated=[DelegatedResult(tool, result) for tool, result in run.delegated],
        )

    def __str__(self) -> str:
        """How the run ended, why, and what it used."""
        used = f"{self.iterations} steps, {self.total_tokens:,} tokens, ${self.cost_usd:.4f}"
        return f"{_outcome(self)}\n({used})"


def _outcome(result: RunResult) -> str:
    check = result.run.verification
    if check is None:
        reason = f": {result.error}" if result.error else "."
        if result.state == "completed":
            return "Completed. No check was set, so nothing was verified."
        return f"Ended as {result.state}{reason}"
    if result.verified and result.ok:
        return f"Verified: `{check.command}` passed on a clean copy with the change."
    if result.verified:
        return f"The check passed, but the run ended as {result.state}: {result.error}"
    if check.reason == "empty_patch":
        return "Not verified: the agent changed no files."
    if check.exit_code:
        shown = (check.stdout + "\n" + check.stderr).strip().splitlines()[-15:]
        head = f"Not verified: `{check.command}` ended with exit code {check.exit_code}."
        return "\n".join([head, *shown])
    return f"Not verified: {check.reason}."


@dataclass(frozen=True)
class DelegatedResult:
    """A run that another agent made for this one.

    Attributes:
        tool: Name of the tool that started it.
        result: How it ended.
    """

    tool: str
    result: RunResult


def _load_spec(path: str | Path | None, digest: str | None, repo: Path) -> FrozenSpec | None:
    """Read a run's approved spec, if it has one."""
    from agent_forge.agent.frozen_spec import load_frozen_spec

    if path is not None:
        return load_frozen_spec(path, repo, expected_digest=digest)
    if digest is not None:
        msg = "spec_digest needs a spec: it is the digest that spec must have"
        raise ValueError(msg)
    return None


def _typed_result(
    output_type: Any, outputs: list[str] | None, *, has_check: bool
) -> tuple[SubmitResultTool | None, CompletionContract | None]:
    """The tool a run submits its typed result with, and the contract that asks for it."""
    if output_type is None:
        return None, None
    from agent_forge.agent.contracts import artifact_task_contract, coding_fix_contract
    from agent_forge.agent.structured_output import SubmitResultTool, result_contract

    submit = SubmitResultTool(output_type)
    base = None
    if outputs:
        base = artifact_task_contract()
    elif has_check:
        base = coding_fix_contract(has_verifier=True)
    return submit, result_contract(submit, base)


def _protect_check(
    agent_config: AgentConfig,
    protected_paths: list[str] | None,
    allow_check_changes: bool | None,
    *,
    verified: bool,
) -> str:
    """Add a run's own ``[verify]`` choices to *agent_config*; return the text for the task."""
    from agent_forge.agent.check_integrity import (
        describe_protected_paths,
        normalize_protected_paths,
    )

    if protected_paths and not verified:
        msg = "protected_paths need a verify_command or a spec: they are what it relies on"
        raise ValueError(msg)
    agent_config.protected_paths = normalize_protected_paths(
        [*agent_config.protected_paths, *(protected_paths or [])]
    )
    if allow_check_changes is not None:
        agent_config.allow_check_changes = allow_check_changes
    if not verified:
        return ""
    return describe_protected_paths(
        agent_config.protected_paths, allowed=agent_config.allow_check_changes
    )


class Agent:
    """A configured coding agent. Reuse one instance for many runs."""

    def __init__(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        config: ForgeConfig | None = None,
        max_iterations: int | None = None,
        max_cost_usd: float | None = None,
        approval_mode: str | None = None,
        hooks: list[dict[str, Any]] | None = None,
        sandbox_factory: Callable[[SandboxConfig], Sandbox] | None = None,
        tools_factory: Callable[[], ToolRegistry] | None = None,
        provider_factory: Callable[[str, str], LLMProvider] | None = None,
        session_store: SessionStore | None = None,
        react_loop_fn: Any = None,
        tools: Sequence[Tool | Callable[..., Any]] | None = None,
        on_approval: Callable[[ApprovalRequest], Awaitable[bool]] | None = None,
        instructions: str | None = None,
        profile: str | None = None,
        profiles_dir: str | Path | None = None,
        wait_for_approval: bool = False,
        approval_lifetime: timedelta | None = None,
    ) -> None:
        """Configure the agent.

        Args:
            provider: ``anthropic``, ``openai``, ``gemini``, ``openrouter`` or
                ``openai-compatible``. Defaults to the configured provider.
            model: Model id. Defaults to the provider's default model.
            api_key: Provider key. Defaults to the provider's environment
                variable or ``agent-forge auth`` key file.
            config: Settings to start from. Defaults to :func:`load_config`
                (user config, project ``agent-forge.toml``, environment).
            max_iterations: Loop step limit.
            max_cost_usd: Spend limit for one run.
            approval_mode: ``auto``, ``prompt`` or ``deny``.
            hooks: Lifecycle hook specs (see ``docs/features/lifecycle-hooks.md``),
                added after any configured hooks.
            sandbox_factory: Builds the sandbox from a :class:`SandboxConfig`.
            tools_factory: Builds the tool registry for each run.
            provider_factory: Builds the model client from ``(provider, api_key)``.
            session_store: Where journals live. Defaults to local files.
            react_loop_fn: Replacement for :func:`agent_forge.react_loop`.
            tools: Extra tools for every run, added to the default (or
                ``tools_factory``) tools: :class:`Tool` objects, or typed
                functions, which become :class:`FunctionTool` objects. Functions
                run in your process, not in the sandbox.
            on_approval: Asked before each gated tool call (a side-effecting
                function tool, a destructive command); return ``True`` to allow
                it. With it, ``approval_mode`` defaults to ``prompt``.
            instructions: Your app's own instructions, added to the system
                prompt after the built-in rules (which they do not replace).
            profile: An agent profile id (built-in, such as ``general``, or
                from *profiles_dir*). It sets the task guidance, scope, hooks
                and defaults for provider, model, steps and effort.
            profiles_dir: A folder of extra profile YAML files.
            wait_for_approval: Pause the run at a gated call instead of asking
                now. The program may end; :meth:`resume` takes the answer
                later. ``approval_mode`` then defaults to ``prompt``.
            approval_lifetime: How long an approval is accepted after the run
                paused. 24 hours by default.

        Raises:
            ValueError: Two extra tools share a name, or *wait_for_approval* is
                combined with *on_approval* or *react_loop_fn*.
            KeyError: *profile* does not exist.
        """
        from agent_forge.agent.waiting_approvals import DEFAULT_LIFETIME
        from agent_forge.config import load_config
        from agent_forge.sdk_waiting import check_waiting_options

        check_waiting_options(
            wait_for_approval=wait_for_approval,
            lifetime=approval_lifetime,
            on_approval=on_approval,
            react_loop_fn=react_loop_fn,
        )
        self.wait_for_approval = wait_for_approval
        self.approval_lifetime = approval_lifetime or DEFAULT_LIFETIME
        asks = on_approval is not None or wait_for_approval
        self.profile = _load_profile(profile, profiles_dir) if profile else None
        cfg = config.model_copy(deep=True) if config is not None else load_config()
        _apply_settings(
            cfg,
            self.profile,
            provider=provider,
            model=model,
            max_iterations=max_iterations,
            max_cost_usd=max_cost_usd,
            approval_mode=approval_mode or ("prompt" if asks else None),
        )
        self.config = cfg
        from agent_forge.observability.logger import setup_logging

        # A no-op when the CLI already configured logging. Inside an app, only
        # warnings show unless the developer asked for a level.
        setup_logging(
            level=_sdk_log_level(cfg, explicit_config=config is not None),
            log_file=cfg.logging.log_file,
            console_format=cfg.logging.format,
            library=True,
        )
        self._api_key = api_key
        self._hooks = list(hooks or [])
        self.sandbox_factory = sandbox_factory
        self.tools_factory = tools_factory
        self.provider_factory = provider_factory
        self.session_store = session_store or FileSessionStore()
        self.react_loop_fn = react_loop_fn
        self.tools = _as_tools(tools or ())
        self.on_approval = on_approval
        self.instructions = instructions
        self._stream_text = False

    @property
    def provider(self) -> str:
        """The provider runs use."""
        return self.config.agent.default_provider

    @property
    def model(self) -> str:
        """The model runs use."""
        return self.config.agent.default_model

    def _resolve_api_key(self) -> str:
        """The provider's key.

        Raises:
            ValueError: The provider needs a key and none is set.
        """
        if self._api_key is not None:
            return self._api_key
        from agent_forge.llm.credentials import missing_key_help, resolve_api_key
        from agent_forge.llm.qualification import is_api_key_required

        settings = self.config.providers.get(self.provider)
        if settings is None:
            return ""
        key = resolve_api_key(settings.api_key_env).value
        # A custom client or a routing table brings its own keys.
        own_client = self.provider_factory is not None or self.config.routing.enabled
        if not key and not own_client and is_api_key_required(self.config, self.provider):
            raise ValueError(missing_key_help(self.provider, settings.api_key_env))
        return key

    def as_tool(
        self,
        name: str,
        description: str,
        *,
        repo: str | Path | None = None,
        verify_command: str | None = None,
        outputs: list[str] | None = None,
        output_type: Any = None,
        files: Mapping[str, str | bytes] | None = None,
        protected_paths: list[str] | None = None,
    ) -> AgentTool:
        """Let another agent call this one, as a tool that takes a task.

        ::

            fixer = Agent(instructions="You fix bugs.").as_tool(
                "fix_bug", "Fix a described bug.", repo="app/", verify_command="make test"
            )
            lead = Agent(tools=[fixer])
            result = lead.run_sync("Customer email: ...")
            result.delegated[0].result.patch   # the checked change

        The called agent works on a copy of *repo* (the committed files), so
        nothing it does changes *repo*. With *verify_command* its patch is
        checked as in :meth:`run` and the caller is told whether it passed.

        Its tokens and cost count for the calling run and against that run's
        limits. When this agent has no ``on_approval``, the calling agent's is
        asked; the stricter ``approval_mode`` of the two applies.

        Args:
            name: Tool name the calling model sees.
            description: When to use it, for the calling model.
            repo: As in :meth:`run`, but always worked on as a copy.
            verify_command: As in :meth:`run`.
            outputs: As in :meth:`run`.
            output_type: As in :meth:`run`; the caller gets the value as JSON.
            files: As in :meth:`run`.
            protected_paths: As in :meth:`run`.

        Raises:
            ValueError: *name* is not a valid tool name, or this agent waits
                for approvals: a tool call cannot pause its caller.
        """
        if self.wait_for_approval:
            msg = (
                "An agent with wait_for_approval=True cannot be a tool: its caller cannot "
                "pause halfway through a call. Use on_approval, or make its actions tools "
                "of the calling agent"
            )
            raise ValueError(msg)
        from agent_forge.tools.agent_tool import AgentTool

        return AgentTool(
            self,
            name,
            description,
            repo=repo,
            verify_command=verify_command,
            outputs=outputs,
            output_type=output_type,
            files=files,
            protected_paths=protected_paths,
        )

    def _asking_as(self, caller: Agent) -> Agent:
        """A copy of this agent for *caller* to call, with its approvals at least as strict."""
        clone = copy.copy(self)
        clone.config = self.config.model_copy(deep=True)
        strictness = ("auto", "prompt", "deny")
        clone.config.agent.approval_mode = max(
            self.config.agent.approval_mode,
            caller.config.agent.approval_mode,
            key=strictness.index,
        )
        if clone.on_approval is None:
            clone.on_approval = caller.on_approval
        return clone

    async def _run_on_copy(
        self, task: str, *, repo: str | Path | None, verify_command: str | None, **options: Any
    ) -> RunResult:
        """Run without touching *repo*, also when nothing checks the result."""
        if repo is None or verify_command is not None:
            return await self.run(task, repo=repo, verify_command=verify_command, **options)
        from agent_forge.agent.verification import VerificationWorkspace

        with VerificationWorkspace(str(Path(repo).expanduser()), "true") as scratch:
            return await self.run(task, repo=scratch.workspace, **options)

    async def run(
        self,
        task: str,
        *,
        repo: str | Path | None = None,
        verify_command: str | None = None,
        base_revision: str | None = None,
        event_bus: EventBus | None = None,
        outputs: list[str] | None = None,
        output_type: Any = None,
        files: Mapping[str, str | bytes] | None = None,
        keep_workspace: bool = False,
        protected_paths: list[str] | None = None,
        allow_check_changes: bool | None = None,
        spec: str | Path | None = None,
        spec_digest: str | None = None,
    ) -> RunResult:
        """Run *task* on the repository at *repo* and return its result.

        With *verify_command*, the agent works on a scratch copy and the
        command runs on a clean checkout with the agent's patch applied; the
        result's ``verified`` and ``patch`` report it. The repository at
        *repo* is not modified. Without it, the agent edits *repo* in place.

        With *outputs* as well, the result is those files instead of a patch:
        only they are copied onto a clean copy of *repo* before the check
        runs, and ``artifacts`` returns them. *repo* need not be a Git
        repository.

        Without *repo*, the run works in a new scratch folder, seeded with
        *files*, which is removed afterwards unless *keep_workspace* is set.
        Without a profile, such a run uses the ``general`` task guidance
        instead of the coding one.

        Args:
            task: What to do, in plain language.
            repo: Path of the repository or folder. ``None`` for a scratch folder.
            verify_command: Shell command that must pass for the run to count.
            base_revision: Revision to verify against (defaults to ``HEAD``).
            event_bus: Receives lifecycle, tool and token events while running.
            outputs: Paths or globs, relative to *repo*, of the files the task
                must produce. Requires *verify_command*.
            output_type: A type the result must have (a Pydantic model, a
                dataclass, ``list[str]``...). The agent submits it with a
                ``submit_result`` tool; ``RunResult.output`` holds the validated
                value. The run fails if it ends without a valid result.
            files: For a scratch run: relative path to content, written
                before the run starts.
            keep_workspace: Keep the scratch folder; ``RunResult.workspace``
                gives its path.
            protected_paths: Paths or globs, relative to *repo*, that the check
                relies on, such as ``["tests"]``. A change to one ends the run
                with ``check_tampered``. Added to ``verify.protected_paths``
                from the configuration. Requires *verify_command*.
            allow_check_changes: Let this run change protected files. They are
                still listed in ``result.run.verification.integrity``.
            spec: Path of an approved change spec. Its acceptance checks decide
                the run, with or without *verify_command*, and use the approved
                files whatever the agent edits. ``result.run.verification.spec``
                has each check's result.
            spec_digest: The digest you approved. The run does not start when
                *spec* has another one.

        Raises:
            SpecError: *spec* is not approved, or differs from what was approved.
                A ``ValueError``.
            ValueError: *outputs* or *protected_paths* is given without
                *verify_command* or *spec*, a path is not relative to *repo*,
                *files* is given with *repo*, or the agent waits for approvals
                and the run has a check.
            TypeError: *output_type* has no JSON Schema.
        """
        if files and repo is not None:
            msg = "files seed a scratch folder; pass them without repo"
            raise ValueError(msg)
        if self.wait_for_approval and (verify_command is not None or spec is not None):
            msg = (
                "wait_for_approval does not work with verify_command or spec yet: "
                "the copy they check is not kept while the run waits"
            )
            raise ValueError(msg)
        from agent_forge.agent.delegation import calling_run

        scratch = _make_scratch(files or {}) if repo is None else None
        target = scratch if scratch is not None else Path(repo or ".").expanduser().resolve()
        repo_path = str(target)
        gate, hold = None, contextlib.nullcontext()
        if self.wait_for_approval:
            gate, hold = self._waiting_gate(
                scratch=scratch is not None,
                remove_folder=scratch is not None and not keep_workspace,
                output_type=output_type is not None,
            )
        try:
            with hold:
                working = self._run_in(
                    task,
                    repo_path,
                    verify_command=verify_command,
                    base_revision=base_revision,
                    event_bus=event_bus,
                    outputs=outputs,
                    output_type=output_type,
                    scratch=scratch is not None,
                    stream_text=self._stream_text,
                    protected_paths=protected_paths,
                    allow_check_changes=allow_check_changes,
                    spec=_load_spec(spec, spec_digest, target),
                    gate=gate,
                )
                if calling_run() is None:
                    return await working
                # A run inside another run's tool call gets its own context, so that
                # its trace, hooks and folder do not replace the caller's.
                return await asyncio.create_task(working)
        finally:
            paused = gate is not None and gate.waiting is not None
            if scratch is not None and not keep_workspace and not paused:
                shutil.rmtree(scratch, ignore_errors=True)

    async def _run_in(
        self,
        task: str,
        repo_path: str,
        *,
        verify_command: str | None,
        base_revision: str | None,
        event_bus: EventBus | None,
        outputs: list[str] | None,
        output_type: Any,
        scratch: bool,
        stream_text: bool = False,
        dev_session: Any = None,
        protected_paths: list[str] | None = None,
        allow_check_changes: bool | None = None,
        spec: FrozenSpec | None = None,
        gate: WaitingGate | None = None,
        saved_run: AgentRun | None = None,
    ) -> RunResult:
        from agent_forge.agent.approvals import ApprovalGate
        from agent_forge.agent.delegation import add_to_caller, calling_run, limit_to_caller
        from agent_forge.agent.frozen_spec import describe_spec
        from agent_forge.agent.runner import build_agent_config, run_agent_task
        from agent_forge.agent.structured_output import describe_result_request
        from agent_forge.agent.verification import VerificationWorkspace, describe_outputs

        agent_config = build_agent_config(
            self.config, self.provider, profile=self.profile, repo_path=repo_path
        )
        agent_config.model = self.model
        agent_config.hooks = [*agent_config.hooks, *self._hooks]
        api_key = self._resolve_api_key()
        caller = calling_run()
        if caller is not None:
            limit_to_caller(agent_config, caller)
        if dev_session is not None:
            agent_config.usage_notes = False  # a conversation, not a countdown
        has_check = verify_command is not None or spec is not None
        if spec is not None:
            agent_config.frozen_spec = spec.to_record()
            task += describe_spec(spec)
        if outputs and not has_check:
            msg = "outputs need a verify_command or a spec: the outputs are what it checks"
            raise ValueError(msg)
        task += describe_outputs(outputs)
        task += _protect_check(
            agent_config,
            protected_paths,
            allow_check_changes,
            verified=has_check,
        )
        submit, contract = _typed_result(output_type, outputs, has_check=has_check)
        if submit is not None:
            task += describe_result_request()
        workspace_cm: Any = (
            VerificationWorkspace(
                repo_path,
                verify_command,
                base_revision=base_revision,
                outputs=outputs,
                protected_paths=agent_config.protected_paths,
                allow_check_changes=agent_config.allow_check_changes,
                compare_original_tests=agent_config.compare_original_tests,
                test_paths=agent_config.test_paths,
                spec=spec,
            )
            if has_check
            else contextlib.nullcontext()
        )
        holder: dict[str, RunJournal] = {}

        def _journal_for(run_id: str) -> RunJournal:
            holder[run_id] = self.session_store.open_journal(run_id)
            return holder[run_id]

        approval_gate: ApprovalGate | None = gate
        if self.on_approval is not None:
            approval_gate = ApprovalGate(
                mode=self.config.agent.approval_mode, callback=self.on_approval
            )
        with workspace_cm as workspace:
            run = await run_agent_task(
                task,
                str(workspace.workspace) if workspace is not None else repo_path,
                self.config,
                agent_config,
                self.provider,
                api_key,
                event_bus=event_bus,
                approval_gate=approval_gate,
                completion_contract=contract,
                tools_factory=self._run_tools_factory([submit] if submit is not None else []),
                sandbox_factory=self.sandbox_factory,
                provider_factory=self.provider_factory,
                react_loop_fn=self.react_loop_fn,
                stream_tokens=stream_text,
                verification=workspace,
                journal_factory=_journal_for,
                prompt_scope=self.profile.prompt_scope if self.profile else None,
                task_guidance=self._task_guidance(scratch=scratch),
                instructions=self.instructions,
                dev_session=dev_session,
                run_id=gate.run_id if gate is not None else None,
                saved_run=saved_run,
            )
        output = submit.value if submit is not None and submit.submitted else None
        result = RunResult.from_run(
            run,
            output=output,
            workspace=repo_path,
            waiting_approval=gate.waiting if gate is not None else None,
        )
        if caller is not None:
            add_to_caller(caller, run, result)
        elif result.state == "verification_failed":
            from agent_forge.observability import get_logger

            get_logger("sdk").warning("run_not_verified", reason=str(result))
        return result

    def _waiting_gate(self, **context: bool) -> tuple[WaitingGate, Any]:
        """The gate of a new run that may pause, and the hold on that run."""
        from agent_forge.agent.waiting_approvals import WaitingGate, only_runner

        run_id = str(uuid.uuid4())
        gate = WaitingGate(
            run_id,
            mode=self.config.agent.approval_mode,
            lifetime=self.approval_lifetime,
            context=context,
        )
        return gate, only_runner(run_id)

    def waiting_approval(self, run_id: str) -> WaitingApproval | None:
        """What the paused run *run_id* waits for, or ``None`` when nothing waits.

        Raises:
            WaitingApprovalError: *run_id* is not a run id, or its record
                cannot be read.
        """
        from agent_forge.agent.waiting_approvals import waiting_approval

        return waiting_approval(run_id)

    async def resume(
        self,
        run_id: str,
        answer: ApprovalAnswer | None = None,
        *,
        output_type: Any = None,
        event_bus: EventBus | None = None,
    ) -> RunResult:
        """Continue a run that paused for an approval, maybe in another process.

        Create the agent as for the run that paused: same provider, model and
        tools. The call goes through its checks again, and *answer* counts only
        for the exact action it names. An approved action runs once. The result
        may be ``paused`` again, at the next action or because this one changed.

        Args:
            run_id: ``RunResult.run_id`` of the paused run.
            answer: The person's answer. ``None`` asks again, for example after
                the approval expired, or continues a run that was cut off after
                its answer was used.
            output_type: The same type as for the run that paused.
            event_bus: Receives events while running.

        Raises:
            WaitingApprovalError: The run does not wait, is working now, or the
                answer is for another action, was used or came too late. A
                ``ValueError``.
            ValueError: The agent or *output_type* differs from the paused run's.
        """
        from agent_forge.sdk_waiting import resume_run

        return await resume_run(self, run_id, answer, output_type=output_type, event_bus=event_bus)

    def resume_sync(
        self, run_id: str, answer: ApprovalAnswer | None = None, *, output_type: Any = None
    ) -> RunResult:
        """Blocking form of :meth:`resume`, for scripts without an event loop."""
        return asyncio.run(self.resume(run_id, answer, output_type=output_type))

    def _task_guidance(self, *, scratch: bool) -> str | None:
        """The profile's guidance; a scratch run without one uses ``general``."""
        profile = self.profile
        if profile is None and scratch:
            profile = _load_profile("general", None)
        guidance = getattr(profile, "task_guidance", None)
        return guidance if isinstance(guidance, str) else None

    def _run_tools_factory(self, run_tools: list[Tool]) -> Callable[[], ToolRegistry] | None:
        """The tools factory for a run: the configured one plus :attr:`tools`."""
        from agent_forge.tools.agent_tool import AgentTool

        extra = [
            *(t.for_caller(self) if isinstance(t, AgentTool) else t for t in self.tools),
            *run_tools,
        ]
        if not extra:
            return self.tools_factory
        base = self.tools_factory

        def _factory() -> ToolRegistry:
            if base is None:
                from agent_forge.tools import create_default_registry

                registry = create_default_registry()
            else:
                registry = base()
            for tool in extra:
                if registry.has(tool.name):
                    msg = (
                        f"Tool name '{tool.name}' is already used by a built-in tool; "
                        "give your tool another name."
                    )
                    raise ValueError(msg)
                registry.register(tool)
            return registry

        return _factory

    async def stream(self, task: str, **run_options: Any) -> AsyncIterator[StreamEvent]:
        """Run *task* like :meth:`run`, yielding events while it works.

        Takes the same keyword arguments as :meth:`run` (except ``event_bus``).
        The last event is :class:`RunFinished`, which carries the
        :class:`RunResult`. Leaving the loop early cancels the run.

        Example::

            async for event in agent.stream("Fix the test", repo="."):
                if isinstance(event, TextDelta):
                    print(event.text, end="")
        """
        from agent_forge.stream import stream_run

        if "event_bus" in run_options:
            msg = "stream() creates its own event bus; use run(event_bus=...) instead"
            raise TypeError(msg)

        async def _start(bus: EventBus) -> RunResult:
            clone = copy.copy(self)
            clone._stream_text = True
            return await clone.run(task, event_bus=bus, **run_options)

        async for event in stream_run(_start):
            yield event

    def session(
        self,
        *,
        repo: str | Path | None = None,
        files: Mapping[str, str | bytes] | None = None,
        resume: str | None = None,
        sessions_dir: str | Path | None = None,
        persist: bool = True,
    ) -> Session:
        """Start, or resume, a multi-turn conversation with this agent.

        Each :meth:`Session.send` is one turn that sees the earlier turns.
        The agent edits *repo* in place (there is no verify step per turn).
        Without *repo*, the session works in a scratch folder seeded with
        *files*, removed by :meth:`Session.close`.

        Args:
            repo: The folder to work on, or ``None`` for a scratch folder.
            files: Files for the scratch folder.
            resume: Id of a saved session to continue; its folder is used.
            sessions_dir: Where sessions are saved
                (``~/.agent-forge/sessions`` by default).
            persist: Save the session after every turn, so it can be resumed.

        Raises:
            ValueError: The agent waits for approvals, which a session cannot.
        """
        if self.wait_for_approval:
            msg = "A session cannot pause for an approval yet; use on_approval"
            raise ValueError(msg)
        from agent_forge.sdk_session import Session

        return Session.open(
            self,
            repo=repo,
            files=files,
            resume=resume,
            sessions_dir=sessions_dir,
            persist=persist,
        )

    def run_sync(
        self,
        task: str,
        *,
        repo: str | Path | None = None,
        verify_command: str | None = None,
        base_revision: str | None = None,
        event_bus: EventBus | None = None,
        outputs: list[str] | None = None,
        output_type: Any = None,
        files: Mapping[str, str | bytes] | None = None,
        keep_workspace: bool = False,
        protected_paths: list[str] | None = None,
        allow_check_changes: bool | None = None,
        spec: str | Path | None = None,
        spec_digest: str | None = None,
    ) -> RunResult:
        """Blocking form of :meth:`run`, for scripts without an event loop."""
        return asyncio.run(
            self.run(
                task,
                repo=repo,
                verify_command=verify_command,
                base_revision=base_revision,
                event_bus=event_bus,
                outputs=outputs,
                output_type=output_type,
                files=files,
                keep_workspace=keep_workspace,
                protected_paths=protected_paths,
                allow_check_changes=allow_check_changes,
                spec=spec,
                spec_digest=spec_digest,
            )
        )


def _sdk_log_level(cfg: ForgeConfig, *, explicit_config: bool) -> str:
    """The log level for an app that embeds the SDK.

    As with interactive CLI commands, apps show warnings and errors only, so
    the agent does not flood the host program's output. Set
    ``AGENT_FORGE_LOGGING_LEVEL``, or pass a ``config`` whose ``logging.level``
    was set, to choose another level.
    """
    if os.environ.get("AGENT_FORGE_LOGGING_LEVEL"):
        return cfg.logging.level
    if explicit_config and "level" in cfg.logging.model_fields_set:
        return cfg.logging.level
    return "WARNING"


def _apply_settings(
    cfg: ForgeConfig,
    profile: Any,
    *,
    provider: str | None,
    model: str | None,
    max_iterations: int | None,
    max_cost_usd: float | None,
    approval_mode: str | None,
) -> None:
    """Apply explicit arguments, then the profile's defaults, to *cfg*."""
    if profile is not None:
        provider = provider or profile.llm_provider
        model = model or profile.llm_model
        max_iterations = max_iterations if max_iterations is not None else profile.max_iterations
        if profile.reasoning_effort:
            cfg.agent.reasoning_effort = profile.reasoning_effort
    if provider:
        cfg.agent.default_provider = provider
        if not model and provider in cfg.providers:
            cfg.agent.default_model = cfg.providers[provider].default_model
    if model:
        cfg.agent.default_model = model
    if max_iterations is not None:
        cfg.agent.max_iterations = max_iterations
    if max_cost_usd is not None:
        cfg.agent.max_cost_usd = max_cost_usd
    if approval_mode is not None:
        cfg.agent.approval_mode = approval_mode  # type: ignore[assignment]


def _load_profile(name: str, profiles_dir: str | Path | None) -> Any:
    from agent_forge.profiles import get_profile, load_profiles

    extra = [Path(profiles_dir).expanduser()] if profiles_dir else None
    return get_profile(name, load_profiles(extra))


def _make_scratch(files: Mapping[str, str | bytes]) -> Path:
    """A new temporary folder with *files* written into it."""
    from agent_forge.sdk_waiting import SCRATCH_PREFIX

    root = Path(tempfile.mkdtemp(prefix=SCRATCH_PREFIX)).resolve()
    for name, content in files.items():
        target = (root / name).resolve()
        if not target.is_relative_to(root):
            shutil.rmtree(root, ignore_errors=True)
            msg = f"File path must be inside the workspace: {name!r}"
            raise ValueError(msg)
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8")
    return root


def _as_tools(items: Sequence[Tool | Callable[..., Any]]) -> list[Tool]:
    from agent_forge.tools.base import Tool
    from agent_forge.tools.function_tool import FunctionTool

    tools = [item if isinstance(item, Tool) else FunctionTool(item) for item in items]
    names = [tool.name for tool in tools]
    duplicates = sorted({n for n in names if names.count(n) > 1})
    if duplicates:
        msg = f"Two tools share a name: {', '.join(duplicates)}"
        raise ValueError(msg)
    return tools


def run(
    task: str,
    *,
    repo: str | Path | None = None,
    verify_command: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    outputs: list[str] | None = None,
    output_type: Any = None,
    **agent_options: Any,
) -> RunResult:
    """Run one task with a one-off :class:`Agent` and block until it ends.

    Args:
        task: What to do.
        repo: Repository or folder path.
        verify_command: Command that must pass on a clean checkout.
        provider: Model provider.
        model: Model id.
        outputs: Files the task must produce, checked instead of a patch.
        output_type: Type of the structured result to return in ``output``.
        **agent_options: Any other :class:`Agent` argument.
    """
    agent = Agent(provider=provider, model=model, **agent_options)
    return agent.run_sync(
        task, repo=repo, verify_command=verify_command, outputs=outputs, output_type=output_type
    )


__all__ = ["Agent", "DelegatedResult", "FileSessionStore", "RunResult", "SessionStore", "run"]
