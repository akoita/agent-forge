"""Leased task execution for hosted runs: prompt, agent run, verification and completion."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from agent_forge.agent.budget import CancellationToken
from agent_forge.agent.contracts import (
    CompletionContract,
    ContractEvaluation,
    JsonArtifactClause,
    artifact_report_contract,
    coding_fix_contract,
    evaluate_json_artifact_raw,
    resolve_completion_contract,
)
from agent_forge.agent.core import react_loop
from agent_forge.agent.journal import RunJournal
from agent_forge.agent.models import AgentConfig, AgentRun
from agent_forge.agent.refusals import refusal_stop
from agent_forge.agent.runner import run_agent_task
from agent_forge.agent.verification import VerificationWorkspace
from agent_forge.llm.factory import create_provider, provider_names
from agent_forge.observability.cost import build_pricing_overrides
from agent_forge.sandbox.factory import create_sandbox
from agent_forge.tools import create_default_registry
from agent_forge_cloud.service.models import (
    TASK_RESULT_SCHEMA,
    ErrorCode,
    RunError,
    RunRequest,
)

if TYPE_CHECKING:
    from agent_forge.orchestration.queue import Task
    from agent_forge.profiles import AgentProfile
    from agent_forge.sandbox.base import Sandbox

from agent_forge_cloud.service.run_record import (
    _REPORT_RELATIVE_PATH,
    _REPORT_REQUIRED_FIELDS,
    HostedRunRecord,
    _HostedRunState,
)

_logger = logging.getLogger("agent_forge_cloud.service.app")


class RunExecutionMixin(_HostedRunState):
    """Methods of :class:`HostedRunService`; see that class for state."""

    def _build_task_prompt(self, request: RunRequest) -> str:
        if request.task is not None:
            return (
                f"{request.task.instruction.strip()}\n\n"
                "Your patch is checked on a clean checkout with: "
                f"`{request.task.verify_command}`. Make that command pass."
            )
        focus_parts: list[str] = []
        if request.source.entry:
            focus_parts.append(f" Focus on {request.source.entry}.")
        target = request.target
        if target is not None and (target.kind or target.attributes):
            details = ", ".join(f"{key}={value}" for key, value in target.attributes.items())
            label = target.kind or "target"
            summary = f" Target ({label}): {details}." if details else f" Target: {label}."
            focus_parts.append(summary)
        focus_clause = "".join(focus_parts)
        return (
            f"Analyze the workspace repository using profile {request.profile.id}."
            f"{focus_clause} "
            "Follow the active profile scope and extension instructions. "
            "Write the required valid JSON report to .agent-forge/report.json with "
            f'schema_version "{request.profile.report_schema}" and include run_id '
            "and summary along with any schema-required fields."
        )

    def _build_run_completion_contract(
        self,
        record: HostedRunRecord,
        resolved_profile: AgentProfile | None,
    ) -> CompletionContract:
        if record.request.task is not None:
            return coding_fix_contract(has_verifier=True)
        contract = resolve_completion_contract(
            profile=resolved_profile,
            report_schema=record.request.profile.report_schema,
        )
        if contract is not None:
            return contract
        return artifact_report_contract(
            relative_path=str(_REPORT_RELATIVE_PATH),
            required_fields=sorted(_REPORT_REQUIRED_FIELDS),
            expected_schema_version=record.request.profile.report_schema,
            max_remediation_attempts=1,
        )

    def _validate_report_artifact(
        self,
        record: HostedRunRecord,
        *,
        contract: CompletionContract | None = None,
    ) -> None:
        """Validate the report file via the active JSON artifact contract clause."""
        clause: JsonArtifactClause | None = None
        if contract is not None:
            clause = next(
                (item for item in contract.clauses if isinstance(item, JsonArtifactClause)),
                None,
            )

        raw = (
            record.report_path.read_text(encoding="utf-8") if record.report_path.exists() else None
        )
        result = evaluate_json_artifact_raw(
            raw,
            relative_path=clause.relative_path
            if clause is not None
            else str(_REPORT_RELATIVE_PATH),
            required_fields=(
                clause.required_fields if clause is not None else tuple(_REPORT_REQUIRED_FIELDS)
            ),
            expected_schema_version=clause.expected_schema_version if clause is not None else None,
            validator=clause.validator if clause is not None else None,
            missing_error_code=(
                clause.missing_error_code if clause is not None else "report_generation_failed"
            ),
            invalid_json_error_code=(
                clause.invalid_json_error_code if clause is not None else "report_invalid_json"
            ),
            schema_error_code=(
                clause.schema_error_code if clause is not None else "report_schema_invalid"
            ),
        )
        if not result.passed:
            record.error = RunError(
                code=cast("ErrorCode", result.error_code or "report_generation_failed"),
                message=result.detail,
                retryable=False,
            )
            raise RuntimeError(record.error.message)

    def _make_task_runner(self) -> Any:
        return self._execute_leased_task

    async def _execute_leased_task(self, task: Task) -> None:
        self._ensure_store_initialized()
        record = self._require_record(task.id)
        self._ensure_record_persisted(record, task)
        lease = self._store.try_claim_lease(
            task.id,
            worker_id=self._worker_id,
            lease_ttl_seconds=self._config.service.lease_ttl_seconds,
        )
        if lease is None:
            self._append_access_event(
                event="run.duplicate_delivery_ignored",
                client_service_id=record.owner_service_id or record.request.client.service_id,
                run_id=record.run_id,
                request_id=record.request.client.request_id,
                profile_id=record.request.profile.id,
                submitted_at=record.created_at,
                final_status=record.status,
                reason="active lease held or run already finalized",
                request_origin=record.request_origin,
                user_agent=record.user_agent,
            )
            return

        record.status = "running"
        if record.started_at is None:
            record.started_at = datetime.now(UTC)

        cancel_token = CancellationToken()
        self._cancel_tokens[task.id] = cancel_token
        heartbeat_task = asyncio.create_task(self._lease_heartbeat(task.id, lease.lease_token))
        try:
            await self._run_leased_task_agent(record, task, cancel_token)
            if cancel_token.is_cancelled or self._is_run_cancelled(task.id):
                self._sync_record_from_store(task.id)
                return
            self._complete_leased_run(record, task, lease.lease_token)
        except BaseException as exc:
            if cancel_token.is_cancelled or self._is_run_cancelled(task.id):
                self._sync_record_from_store(task.id)
                return
            if not isinstance(exc, Exception):
                raise
            self._fail_leased_run(record, task, lease.lease_token, exc)
            raise
        finally:
            self._cancel_tokens.pop(task.id, None)
            self._active_sandboxes.pop(task.id, None)
            heartbeat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat_task

    def _run_agent_config(
        self, task: Task, profile: AgentProfile | None, provider_name: str
    ) -> AgentConfig:
        """Settings of one client run, inside the operator's cost and time limits.

        Set field by field, so a setting meant for the operator's own runs, such
        as a hook, never applies to a client's run by accident (ADR-063).
        """
        agent = self._config.agent
        return AgentConfig(
            model=(profile.llm_model if profile else None) or task.config.model,
            provider=provider_name,
            max_iterations=task.config.max_iterations,
            max_tokens_per_run=task.config.max_tokens_per_run,
            max_cost_usd=agent.max_cost_usd,
            max_duration_seconds=agent.max_duration_seconds,
            pricing_overrides=build_pricing_overrides(self._config),
            temperature=task.config.temperature,
            profile_id=profile.id if profile else None,
            reasoning_effort=(profile.reasoning_effort if profile else None)
            or agent.reasoning_effort,
            protected_paths=list(self._config.verify.protected_paths),
            allow_check_changes=self._config.verify.allow_check_changes,
            compare_original_tests=self._config.verify.compare_original_tests,
            test_paths=list(self._config.verify.test_paths),
        )

    async def _run_leased_task_agent(
        self,
        record: HostedRunRecord,
        task: Task,
        cancel_token: CancellationToken,
    ) -> None:
        resolved_profile = self._profile_registry.get(record.request.profile.id)
        prompt_scope = resolved_profile.prompt_scope if resolved_profile else None
        provider_name, api_key = self._resolve_provider_credentials(record, resolved_profile)
        agent_config = self._run_agent_config(task, resolved_profile, provider_name)

        completion_contract = self._build_run_completion_contract(record, resolved_profile)

        async def _post_run_hook(
            agent_run: AgentRun,
            llm: Any,
            tools: Any,
            sandbox: Any,
        ) -> None:
            del llm, tools, sandbox
            if cancel_token.is_cancelled or self._is_run_cancelled(task.id):
                return
            self._raise_if_agent_failed(record, agent_run)
            if record.request.task is not None:
                self._finalize_task_result(record, agent_run)
                return
            self._verify_run_contract(record, agent_run, completion_contract)

        def _on_sandbox_started(sandbox: Sandbox) -> None:
            self._active_sandboxes[task.id] = sandbox
            if cancel_token.is_cancelled or self._is_run_cancelled(task.id):
                raise asyncio.CancelledError

        task_ref = record.request.task
        workspace_cm: Any = (
            VerificationWorkspace(
                task.repo_path,
                task_ref.verify_command,
                protected_paths=agent_config.protected_paths,
                allow_check_changes=agent_config.allow_check_changes,
                compare_original_tests=agent_config.compare_original_tests,
                test_paths=agent_config.test_paths,
            )
            if task_ref is not None
            else contextlib.nullcontext()
        )
        with workspace_cm as verification:
            repo_path = str(verification.workspace) if verification is not None else task.repo_path
            await run_agent_task(
                task.task_description,
                repo_path,
                self._config,
                agent_config,
                provider_name,
                api_key,
                run_id=task.id,
                prompt_scope=prompt_scope,
                report_schema=None
                if verification is not None
                else record.request.profile.report_schema,
                discover_extensions=True,
                event_bus=self._event_bus,
                cancellation_token=cancel_token,
                completion_contract=completion_contract,
                on_sandbox_started=_on_sandbox_started,
                post_run_hook=_post_run_hook,
                tools_factory=create_default_registry,
                sandbox_factory=create_sandbox,
                provider_factory=create_provider,
                react_loop_fn=react_loop,
                verification=verification,
                journal_factory=lambda run_id: RunJournal(run_id, base_dir=self._runs_dir),
            )

    def _complete_leased_run(
        self,
        record: HostedRunRecord,
        task: Task,
        lease_token: str,
    ) -> None:
        completed_at = datetime.now(UTC)
        report_json = record.report_path.read_text(encoding="utf-8")
        finalized = self._store.finalize_run(
            task.id,
            lease_token=lease_token,
            status="completed",
            completed_at=completed_at,
            report_json=report_json,
        )
        if not finalized:
            self._handle_stale_lease(record)
            return
        record.status = "completed"
        record.completed_at = completed_at
        record.report_json = report_json
        self._append_access_event(
            event="run.completed",
            client_service_id=record.owner_service_id or record.request.client.service_id,
            run_id=record.run_id,
            request_id=record.request.client.request_id,
            profile_id=record.request.profile.id,
            submitted_at=record.created_at,
            final_status="completed",
            request_origin=record.request_origin,
            user_agent=record.user_agent,
        )

    def _fail_leased_run(
        self,
        record: HostedRunRecord,
        task: Task,
        lease_token: str,
        exc: Exception,
    ) -> None:
        run_error = record.error or RunError(
            code="sandbox_execution_failed",
            message=str(exc),
            retryable=False,
        )
        completed_at = datetime.now(UTC)
        finalized = self._store.finalize_run(
            task.id,
            lease_token=lease_token,
            status="failed",
            completed_at=completed_at,
            error_json=run_error.model_dump_json(),
        )
        if not finalized:
            self._handle_stale_lease(record)
            return
        record.error = run_error
        record.status = "failed"
        record.completed_at = completed_at
        self._append_access_event(
            event="run.failed",
            client_service_id=record.owner_service_id or record.request.client.service_id,
            run_id=record.run_id,
            request_id=record.request.client.request_id,
            profile_id=record.request.profile.id,
            submitted_at=record.created_at,
            final_status="failed",
            reason=run_error.message,
            request_origin=record.request_origin,
            user_agent=record.user_agent,
        )

    def _resolve_provider_credentials(
        self,
        record: HostedRunRecord,
        resolved_profile: AgentProfile | None,
    ) -> tuple[str, str]:
        provider_name = (
            resolved_profile.llm_provider
            if resolved_profile and resolved_profile.llm_provider
            else self._config.agent.default_provider
        )
        provider_cfg = self._config.providers.get(provider_name)
        if provider_cfg is None or provider_name not in provider_names():
            record.error = RunError(
                code="invalid_request",
                message=f"unknown provider: {provider_name}",
                retryable=False,
            )
            raise RuntimeError(record.error.message)
        api_key = os.environ.get(provider_cfg.api_key_env, "") if provider_cfg.api_key_env else ""
        from agent_forge.llm.qualification import is_api_key_required

        if (
            is_api_key_required(
                self._config,
                provider_name,
                base_url=provider_cfg.base_url,
            )
            and not api_key
        ):
            record.error = RunError(
                code="unauthorized",
                message=f"missing provider API key env: {provider_cfg.api_key_env}",
                retryable=False,
            )
            raise RuntimeError(record.error.message)
        return provider_name, api_key

    def _finalize_task_result(self, record: HostedRunRecord, agent_run: AgentRun) -> None:
        """Write the coding-task result document, or fail the run if it is unverified."""
        verification = getattr(agent_run, "verification", None)
        reason = str(getattr(verification, "reason", "") or "not_verified")
        evaluation = getattr(agent_run, "contract_evaluation", None)
        if reason != "verified" or (
            isinstance(evaluation, ContractEvaluation) and not evaluation.passed
        ):
            unmet = (
                evaluation.unmet_clauses[0]
                if isinstance(evaluation, ContractEvaluation) and evaluation.unmet_clauses
                else None
            )
            detail = (unmet.detail if unmet is not None else "") or f"verification {reason}"
            record.error = RunError(
                code="sandbox_execution_failed",
                message=f"Coding task not verified ({reason}): {detail}",
                retryable=False,
            )
            raise RuntimeError(record.error.message)
        task_ref = record.request.task
        result = {
            "schema_version": TASK_RESULT_SCHEMA,
            "run_id": record.run_id,
            "summary": f"Verified: `{task_ref.verify_command if task_ref else ''}` passed "
            "on a clean checkout with the patch applied.",
            "verification": {
                "reason": reason,
                "command": task_ref.verify_command if task_ref else "",
                "base_revision": str(getattr(verification, "base_revision", "") or ""),
            },
            "patch": str(getattr(verification, "patch", "") or ""),
            "iterations": agent_run.iterations,
            "total_tokens": agent_run.total_tokens.total_tokens,
        }
        record.report_path.parent.mkdir(parents=True, exist_ok=True)
        record.report_path.write_text(json.dumps(result, indent=2), encoding="utf-8")

    def _raise_if_agent_failed(self, record: HostedRunRecord, agent_run: AgentRun) -> None:
        """Report the agent's own failure (for example a model error) as the run error.

        Without this, a run whose model call failed surfaced only as a missing
        report, which hid the real cause from the caller.
        """
        state = getattr(getattr(agent_run, "state", None), "value", None)
        if state not in {"failed", "timeout"}:
            return
        detail = str(getattr(agent_run, "error", "") or "").strip() or f"agent run {state}"
        record.error = RunError(
            code="sandbox_execution_failed",
            message=f"Agent run {state}: {detail}",
            # A run over the cost limit would spend the same money again, and one
            # stopped for refused actions would ask for them again.
            retryable=state == "timeout"
            and not detail.startswith("Cost budget")
            and not refusal_stop(agent_run),
        )
        raise RuntimeError(record.error.message)

    def _verify_run_contract(
        self,
        record: HostedRunRecord,
        agent_run: AgentRun,
        completion_contract: CompletionContract,
    ) -> None:
        """Enforce the run's evaluated completion contract and report artifact rules."""
        evaluation = getattr(agent_run, "contract_evaluation", None)
        if isinstance(evaluation, ContractEvaluation) and not evaluation.passed:
            unmet = evaluation.unmet_clauses[0]
            record.error = RunError(
                code=cast("ErrorCode", unmet.error_code or "report_generation_failed"),
                message=unmet.detail or evaluation.summary_reason,
                retryable=False,
            )
            raise RuntimeError(record.error.message)
        self._validate_report_artifact(record, contract=completion_contract)

    def _handle_stale_lease(self, record: HostedRunRecord) -> None:
        self._sync_record_from_store(record.run_id)
        self._append_access_event(
            event="run.stale_lease_ignored",
            client_service_id=record.owner_service_id or record.request.client.service_id,
            run_id=record.run_id,
            request_id=record.request.client.request_id,
            profile_id=record.request.profile.id,
            submitted_at=record.created_at,
            final_status=record.status,
            reason="fencing token rejected after lease expiry or takeover",
            request_origin=record.request_origin,
            user_agent=record.user_agent,
        )

    async def _lease_heartbeat(self, run_id: str, lease_token: str) -> None:
        ttl = self._config.service.lease_ttl_seconds
        interval = max(0.05, min(ttl / 2.0, 30.0))
        while True:
            await asyncio.sleep(interval)
            if not self._store.renew_lease(
                run_id,
                lease_token=lease_token,
                lease_ttl_seconds=ttl,
            ):
                return
