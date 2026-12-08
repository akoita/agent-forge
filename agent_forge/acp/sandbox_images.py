"""Studio routes that report and build the bundled sandbox images.

``GET /settings/sandbox-image?image=...`` says whether Docker has the image and
how a build is going. ``POST /settings/sandbox-image/build`` starts a build of
an image agent-forge ships a Dockerfile for. Studio polls the first route to
show progress on the error card that offered the build.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from fastapi import FastAPI

    from agent_forge.acp.ws_transport import ACPTransportAuth
    from agent_forge.sandbox.image_build import SandboxImageBuilder


class SandboxImageBody(BaseModel):
    """The image to build, by tag."""

    image: str = Field(min_length=1, max_length=200)


def register_sandbox_image_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    builder: SandboxImageBuilder,
) -> None:
    """Add the ``/settings/sandbox-image`` routes to *app*."""

    @app.get("/settings/sandbox-image")
    async def sandbox_image_status(request: Request, image: str) -> dict[str, Any]:
        auth.authenticate_http(request)
        return builder.status(image.strip())

    @app.post("/settings/sandbox-image/build")
    async def build_sandbox_image(request: Request, body: SandboxImageBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        try:
            return builder.start(body.image.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
