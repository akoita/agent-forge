"""Studio builds the bundled sandbox images when a project needs one."""

from __future__ import annotations

import asyncio
import threading
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.sandbox.docker import _build_hint
from agent_forge.sandbox.image_build import (
    BUNDLED_DOCKERFILES,
    ImageBuild,
    SandboxImageBuilder,
    bundled_dockerfile,
)
from agent_forge.sandbox.toolchain import TOOLCHAIN_IMAGES

if TYPE_CHECKING:
    from pathlib import Path

TOKEN = "t" * 32


class _Images:
    def __init__(self, present: set[str]) -> None:
        self.present = present

    def get(self, image: str) -> object:
        if image not in self.present:
            raise LookupError(image)
        return object()


class _Api:
    def __init__(self, client: _FakeDocker) -> None:
        self.client = client

    def build(self, **kwargs: Any) -> Any:
        self.client.calls.append(kwargs)
        self.client.gate.wait(5)
        yield {"stream": "Step 1/3 : FROM python:3.12-slim\n"}
        yield {"stream": " ---> abc\n"}
        yield {"stream": "Step 2/3 : RUN apt-get update\n"}
        if self.client.fail:
            yield {"errorDetail": {"message": "apt failed"}, "error": "apt failed"}
            return
        yield {"stream": "Step 3/3 : USER agent\n"}
        self.client.images.present.add(kwargs["tag"])


class _FakeDocker:
    def __init__(self, *, fail: bool = False) -> None:
        self.images = _Images(set())
        self.api = _Api(self)
        self.calls: list[dict[str, Any]] = []
        self.fail = fail
        self.gate = threading.Event()


def test_every_toolchain_image_has_a_shipped_dockerfile() -> None:
    for image in TOOLCHAIN_IMAGES.values():
        assert bundled_dockerfile(image) is not None, image
    assert bundled_dockerfile("acme/tools:latest") is None


def test_build_hint_names_the_right_make_target() -> None:
    assert "`make build-sandbox-node`" in _build_hint("agent-forge-sandbox:node")
    assert "`make build-sandbox` " in _build_hint("agent-forge-sandbox:latest")
    assert "make" not in _build_hint("acme/tools:latest")


def test_progress_tracks_steps_and_errors() -> None:
    build = ImageBuild(image="agent-forge-sandbox:node")
    build.apply({"stream": "Step 2/7 : RUN npm i -g pnpm\n"})
    assert (build.step, build.total_steps, build.current) == (2, 7, "RUN npm i -g pnpm")
    build.apply({"errorDetail": {"message": "boom"}})
    assert build.error == "boom"


async def _wait_until(builder: SandboxImageBuilder, image: str, state: str) -> dict[str, Any]:
    for _ in range(200):
        status = builder.status(image)
        if status["state"] == state:
            return status
        await asyncio.sleep(0.01)
    raise AssertionError(builder.status(image))


async def test_builds_the_bundled_dockerfile_and_reports_progress() -> None:
    docker = _FakeDocker()
    builder = SandboxImageBuilder(client_factory=lambda: docker)
    image = "agent-forge-sandbox:node"
    assert builder.status(image)["present"] is False

    started = builder.start(image)
    assert started["state"] == "building"
    # A second click while it runs does not start another build.
    assert builder.start(image)["state"] == "building"
    docker.gate.set()
    done = await _wait_until(builder, image, "done")

    assert done["present"] is True
    assert (done["step"], done["totalSteps"]) == (3, 3)
    [call] = docker.calls
    assert call["tag"] == image
    assert call["dockerfile"] == BUNDLED_DOCKERFILES[image] == "Dockerfile.node"


async def test_failed_build_reports_dockers_error() -> None:
    docker = _FakeDocker(fail=True)
    docker.gate.set()
    builder = SandboxImageBuilder(client_factory=lambda: docker)
    builder.start("agent-forge-sandbox:latest")
    failed = await _wait_until(builder, "agent-forge-sandbox:latest", "failed")
    assert failed["error"] == "apt failed"
    assert failed["present"] is False


async def test_refuses_images_it_does_not_ship() -> None:
    builder = SandboxImageBuilder(client_factory=_FakeDocker)
    with pytest.raises(ValueError, match="only build the images agent-forge ships"):
        builder.start("acme/tools:latest")


def test_routes_need_auth_csrf_and_a_bundled_image(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from agent_forge.acp.server import ACPServer
    from agent_forge.acp.ws_transport import create_acp_ws_app
    from agent_forge.config import ForgeConfig

    docker = _FakeDocker()
    docker.gate.set()
    app = create_acp_ws_app(
        workspace_root=tmp_path,
        server_factory=lambda: ACPServer(config=ForgeConfig()),
        bearer_token=TOKEN,
        sandbox_idle_timeout_seconds=None,
        image_builder=SandboxImageBuilder(client_factory=lambda: docker),
    )
    with TestClient(app) as client:
        query = {"image": "agent-forge-sandbox:node"}
        assert client.get("/settings/sandbox-image", params=query).status_code == 401
        resp = client.post("/auth/session", headers={"Authorization": "Bearer " + TOKEN})
        csrf = {"X-CSRF-Token": resp.json()["csrfToken"]}
        status = client.get("/settings/sandbox-image", params=query).json()
        assert status["present"] is False
        assert status["buildable"] is True

        assert client.post("/settings/sandbox-image/build", json=query).status_code == 403
        bad = client.post(
            "/settings/sandbox-image/build", json={"image": "acme/tools"}, headers=csrf
        )
        assert bad.status_code == 400
        ok = client.post("/settings/sandbox-image/build", json=query, headers=csrf)
        assert ok.status_code == 200
        assert ok.json()["state"] == "building"
