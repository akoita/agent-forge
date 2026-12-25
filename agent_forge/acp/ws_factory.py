"""``GET /workspace/factory-report``: the month's factory metrics of the open folder (#861)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, Request

from agent_forge.factory_metrics import FactoryMonthError, factory_report

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi import FastAPI


def register_factory_report_route(
    app: FastAPI, auth: Any, workspace_root: Callable[[], Any]
) -> None:
    """Add the read-only monthly report that Studio's branch card shows.

    Args:
        app: The bridge app.
        auth: Session checks.
        workspace_root: Callable returning this request's project folder, or ``None``.
    """

    @app.get("/workspace/factory-report")
    async def workspace_factory_report(request: Request, month: str = "") -> dict[str, Any]:
        auth.authenticate_http(request)
        root = workspace_root()
        if root is None:
            raise HTTPException(status_code=409, detail="Open a folder first.")
        try:
            report = await asyncio.to_thread(factory_report, root, month=month or None)
        except FactoryMonthError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return report.to_json()


__all__ = ["register_factory_report_route"]
