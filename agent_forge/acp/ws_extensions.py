"""``GET /workspace/extensions``: skills, plugins and hooks of the open folder (#626)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, Request

from agent_forge.plugins.inventory import build_inventory

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi import FastAPI


def register_extension_routes(
    app: FastAPI,
    auth: Any,
    workspace_root: Callable[[], Any],
    config_loader: Callable[[], Any],
) -> None:
    """Add the read-only listing Studio's Extensions view shows.

    Args:
        app: The bridge app.
        auth: Session checks.
        workspace_root: Callable returning this request's project folder, or ``None``.
        config_loader: Loads the user's configuration.
    """

    @app.get("/workspace/extensions")
    async def workspace_extensions(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request)
        root = workspace_root()
        if root is None:
            raise HTTPException(status_code=409, detail="Open a folder first.")
        return await asyncio.to_thread(lambda: build_inventory(config_loader(), root))


__all__ = ["register_extension_routes"]
