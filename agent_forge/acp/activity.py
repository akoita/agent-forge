"""``GET /activity``: how much agent work this bridge is running.

A host program asks before it restarts Studio, such as the desktop app before
an update (ADR-062). It covers every project and window of the bridge.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import Request  # noqa: TC002 - FastAPI reads the annotation at runtime

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi import FastAPI

    from agent_forge.acp.ws_transport import ACPTransportAuth


def register_activity_route(
    app: FastAPI,
    auth: ACPTransportAuth,
    counters: list[Callable[[], int]],
) -> None:
    """Add ``GET /activity``, which sums what *counters* report now."""

    @app.get("/activity")
    async def activity(request: Request) -> dict[str, int]:
        auth.authenticate_http(request)
        return {"running": sum(count() for count in counters)}
