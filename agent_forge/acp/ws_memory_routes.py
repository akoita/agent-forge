"""Studio HTTP routes for a project's notes and the notes agents suggest."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from agent_forge.agent.memory import RepoMemoryStore
from agent_forge.agent.note_suggestions import NoteSuggestionError, NoteSuggestions

if TYPE_CHECKING:
    from agent_forge.acp.ws_transport import ACPTransportAuth
    from agent_forge.acp.ws_workspace import WorkspaceHolder


class MemoryAddBody(BaseModel):
    """Request body for adding a persistent repository memory entry."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=2000)
    category: str = Field(default="general", max_length=64)


class MemoryRemoveBody(BaseModel):
    """Request body for removing a repository memory entry by ID or prefix."""

    model_config = ConfigDict(extra="forbid")

    entry_id: str = Field(min_length=1, max_length=64)


class NoteAnswerBody(BaseModel):
    """Request body for keeping or dismissing a suggested note."""

    model_config = ConfigDict(extra="forbid")

    suggestion_id: str = Field(min_length=1, max_length=64)
    keep: bool


def _serialize_memory_snapshot(store: RepoMemoryStore) -> dict[str, Any]:
    entries = [
        {
            "id": item.id,
            "category": item.category,
            "text": item.text,
            "created_at": item.created_at,
        }
        for item in store.load_entries()
    ]
    raw = store.raw_text()
    suggestions = NoteSuggestions(store.repo_root)
    return {
        "path": store.relative_path,
        "entries": entries,
        "raw": raw,
        "suggestions": [asdict(item) for item in suggestions.waiting()],
        "kept": suggestions.kept(),
    }


def register_memory_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
) -> None:
    """Add the routes that read and change the notes of the open project."""

    def _store() -> RepoMemoryStore:
        return RepoMemoryStore(workspace.require().root)

    @app.get("/workspace/memory")
    async def workspace_memory_list(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request)
        return await asyncio.to_thread(_serialize_memory_snapshot, _store())

    @app.post("/workspace/memory/add")
    async def workspace_memory_add(request: Request, body: MemoryAddBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        store = _store()
        try:
            entry, added = await asyncio.to_thread(store.add, body.text, category=body.category)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        snapshot = await asyncio.to_thread(_serialize_memory_snapshot, store)
        return {
            "added": added,
            "entry": {
                "id": entry.id,
                "category": entry.category,
                "text": entry.text,
                "created_at": entry.created_at,
            },
            **snapshot,
        }

    @app.post("/workspace/memory/remove")
    async def workspace_memory_remove(request: Request, body: MemoryRemoveBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        store = _store()
        removed = await asyncio.to_thread(store.remove, body.entry_id)
        if not removed:
            raise HTTPException(status_code=404, detail=f"Memory entry not found: {body.entry_id}")
        snapshot = await asyncio.to_thread(_serialize_memory_snapshot, store)
        return {"removed": True, **snapshot}

    @app.post("/workspace/memory/clear")
    async def workspace_memory_clear(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        store = _store()
        cleared = await asyncio.to_thread(store.clear)
        snapshot = await asyncio.to_thread(_serialize_memory_snapshot, store)
        return {"cleared": cleared, **snapshot}

    @app.post("/workspace/memory/suggestion")
    async def workspace_memory_suggestion(request: Request, body: NoteAnswerBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        store = _store()
        suggestions = NoteSuggestions(store.repo_root)
        answer = suggestions.keep if body.keep else suggestions.dismiss
        try:
            await asyncio.to_thread(answer, body.suggestion_id)
        except NoteSuggestionError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return await asyncio.to_thread(_serialize_memory_snapshot, store)
