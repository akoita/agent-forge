"""Client helpers for externally consuming the hosted agent-forge service."""

from __future__ import annotations

import asyncio
from typing import Any, Generic, NoReturn, TypeVar

import httpx
from pydantic import BaseModel

from agent_forge_cloud.service.control_plane_models import (
    ControlPlaneEventsResponse,
    SystemDeploymentResponse,
    SystemDeployRequest,
    SystemDispatchRequest,
    SystemExecutionResponse,
    SystemListResponse,
    SystemPromoteRequest,
    SystemRevisionSummary,
    SystemRollbackRequest,
    TenantQuotaUsageResponse,
)
from agent_forge_cloud.service.conversation_models import (
    ApprovalAnswer,
    Conversation,
    ConversationDiff,
    ConversationRequest,
    ConversationTurn,
    PendingApproval,
    TurnRequest,
)
from agent_forge_cloud.service.models import (
    ErrorResponse,
    RunReceipt,
    RunReport,
    RunRequest,
    RunStatus,
    UploadedSource,
)

ModelT = TypeVar("ModelT", bound=BaseModel)
ReportT = TypeVar("ReportT", bound=BaseModel)


class HostedServiceClientError(RuntimeError):
    """Raised when the hosted service rejects or fails a client request."""

    def __init__(
        self,
        *,
        status_code: int,
        message: str,
        code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class BaseHostedServiceClient(Generic[ReportT]):
    """Shared async client logic for consuming the hosted agent-forge service."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_key = api_key
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(base_url=base_url)

    async def aclose(self) -> None:
        """Close the underlying HTTP client if owned by this instance."""
        if self._owns_client:
            await self._client.aclose()

    async def upload_source(self, archive: bytes) -> UploadedSource:
        """Upload a ``tar.gz`` of source files for a later run."""
        response = await self._client.post(
            "/v1/sources",
            content=archive,
            headers={**self._headers(), "Content-Type": "application/gzip"},
        )
        return self._parse_response(response, UploadedSource)

    async def submit_run(
        self,
        request: RunRequest,
        *,
        idempotency_key: str | None = None,
    ) -> RunStatus:
        """Submit a hosted run request."""
        headers = self._headers()
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        response = await self._client.post(
            "/v1/runs",
            json=request.model_dump(mode="json"),
            headers=headers,
        )
        return self._parse_response(response, RunStatus)

    async def get_status(self, run_id: str) -> RunStatus:
        """Fetch the current lifecycle state for a hosted run."""
        response = await self._client.get(
            f"/v1/runs/{run_id}",
            headers=self._headers(),
        )
        return self._parse_response(response, RunStatus)

    async def cancel_run(self, run_id: str) -> RunStatus:
        """Cancel a queued or running hosted run."""
        response = await self._client.post(
            f"/v1/runs/{run_id}/cancel",
            headers=self._headers(),
        )
        return self._parse_response(response, RunStatus)

    async def get_report(self, run_id: str) -> ReportT:
        """Fetch the machine-readable report for a completed run."""
        response = await self._client.get(
            f"/v1/runs/{run_id}/report",
            headers=self._headers(),
        )
        if response.is_success:
            return self._validate_report(response.json())
        self._raise_service_error(response)
        raise AssertionError("unreachable")

    async def get_receipt(self, run_id: str) -> RunReceipt:
        """Fetch what a finished run changed, ran, verified and cost."""
        response = await self._client.get(f"/v1/runs/{run_id}/receipt", headers=self._headers())
        return self._parse_response(response, RunReceipt)

    async def create_conversation(self, request: ConversationRequest) -> Conversation:
        """Open a conversation about one source."""
        return await self._conversation("POST", "", Conversation, request)

    async def get_conversation(self, conversation_id: str) -> Conversation:
        """Fetch a conversation's turns, spend and pending approvals."""
        return await self._conversation("GET", f"/{conversation_id}", Conversation)

    async def send_message(self, conversation_id: str, message: str) -> ConversationTurn:
        """Start a turn; poll :meth:`get_conversation` for the reply."""
        return await self._conversation(
            "POST", f"/{conversation_id}/turns", ConversationTurn, TurnRequest(message=message)
        )

    async def cancel_turn(self, conversation_id: str, turn: int) -> ConversationTurn:
        """Stop a running turn."""
        return await self._conversation(
            "POST", f"/{conversation_id}/turns/{turn}/cancel", ConversationTurn
        )

    async def answer_approval(
        self, conversation_id: str, approval: PendingApproval, *, allow: bool
    ) -> PendingApproval:
        """Send a person's answer to *approval*, bound to the action they were shown."""
        answer = ApprovalAnswer(decision="allow" if allow else "deny", digest=approval.digest)
        return await self._conversation(
            "POST", f"/{conversation_id}/approvals/{approval.approval_id}", PendingApproval, answer
        )

    async def get_turn_receipt(self, conversation_id: str, turn: int) -> RunReceipt:
        """Fetch what a finished turn changed, ran and cost."""
        return await self._conversation(
            "GET", f"/{conversation_id}/turns/{turn}/receipt", RunReceipt
        )

    async def get_conversation_diff(self, conversation_id: str) -> ConversationDiff:
        """Fetch the folder's changes since the conversation started, as a patch."""
        return await self._conversation("GET", f"/{conversation_id}/diff", ConversationDiff)

    async def delete_conversation(self, conversation_id: str) -> None:
        """End a conversation and delete its folder and history."""
        response = await self._client.delete(
            f"/v1/conversations/{conversation_id}", headers=self._headers()
        )
        if not response.is_success:
            self._raise_service_error(response)

    async def _conversation(
        self, method: str, path: str, model: type[ModelT], body: BaseModel | None = None
    ) -> ModelT:
        response = await self._client.request(
            method,
            f"/v1/conversations{path}",
            json=body.model_dump(mode="json") if body is not None else None,
            headers=self._headers(),
        )
        return self._parse_response(response, model)

    async def wait_for_report(
        self,
        run_id: str,
        *,
        poll_interval_seconds: float = 0.05,
        max_polls: int = 100,
    ) -> ReportT:
        """Poll run status until a final report is available or the run fails."""
        for _ in range(max_polls):
            status = await self.get_status(run_id)
            if status.status == "completed":
                return await self.get_report(run_id)
            if status.status in {"failed", "cancelled"}:
                error = status.error
                raise HostedServiceClientError(
                    status_code=409,
                    code=error.code if error is not None else None,
                    message=(
                        error.message
                        if error is not None
                        else f"hosted service run {status.status} without an error payload"
                    ),
                )
            await asyncio.sleep(poll_interval_seconds)

        msg = f"timed out waiting for hosted run: {run_id}"
        raise TimeoutError(msg)

    def _validate_report(self, payload: dict[str, Any]) -> ReportT:
        raise NotImplementedError

    def _headers(self) -> dict[str, str]:
        return {"X-Agent-Forge-API-Key": self._api_key}

    def _parse_response(self, response: httpx.Response, model: type[ModelT]) -> ModelT:
        if response.is_success:
            return model.model_validate(response.json())
        self._raise_service_error(response)
        raise AssertionError("unreachable")

    def _raise_service_error(self, response: httpx.Response) -> NoReturn:
        try:
            payload = response.json()
        except ValueError:
            payload = {"detail": response.text}

        detail = payload.get("detail", payload)
        if isinstance(detail, dict) and "error" in detail:
            error = ErrorResponse.model_validate(detail).error
            raise HostedServiceClientError(
                status_code=response.status_code,
                code=error.code,
                message=error.message,
            )

        raise HostedServiceClientError(
            status_code=response.status_code,
            code=None,
            message=str(detail),
        )


class HostedServiceClient(BaseHostedServiceClient[RunReport]):
    """Async client for generic hosted agent-forge runs."""

    def _validate_report(self, payload: dict[str, Any]) -> RunReport:
        return RunReport.model_validate(payload)


class ControlPlaneClient(BaseHostedServiceClient[RunReport]):
    """Async HTTP client for managing multi-agent system deployments and dispatches."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str = "",
        tenant_id: str | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(base_url=base_url, api_key=api_key, http_client=http_client)
        self._tenant_id = tenant_id

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self._api_key:
            headers["X-Agent-Forge-API-Key"] = self._api_key
        if self._tenant_id:
            headers["X-Agent-Forge-Tenant"] = self._tenant_id
        return headers

    async def deploy_system(self, request: SystemDeployRequest) -> SystemDeploymentResponse:
        """Deploy a declarative system manifest as an immutable control-plane revision."""
        response = await self._client.post(
            "/v1/systems",
            json=request.model_dump(mode="json", exclude_none=True),
            headers=self._headers(),
        )
        return self._parse_response(response, SystemDeploymentResponse)

    async def list_systems(self) -> SystemListResponse:
        """List systems visible to the authenticated tenant."""
        response = await self._client.get("/v1/systems", headers=self._headers())
        return self._parse_response(response, SystemListResponse)

    async def get_system(self, system_name: str) -> SystemDeploymentResponse:
        """Get active stable/canary deployment pointers for *system_name*."""
        response = await self._client.get(f"/v1/systems/{system_name}", headers=self._headers())
        return self._parse_response(response, SystemDeploymentResponse)

    async def list_revisions(self, system_name: str) -> list[SystemRevisionSummary]:
        """List immutable revisions for *system_name*."""
        response = await self._client.get(
            f"/v1/systems/{system_name}/revisions", headers=self._headers()
        )
        if response.is_success:
            return [SystemRevisionSummary.model_validate(item) for item in response.json()]
        self._raise_service_error(response)
        raise AssertionError("unreachable")

    async def promote_system(
        self, system_name: str, *, notes: str = ""
    ) -> SystemDeploymentResponse:
        """Promote the active canary revision for *system_name* to stable."""
        payload = SystemPromoteRequest(notes=notes).model_dump(mode="json")
        response = await self._client.post(
            f"/v1/systems/{system_name}/promote",
            json=payload,
            headers=self._headers(),
        )
        return self._parse_response(response, SystemDeploymentResponse)

    async def rollback_system(
        self,
        system_name: str,
        *,
        target_revision: int | None = None,
        notes: str = "",
    ) -> SystemDeploymentResponse:
        """Roll back *system_name* to the previous or specified revision."""
        payload = SystemRollbackRequest(target_revision=target_revision, notes=notes).model_dump(
            mode="json", exclude_none=True
        )
        response = await self._client.post(
            f"/v1/systems/{system_name}/rollback",
            json=payload,
            headers=self._headers(),
        )
        return self._parse_response(response, SystemDeploymentResponse)

    async def dispatch_execution(
        self,
        system_name: str,
        request: SystemDispatchRequest,
        *,
        idempotency_key: str | None = None,
    ) -> SystemExecutionResponse:
        """Dispatch a goal execution against *system_name*."""
        headers = self._headers()
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        response = await self._client.post(
            f"/v1/systems/{system_name}/dispatch",
            json=request.model_dump(mode="json", exclude_none=True),
            headers=headers,
        )
        return self._parse_response(response, SystemExecutionResponse)

    async def get_execution(self, execution_id: str) -> SystemExecutionResponse:
        """Poll a control-plane system execution."""
        response = await self._client.get(
            f"/v1/system-runs/{execution_id}", headers=self._headers()
        )
        return self._parse_response(response, SystemExecutionResponse)

    async def cancel_execution(self, execution_id: str) -> SystemExecutionResponse:
        """Cancel a running or queued control-plane system execution."""
        response = await self._client.post(
            f"/v1/system-runs/{execution_id}/cancel", headers=self._headers()
        )
        return self._parse_response(response, SystemExecutionResponse)

    async def wait_for_execution(
        self,
        execution_id: str,
        *,
        poll_interval_seconds: float = 0.05,
        max_polls: int = 100,
    ) -> SystemExecutionResponse:
        """Wait until *execution_id* reaches a terminal status."""
        for _ in range(max_polls):
            status = await self.get_execution(execution_id)
            if status.status in {"completed", "failed", "cancelled"}:
                return status
            await asyncio.sleep(poll_interval_seconds)
        msg = f"timed out waiting for control-plane execution: {execution_id}"
        raise TimeoutError(msg)

    async def list_events(self, *, limit: int = 50) -> ControlPlaneEventsResponse:
        """List recent governance events scoped to the authenticated tenant."""
        response = await self._client.get(
            f"/v1/control-plane/events?limit={limit}", headers=self._headers()
        )
        return self._parse_response(response, ControlPlaneEventsResponse)

    async def get_usage(self) -> TenantQuotaUsageResponse:
        """Fetch active concurrency and daily usage metrics for the tenant."""
        response = await self._client.get("/v1/control-plane/usage", headers=self._headers())
        return self._parse_response(response, TenantQuotaUsageResponse)
