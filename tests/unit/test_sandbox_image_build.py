"""Studio builds the bundled sandbox images when a project needs one."""

from __future__ import annotations

import asyncio
import threading
from typing import TYPE_CHECKING, Any

import pytest
from waiting import polling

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
    for _ in polling():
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
    with pytest.raises(ValueError, match="only get the images agent-forge ships"):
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


# --- Fresh images and pull-first (ADR-040) ------------------------------------

from agent_forge.sandbox.image_build import (  # noqa: E402
    DOCKERFILE_LABEL,
    dockerfile_digest,
    image_freshness,
)
from agent_forge.sandbox.image_signature import SignatureCheck  # noqa: E402

_NODE = "agent-forge-sandbox:node"


class _Labeled:
    def __init__(self, labels: dict[str, str], tags: list[str] | None = None) -> None:
        self.labels = labels
        self.tags = tags if tags is not None else []
        self.attrs = {"RepoDigests": [f"ghcr.io/akoita/agent-forge-sandbox@sha256:{'a' * 64}"]}

    def tag(self, repository: str, tag: str) -> None:
        self.tags.append(f"{repository}:{tag}")


class _LabeledImages:
    def __init__(self, images: dict[str, _Labeled]) -> None:
        self.images = images
        self.removed: list[str] = []

    def remove(self, image: str, force: bool = False) -> None:
        self.removed.append(image)
        self.images.pop(image, None)

    def get(self, image: str) -> _Labeled:
        if image not in self.images:
            raise LookupError(image)
        return self.images[image]


class _PullApi:
    def __init__(self, client: _PullDocker) -> None:
        self.client = client

    def pull(self, repository: str, *, tag: str, stream: bool, decode: bool) -> Any:
        self.client.pulls.append(f"{repository}:{tag}")
        if self.client.pull_error:
            raise RuntimeError("denied")
        yield {"status": "Downloading"}
        self.client.images.images[f"{repository}:{tag}"] = _Labeled(self.client.pulled_labels)

    def build(self, **kwargs: Any) -> Any:
        self.client.builds.append(kwargs)
        yield {"stream": "Step 1/1 : FROM x\n"}
        self.client.images.images[kwargs["tag"]] = _Labeled(kwargs["labels"])


class _PullDocker:
    def __init__(self, *, pulled_labels: dict[str, str], pull_error: bool = False) -> None:
        self.images = _LabeledImages({})
        self.api = _PullApi(self)
        self.pulled_labels = pulled_labels
        self.pull_error = pull_error
        self.pulls: list[str] = []
        self.builds: list[dict[str, Any]] = []


def test_freshness_compares_the_dockerfile_label() -> None:
    digest = dockerfile_digest(_NODE)
    assert digest is not None and len(digest) == 64
    client = _PullDocker(pulled_labels={})
    assert image_freshness(client, _NODE) == "missing"
    client.images.images[_NODE] = _Labeled({DOCKERFILE_LABEL: digest})
    assert image_freshness(client, _NODE) == "fresh"
    client.images.images[_NODE] = _Labeled({DOCKERFILE_LABEL: "0" * 64})
    assert image_freshness(client, _NODE) == "stale"
    client.images.images[_NODE] = _Labeled({})
    assert image_freshness(client, _NODE) == "stale"
    assert image_freshness(client, "acme/tools:1") == "custom"


async def _finish(builder: SandboxImageBuilder, image: str) -> dict[str, Any]:
    builder.start(image)
    for _ in polling():
        status = builder.status(image)
        if status["state"] != "building":
            return status
        await asyncio.sleep(0.01)
    raise AssertionError("build did not finish")


