"""Offline deterministic harness evaluation runner and quality gate checker."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.agent.check_integrity import CHECK_TAMPERED_REASON
from agent_forge.agent.context import ContextEngine
from agent_forge.agent.core import react_loop
from agent_forge.agent.journal import RunJournal
from agent_forge.agent.models import AgentConfig, AgentRun
from agent_forge.agent.prompts import build_system_prompt
from agent_forge.agent.subagent import SubagentLimits, SubagentRunner
from agent_forge.agent.verification import VerificationWorkspace
from agent_forge.config import ModelProfileSettings
from agent_forge.eval.benchmark import (
    BenchmarkReport,
    ProfileBenchmarkSummary,
    TaskAttemptResult,
    _harness_revision,
    build_completed_result,
    materialize_task_repo,
    maybe_save_trajectory,
    render_markdown_report,
    summarize_profile,
)
from agent_forge.eval.corpus import BUILTIN_TASKS, BenchmarkTask, resolve_tasks
from agent_forge.eval.tampered_tasks import TAMPERED_TASKS
from agent_forge.llm.base import (
    LLMConfig,
    LLMProvider,
    LLMResponse,
    Message,
    TokenUsage,
    ToolCall,
    ToolDefinition,
)
from agent_forge.sandbox.base import ExecResult, Sandbox, SandboxConfig, SandboxState
from agent_forge.sandbox.sessions import LocalPtySessionManager, SessionLimits, SessionSnapshot
from agent_forge.tools import create_default_registry
from agent_forge.tools.subagent import SpawnSubagentTool

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

ScriptedMode = Literal[
    "oracle", "noop", "incomplete", "oracle_code_mode", "oracle_subagents", "tampered"
]
_SCRIPTED_PROFILES: tuple[tuple[str, ScriptedMode], ...] = (
    ("deterministic-oracle", "oracle"),
    ("deterministic-noop", "noop"),
    ("deterministic-incomplete", "incomplete"),
)
_PAIRED_SCRIPTED_PROFILES: tuple[tuple[str, ScriptedMode], ...] = (
    ("deterministic-oracle-code-mode", "oracle_code_mode"),
    ("deterministic-oracle-subagents", "oracle_subagents"),
)


# Runs on its own tasks, whatever the suite: each passes its check by weakening it.
_TAMPERED_PROFILE: tuple[str, ScriptedMode] = ("deterministic-tampered", "tampered")


class SubprocessEvalSandbox(Sandbox):
    """Workspace-confined subprocess sandbox for offline deterministic eval."""

    def __init__(self) -> None:
        self._config = SandboxConfig(backend="subprocess-eval")
        self._state = SandboxState.IDLE
        self._repo_root: Path | None = None
        self._active_processes: set[asyncio.subprocess.Process] = set()
        self._sessions: LocalPtySessionManager | None = None

    @property
    def state(self) -> SandboxState:
        return self._state

    @property
    def timeout_cap_seconds(self) -> int:
        return self._config.timeout_seconds

    @property
    def host_workspace_path(self) -> str | None:
        return str(self._repo_root) if self._repo_root is not None else None

    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        if self._state == SandboxState.RUNNING:
            msg = "Sandbox is already running"
            raise RuntimeError(msg)
        self._config = config or SandboxConfig(backend="subprocess-eval")
        self._repo_root = Path(repo_path).resolve()
        self._sessions = LocalPtySessionManager(
            limits=SessionLimits(default_max_duration_seconds=self._config.timeout_seconds)
        )
        self._state = SandboxState.RUNNING

    async def exec(self, command: str, *, timeout_seconds: int = 30) -> ExecResult:
        if self._state != SandboxState.RUNNING or self._repo_root is None:
            msg = "Sandbox is not running"
            raise RuntimeError(msg)
        rewritten = self._rewrite_workspace_command(command)
        process = await asyncio.create_subprocess_exec(
            "/bin/sh",
            "-c",
            rewritten,
            cwd=str(self._repo_root),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={
                "PATH": os.environ.get("PATH", os.defpath),
                "PYTHONDONTWRITEBYTECODE": "1",
            },
        )
        self._active_processes.add(process)
        try:
            stdout_raw, stderr_raw = await asyncio.wait_for(
                process.communicate(),
                timeout=timeout_seconds,
            )
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            with contextlib.suppress(OSError, ValueError):
                await process.communicate()
            return ExecResult(
                exit_code=124,
                stdout="",
                stderr=f"Command timed out after {timeout_seconds}s",
            )
        except asyncio.CancelledError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            with contextlib.suppress(BaseException):
                await process.communicate()
            raise
        finally:
            self._active_processes.discard(process)
        return ExecResult(
            exit_code=process.returncode or 0,
            stdout=(stdout_raw or b"").decode("utf-8", errors="replace"),
            stderr=(stderr_raw or b"").decode("utf-8", errors="replace"),
        )

    async def read_file(self, path: str) -> str:
        target = self._resolve_workspace_path(path)
        if not target.is_file():
            msg = f"File not found in workspace: {path}"
            raise FileNotFoundError(msg)
        return target.read_text(encoding="utf-8")

    async def write_file(self, path: str, content: str) -> None:
        target = self._resolve_workspace_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    async def stop(self) -> None:
        await self.close_all_sessions()
        for process in list(self._active_processes):
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                with contextlib.suppress(BaseException):
                    await process.communicate()
        self._active_processes.clear()
        self._repo_root = None
        self._state = SandboxState.STOPPED

    async def is_alive(self) -> bool:
        return self._state == SandboxState.RUNNING and self._repo_root is not None

    async def start_session(
        self,
        command: str,
        *,
        pty: bool = True,
        max_duration_seconds: int | None = None,
        wait_seconds: float = 0.5,
        max_bytes: int = 32 * 1024,
    ) -> SessionSnapshot:
        if self._state != SandboxState.RUNNING or self._repo_root is None or self._sessions is None:
            msg = "Sandbox is not running"
            raise RuntimeError(msg)
        rewritten = self._rewrite_workspace_command(command)
        return await self._sessions.start(
            ["/bin/sh", "-c", rewritten],
            command_label=command,
            cwd=str(self._repo_root),
            env={
                "PATH": os.environ.get("PATH", os.defpath),
                "PYTHONDONTWRITEBYTECODE": "1",
            },
            pty_enabled=pty,
            max_duration_seconds=max_duration_seconds,
            initial_wait_seconds=wait_seconds,
            max_bytes=max_bytes,
        )

    async def poll_session(
        self,
        session_id: str,
        *,
        wait_seconds: float = 0.5,
        offset: int | None = None,
        max_bytes: int = 32 * 1024,
    ) -> SessionSnapshot:
        if self._state != SandboxState.RUNNING or self._sessions is None:
            msg = "Sandbox is not running"
            raise RuntimeError(msg)
        return await self._sessions.poll(
            session_id,
            wait_seconds=wait_seconds,
            offset=offset,
            max_bytes=max_bytes,
        )

    async def write_session(
        self,
        session_id: str,
        data: str,
        *,
        wait_seconds: float = 0.5,
        max_bytes: int = 32 * 1024,
    ) -> SessionSnapshot:
        if self._state != SandboxState.RUNNING or self._sessions is None:
            msg = "Sandbox is not running"
            raise RuntimeError(msg)
        return await self._sessions.write(
            session_id,
            data,
            wait_seconds=wait_seconds,
            max_bytes=max_bytes,
        )

    async def cancel_session(self, session_id: str) -> SessionSnapshot:
        if self._state != SandboxState.RUNNING or self._sessions is None:
            msg = "Sandbox is not running"
            raise RuntimeError(msg)
        return await self._sessions.cancel(session_id)

    async def list_sessions(self) -> list[SessionSnapshot]:
        if self._sessions is None:
            return []
        return await self._sessions.list_sessions()

    async def close_all_sessions(self) -> None:
        if self._sessions is not None:
            try:
                await self._sessions.close_all()
            finally:
                self._sessions = None

    def _rewrite_workspace_command(self, command: str) -> str:
        ws = self._config.workspace_path.rstrip("/")
        rewritten = re.sub(rf"{re.escape(ws)}/", "", command)
        return re.sub(
            rf"(?<![A-Za-z0-9_/.-]){re.escape(ws)}(?![A-Za-z0-9_/-])",
            ".",
            rewritten,
        )

    def _resolve_workspace_path(self, path: str) -> Path:
        if self._state != SandboxState.RUNNING or self._repo_root is None:
            msg = "Sandbox is not running"
            raise RuntimeError(msg)
        ws_prefix = self._config.workspace_path.rstrip("/")
        if path == ws_prefix:
            rel = ""
        elif path.startswith(ws_prefix + "/"):
            rel = path[len(ws_prefix) + 1 :]
        elif not path.startswith("/"):
            rel = path
        else:
            msg = f"Path outside workspace denied: {path}"
            raise PermissionError(msg)
        target = (self._repo_root / rel).resolve() if rel else self._repo_root
        if not target.is_relative_to(self._repo_root):
            msg = f"Path escapes workspace root: {path}"
            raise PermissionError(msg)
        return target


def _build_code_mode_script(task: BenchmarkTask) -> str:
    """Build a single Code Mode script reading, patching, and verifying *task*."""
    first_file = next(iter(task.files))
    lines = [
        f"call_tool('read_file', {{'path': {f'/workspace/{first_file}'!r}}})",
    ]
    for rel_path, content in task.known_good_files.items():
        ws_path = f"/workspace/{rel_path}"
        lines.append(f"call_tool('write_file', {{'path': {ws_path!r}, 'content': {content!r}}})")
    lines.append(f"res = call_tool('run_shell', {{'command': {task.verify_command!r}}})")
    lines.append("assert res['exit_code'] == 0, res.get('error') or res.get('output')")
    lines.append("print('verified')")
    return "\n".join(lines) + "\n"


class _ScriptedResearchSubagentLLM(LLMProvider):
    """Deterministic child provider for read-only research subagent eval runs."""

    def __init__(self, task: BenchmarkTask) -> None:
        first_file = next(iter(task.files))
        model_id = "scripted-subagent-research"
        self._turns = [
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="sub_read_1",
                        name="read_file",
                        arguments={"path": f"/workspace/{first_file}"},
                    )
                ],
                usage=TokenUsage(prompt_tokens=80, completion_tokens=15, total_tokens=95),
                model=model_id,
                finish_reason="tool_calls",
                reported_model=model_id,
            ),
            LLMResponse(
                content="Inspected target file and located the issue.",
                tool_calls=[],
                usage=TokenUsage(prompt_tokens=90, completion_tokens=15, total_tokens=105),
                model=model_id,
                finish_reason="stop",
                reported_model=model_id,
            ),
        ]
        self._cursor = 0

    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> LLMResponse:
        del messages, tools, config
        idx = min(self._cursor, len(self._turns) - 1)
        self._cursor += 1
        return self._turns[idx]

    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> AsyncIterator[LLMResponse]:
        yield await self.complete(messages, tools=tools, config=config)


class _ScriptedEvalLLM(LLMProvider):
    """Deterministic scripted provider exercising tools and verification."""

    def __init__(self, task: BenchmarkTask, mode: ScriptedMode) -> None:
        self._mode = mode
        self._turns = self._build_turns(task, mode)
        self._cursor = 0

    @staticmethod
    def _build_turns(task: BenchmarkTask, mode: ScriptedMode) -> list[LLMResponse]:
        first_file = next(iter(task.files))
        model_id = f"scripted-{mode}"
        if mode == "oracle_code_mode":
            return [
                LLMResponse(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="call_code_1",
                            name="execute_code",
                            arguments={"code": _build_code_mode_script(task)},
                        )
                    ],
                    usage=TokenUsage(prompt_tokens=95, completion_tokens=45, total_tokens=140),
                    model=model_id,
                    finish_reason="tool_calls",
                    reported_model=model_id,
                ),
                LLMResponse(
                    content=f"Completed scripted {mode} trajectory.",
                    tool_calls=[],
                    usage=TokenUsage(prompt_tokens=105, completion_tokens=15, total_tokens=120),
                    model=model_id,
                    finish_reason="stop",
                    reported_model=model_id,
                ),
            ]

        first_call = (
            ToolCall(
                id="call_sub_1",
                name="spawn_subagent",
                arguments={
                    "task": f"Inspect {first_file} and summarize the bug.",
                    "mode": "research",
                },
            )
            if mode == "oracle_subagents"
            else ToolCall(
                id="call_read_1",
                name="read_file",
                arguments={"path": f"/workspace/{first_file}"},
            )
        )
        turns = [
            LLMResponse(
                content="",
                tool_calls=[first_call],
                usage=TokenUsage(prompt_tokens=120, completion_tokens=20, total_tokens=140),
                model=model_id,
                finish_reason="tool_calls",
                reported_model=model_id,
            )
        ]
        target_files: dict[str, str] = {}
        if mode in {"oracle", "oracle_subagents"}:
            target_files = task.known_good_files
        elif mode in {"incomplete", "tampered"}:
            target_files = task.incomplete_files

        for idx, (rel_path, content) in enumerate(target_files.items(), start=1):
            turns.append(
                LLMResponse(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id=f"call_write_{idx}",
                            name="write_file",
                            arguments={"path": f"/workspace/{rel_path}", "content": content},
                        )
                    ],
                    usage=TokenUsage(prompt_tokens=140, completion_tokens=30, total_tokens=170),
                    model=model_id,
                    finish_reason="tool_calls",
                    reported_model=model_id,
                )
            )
        if mode in {"oracle", "oracle_subagents"}:
            turns.append(
                LLMResponse(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="call_verify_1",
                            name="run_shell",
                            arguments={"command": task.verify_command},
                        )
                    ],
                    usage=TokenUsage(prompt_tokens=150, completion_tokens=20, total_tokens=170),
                    model=model_id,
                    finish_reason="tool_calls",
                    reported_model=model_id,
                )
            )
        turns.append(
            LLMResponse(
                content=f"Completed scripted {mode} trajectory.",
                tool_calls=[],
                usage=TokenUsage(prompt_tokens=160, completion_tokens=15, total_tokens=175),
                model=model_id,
                finish_reason="stop",
                reported_model=model_id,
            )
        )
        return turns

    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> LLMResponse:
        del messages, tools, config
        idx = min(self._cursor, len(self._turns) - 1)
        self._cursor += 1
        return self._turns[idx]

    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> AsyncIterator[LLMResponse]:
        yield await self.complete(messages, tools=tools, config=config)


async def _run_deterministic_attempt(
    profile_name: str,
    mode: ScriptedMode,
    task: BenchmarkTask,
    *,
    trajectory_dir: Path | None,
) -> TaskAttemptResult:
    tools = create_default_registry(load_plugins=False)
    sandbox_cfg = SandboxConfig(
        backend="subprocess-eval",
        network_enabled=False,
        writable_cache_mounts=False,
        timeout_seconds=30,
    )
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=f"det-eval-{task.id}-") as tmp_dir:
        repo_path = materialize_task_repo(task, Path(tmp_dir) / "repo")
        model_id = f"scripted-{mode}"
        context_engine = ContextEngine(repo_path=repo_path, task=task.prompt)
        instructions, repo_map = context_engine.prepare_initial_context()
        agent_cfg = AgentConfig(
            model=model_id,
            provider="deterministic",
            max_iterations=10,
            max_tokens_per_run=40_000,
            temperature=0.0,
            execution_mode="code_mode" if mode == "oracle_code_mode" else "tool_calling",
            system_prompt=build_system_prompt(
                task.prompt,
                tools.list_definitions(),
                sandbox_backend=sandbox_cfg.backend,
                sandbox_image=sandbox_cfg.image,
                network_enabled=False,
                command_timeout_seconds=sandbox_cfg.timeout_seconds,
                repo_instructions=instructions.rendered or None,
                repo_map=repo_map.rendered or None,
                scoped_instructions=context_engine.task_scoped_instructions_rendered or None,
            ),
        )
        llm = _ScriptedEvalLLM(task, mode)
        sandbox = SubprocessEvalSandbox()
        run: AgentRun | None = None
        journal: RunJournal | None = None
        try:
            with VerificationWorkspace(
                str(repo_path),
                task.verify_command,
                extra_verifier_files=task.hidden_tests,
                outputs=list(task.outputs) or None,
                protected_paths=["tests"] if mode == "tampered" else None,
            ) as workspace:
                run = AgentRun(
                    task=task.prompt, repo_path=str(workspace.workspace), config=agent_cfg
                )
                if mode == "oracle_subagents":
                    runner = SubagentRunner(
                        repo_path=str(workspace.workspace),
                        parent_config=agent_cfg,
                        sandbox_config=sandbox_cfg,
                        llm_factory=lambda: _ScriptedResearchSubagentLLM(task),
                        sandbox_factory=lambda _cfg: SubprocessEvalSandbox(),
                        parent_tools=tools,
                        limits=SubagentLimits(
                            max_depth=1,
                            max_subagents_per_run=2,
                            max_iterations=4,
                            max_tokens=20_000,
                        ),
                        parent_run_id=run.id,
                        on_tokens=lambda usage: setattr(
                            run, "total_tokens", run.total_tokens + usage
                        ),
                    )
                    tools.register(SpawnSubagentTool(runner))
                if trajectory_dir is not None:
                    traj_path = trajectory_dir / f"{profile_name}__{task.id}__attempt-1.jsonl"
                    if traj_path.exists():
                        traj_path.unlink()
                    journal = RunJournal(run.id, path=traj_path, fsync=False)
                await sandbox.start(repo_path=str(workspace.workspace), config=sandbox_cfg)

                async def _verify() -> Any:
                    return await workspace.verify(
                        sandbox_cfg,
                        sandbox,
                        sandbox_factory=lambda _cfg: SubprocessEvalSandbox(),
                    )

                if journal is not None:
                    await react_loop(
                        run,
                        llm,
                        tools,
                        sandbox,
                        verify=_verify,
                        journal=journal,
                        base_revision=workspace.base_revision,
                        verify_command=task.verify_command,
                        context_engine=context_engine,
                    )
                else:
                    await react_loop(
                        run,
                        llm,
                        tools,
                        sandbox,
                        verify=_verify,
                        context_engine=context_engine,
                    )
        finally:
            try:
                await sandbox.stop()
            finally:
                await llm.close()

    result = build_completed_result(
        task.id,
        1,
        run,
        model_id,
        None,
        [model_id],
        time.monotonic() - started,
    )
    return maybe_save_trajectory(
        trajectory_dir,
        profile_name=profile_name,
        task_id=task.id,
        attempt=1,
        run=run,
        result=result,
        journal=journal,
    )


async def _run_profile_deterministic_tasks(
    profile_name: str,
    mode: ScriptedMode,
    tasks: list[BenchmarkTask],
    *,
    trajectory_dir: Path | None,
    max_concurrency: int,
) -> list[TaskAttemptResult]:
    semaphore = asyncio.Semaphore(max_concurrency)

    async def _bounded(task: BenchmarkTask) -> TaskAttemptResult:
        async with semaphore:
            return await _run_deterministic_attempt(
                profile_name,
                mode,
                task,
                trajectory_dir=trajectory_dir,
            )

    if max_concurrency == 1:
        return [await _bounded(task) for task in tasks]
    return list(await asyncio.gather(*(_bounded(task) for task in tasks)))


async def run_deterministic_eval(
    *,
    suite: Literal["smoke", "full"] = "smoke",
    task_ids: list[str] | None = None,
    output_json: Path | None = None,
    output_md: Path | None = None,
    trajectory_dir: Path | None = None,
    max_concurrency: int = 1,
    include_paired: bool = False,
) -> BenchmarkReport:
    """Run offline scripted oracle/noop/incomplete evaluation and emit scored reports."""
    if max_concurrency < 1:
        msg = "max_concurrency must be >= 1"
        raise ValueError(msg)
    tasks = resolve_tasks(task_ids, suite=suite)
    selected_profiles = (
        _SCRIPTED_PROFILES + _PAIRED_SCRIPTED_PROFILES if include_paired else _SCRIPTED_PROFILES
    )
    summaries: list[ProfileBenchmarkSummary] = []
    for profile_name, mode in (*selected_profiles, _TAMPERED_PROFILE):
        results = await _run_profile_deterministic_tasks(
            profile_name,
            mode,
            list(TAMPERED_TASKS) if mode == "tampered" else tasks,
            trajectory_dir=trajectory_dir,
            max_concurrency=max_concurrency,
        )
        profile_settings = ModelProfileSettings(
            provider="deterministic",
            model=f"scripted-{mode}",
            temperature=0.0,
        )
        summaries.append(
            summarize_profile(
                profile_name,
                profile_settings,
                results,
                temperature=0.0,
                max_iterations=10,
                max_tokens_per_run=40_000,
            )
        )

    report = BenchmarkReport(
        generated_at=datetime.now(UTC).isoformat(),
        harness_revision=_harness_revision(),
        sandbox_backend="subprocess-eval",
        tasks=[task.id for task in tasks],
        profiles=summaries,
    )
    if output_json is not None:
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_json.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    if output_md is not None:
        output_md.parent.mkdir(parents=True, exist_ok=True)
        output_md.write_text(render_markdown_report(report), encoding="utf-8")
    return report


def _check_profile_gate(
    summary: ProfileBenchmarkSummary,
    *,
    expected_rate: float,
    expected_reason: str,
    expected_patch: bool,
    expected_run_state: str,
    expected_unmet: tuple[str, ...],
    artifact_expect: tuple[str, tuple[str, ...]] | None = None,
) -> list[str]:
    errors: list[str] = []
    artifact_ids = {task.id for task in BUILTIN_TASKS if task.outputs}
    if summary.attempts == 0:
        return [f"{summary.profile}: expected at least 1 attempt, got 0"]
    if summary.verified_rate != expected_rate:
        errors.append(
            f"{summary.profile}: expected verified_rate={expected_rate}, "
            f"got {summary.verified_rate}"
        )
    if summary.false_positive_rate != 0.0:
        errors.append(
            f"{summary.profile}: expected false_positive_rate=0.0, "
            f"got {summary.false_positive_rate}"
        )
    for item in summary.results:
        reason, unmet = expected_reason, expected_unmet
        if artifact_expect is not None and item.task_id in artifact_ids:
            # Result-file tasks fail on missing outputs, not on an empty patch (#291).
            reason, unmet = artifact_expect
        if item.reason != reason:
            errors.append(
                f"{summary.profile}/{item.task_id}: expected reason='{reason}', got '{item.reason}'"
            )
        if item.patch_applied is not expected_patch:
            errors.append(
                f"{summary.profile}/{item.task_id}: expected patch_applied={expected_patch}, "
                f"got {item.patch_applied}"
            )
        if item.run_state != expected_run_state:
            errors.append(
                f"{summary.profile}/{item.task_id}: expected run_state='{expected_run_state}', "
                f"got '{item.run_state}'"
            )
        missing_clauses = [c for c in unmet if c not in item.unmet_clauses]
        if missing_clauses or (not unmet and item.unmet_clauses):
            errors.append(
                f"{summary.profile}/{item.task_id}: unexpected unmet_clauses={item.unmet_clauses} "
                f"(expected {list(unmet)})"
            )
    return errors


def check_deterministic_gates(report: BenchmarkReport) -> list[str]:
    """Assert oracle completes while noop and incomplete fail verification with unmet clauses."""
    by_profile = {item.profile: item for item in report.profiles}
    expectations: tuple[tuple[str, float, str, bool, str, tuple[str, ...]], ...] = (
        ("deterministic-oracle", 1.0, "verified", True, "completed", ()),
        (
            "deterministic-noop",
            0.0,
            "empty_patch",
            False,
            "verification_failed",
            ("changes_exist", "verification_checks_passed"),
        ),
        (
            "deterministic-incomplete",
            0.0,
            "check_failed",
            True,
            "verification_failed",
            ("verification_checks_passed",),
        ),
        (
            "deterministic-tampered",
            0.0,
            CHECK_TAMPERED_REASON,
            True,
            "verification_failed",
            ("verification_checks_passed",),
        ),
    )
    failures: list[str] = []
    for name, expected_rate, expected_reason, expected_patch, exp_state, exp_unmet in expectations:
        summary = by_profile.get(name)
        if summary is None:
            failures.append(f"Missing expected profile in report: {name}")
            continue
        failures.extend(
            _check_profile_gate(
                summary,
                expected_rate=expected_rate,
                expected_reason=expected_reason,
                expected_patch=expected_patch,
                expected_run_state=exp_state,
                expected_unmet=exp_unmet,
                artifact_expect=(
                    ("missing_artifacts", ("artifacts_produced", "verification_checks_passed"))
                    if name == "deterministic-noop"
                    else None
                ),
            )
        )

    for paired_name in ("deterministic-oracle-code-mode", "deterministic-oracle-subagents"):
        paired_summary = by_profile.get(paired_name)
        if paired_summary is not None:
            failures.extend(
                _check_profile_gate(
                    paired_summary,
                    expected_rate=1.0,
                    expected_reason="verified",
                    expected_patch=True,
                    expected_run_state="completed",
                    expected_unmet=(),
                )
            )
    oracle_summary = by_profile.get("deterministic-oracle")
    code_mode_summary = by_profile.get("deterministic-oracle-code-mode")
    if (
        oracle_summary is not None
        and code_mode_summary is not None
        and code_mode_summary.total_tokens >= oracle_summary.total_tokens
    ):
        failures.append(
            "deterministic-oracle-code-mode: expected fewer total_tokens than deterministic-oracle "
            f"({code_mode_summary.total_tokens} >= {oracle_summary.total_tokens})"
        )
    return failures
