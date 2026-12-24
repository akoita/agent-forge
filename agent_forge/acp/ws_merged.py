"""``GET /workspace/merged-changes``: the merged changes of the open folder (#908)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, Request

from agent_forge.merged_changes import merged_changes

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi import FastAPI


def register_merged_changes_route(
    app: FastAPI, auth: Any, workspace_root: Callable[[], Any]
) -> None:
    """Add the read-only count that Studio's branch card shows.

    Args:
        app: The bridge app.
        auth: Session checks.
        workspace_root: Callable returning this request's project folder, or ``None``.
    """

    @app.get("/workspace/merged-changes")
    async def workspace_merged_changes(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request)
        root = workspace_root()
        if root is None:
            raise HTTPException(status_code=409, detail="Open a folder first.")
        return (await asyncio.to_thread(merged_changes, root)).to_json()


__all__ = ["register_merged_changes_route"]