@pytest.mark.asyncio
async def test_matching_published_image_is_pulled_and_tagged() -> None:
    client = _PullDocker(pulled_labels={DOCKERFILE_LABEL: dockerfile_digest(_NODE) or ""})
    seen: list[tuple[str, str, str]] = []

    def accept(ref: str, registry: str, policy: str) -> SignatureCheck:
        seen.append((ref, registry, policy))
        return SignatureCheck(True, "Signature verified.")

    builder = SandboxImageBuilder(
        lambda: client, registry="ghcr.io/akoita/", signature_checker=accept
    )
    status = await _finish(builder, _NODE)
    remote = f"ghcr.io/akoita/agent-forge-sandbox:node-{(dockerfile_digest(_NODE) or '')[:12]}"
    assert seen == [
        (f"ghcr.io/akoita/agent-forge-sandbox@sha256:{'a' * 64}", "ghcr.io/akoita", "auto")
    ]
    assert client.pulls == [remote]
    assert client.builds == []
    assert (status["state"], status["source"], status["stale"]) == ("done", "pull", False)
    assert "agent-forge-sandbox:node" in client.images.images[remote].tags


@pytest.mark.asyncio
@pytest.mark.parametrize(("labels", "error"), [({DOCKERFILE_LABEL: "old"}, False), ({}, True)])
async def test_mismatched_or_failed_pull_builds_locally_with_the_label(
    labels: dict[str, str], error: bool
) -> None:
    client = _PullDocker(pulled_labels=labels, pull_error=error)
    builder = SandboxImageBuilder(lambda: client, registry="ghcr.io/akoita")
    status = await _finish(builder, _NODE)
    assert (status["state"], status["source"]) == ("done", "build")
    assert client.builds[0]["labels"] == {DOCKERFILE_LABEL: dockerfile_digest(_NODE)}
    assert image_freshness(client, _NODE) == "fresh"


@pytest.mark.asyncio
async def test_unsigned_published_image_is_removed_and_built_locally() -> None:
    client = _PullDocker(pulled_labels={DOCKERFILE_LABEL: dockerfile_digest(_NODE) or ""})

    def reject(ref: str, registry: str, policy: str) -> SignatureCheck:
        return SignatureCheck(False, "Signature check failed: no matching signatures")

    builder = SandboxImageBuilder(
        lambda: client,
        registry="ghcr.io/akoita",
        signature_policy="require",
        signature_checker=reject,
    )
    status = await _finish(builder, _NODE)
    remote = f"ghcr.io/akoita/agent-forge-sandbox:node-{(dockerfile_digest(_NODE) or '')[:12]}"
    assert (status["state"], status["source"]) == ("done", "build")
    assert client.images.removed == [remote]
    assert any("no matching signatures" in line for line in status["log"])
    assert image_freshness(client, _NODE) == "fresh"


@pytest.mark.asyncio
async def test_no_registry_always_builds() -> None:
    client = _PullDocker(pulled_labels={})
    status = await _finish(SandboxImageBuilder(lambda: client), _NODE)
    assert client.pulls == []
    assert status["source"] == "build"


def test_stale_image_status_is_reported() -> None:
    client = _PullDocker(pulled_labels={})
    client.images.images[_NODE] = _Labeled({DOCKERFILE_LABEL: "old"})
    status = SandboxImageBuilder(lambda: client).status(_NODE)
    assert (status["present"], status["stale"]) == (True, True)


@pytest.mark.asyncio
async def test_docker_refuses_a_stale_bundled_image(tmp_path: Path) -> None:
    from unittest.mock import MagicMock, patch

    from agent_forge.llm.errors import SandboxStartupError
    from agent_forge.sandbox.base import SandboxConfig
    from agent_forge.sandbox.docker import DockerSandbox

    client = MagicMock()
    client.images.get.return_value = _Labeled({DOCKERFILE_LABEL: "old"})
    with patch("agent_forge.sandbox.docker.docker") as mock_docker:
        mock_docker.from_env.return_value = client
        with pytest.raises(SandboxStartupError, match="is out of date"):
            await DockerSandbox().start(str(tmp_path), SandboxConfig(image=_NODE))
    client.containers.run.assert_not_called()
