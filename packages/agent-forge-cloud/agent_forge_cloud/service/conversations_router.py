"""FastAPI router for hosted conversations (`/v1/conversations`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter, Request

from agent_forge_cloud.service.conversation_models import (
    ApprovalAnswer,
    Conversation,
    ConversationDiff,
    ConversationRequest,
    ConversationTurn,
    PendingApproval,
    TurnRequest,
)
from agent_forge_cloud.service.models import RunReceipt
from agent_forge_cloud.service.runs_router import request_origin

if TYPE_CHECKING:
    from agent_forge_cloud.service.conversations import ConversationService


def build_conversations_router(conversations: ConversationService) -> APIRouter:
    """Routes that hold a conversation and answer its approvals."""
    router = APIRouter(prefix="/v1/conversations")

    @router.post("", response_model=Conversation, status_code=201)
    async def create(request: ConversationRequest, http: Request) -> Conversation:
        return await conversations.create(request, dict(http.headers), request_origin(http))

    @router.get("/{conversation_id}", response_model=Conversation)
    async def get(conversation_id: str, http: Request) -> Conversation:
        return conversations.get(conversation_id, dict(http.headers), request_origin(http))

    @router.delete("/{conversation_id}", status_code=204)
    async def delete(conversation_id: str, http: Request) -> None:
        await conversations.delete(conversation_id, dict(http.headers), request_origin(http))

    @router.post("/{conversation_id}/turns", response_model=ConversationTurn, status_code=202)
    async def start_turn(
        conversation_id: str, request: TurnRequest, http: Request
    ) -> ConversationTurn:
        return conversations.start_turn(
            conversation_id, request.message, dict(http.headers), request_origin(http)
        )

    @router.post("/{conversation_id}/turns/{turn}/cancel", response_model=ConversationTurn)
    async def cancel_turn(conversation_id: str, turn: int, http: Request) -> ConversationTurn:
        return await conversations.cancel_turn(
            conversation_id, turn, dict(http.headers), request_origin(http)
        )

    @router.get("/{conversation_id}/turns/{turn}/receipt", response_model=RunReceipt)
    async def receipt(conversation_id: str, turn: int, http: Request) -> RunReceipt:
        return conversations.receipt(
            conversation_id, turn, dict(http.headers), request_origin(http)
        )

    @router.post("/{conversation_id}/approvals/{approval_id}", response_model=PendingApproval)
    async def answer(
        conversation_id: str, approval_id: str, request: ApprovalAnswer, http: Request
    ) -> PendingApproval:
        return conversations.answer(
            conversation_id, approval_id, request, dict(http.headers), request_origin(http)
        )

    @router.get("/{conversation_id}/diff", response_model=ConversationDiff)
    async def diff(conversation_id: str, http: Request) -> ConversationDiff:
        return await conversations.diff(conversation_id, dict(http.headers), request_origin(http))

    return router
