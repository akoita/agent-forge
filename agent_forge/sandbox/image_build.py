"""Get the bundled sandbox images: pull them from the registry, else build them.

Studio offers this when a session asks for a sandbox image that Docker does not
have, or one built from an older Dockerfile. Each bundled image carries a label
with the SHA-256 of its Dockerfile, so a stale image is detected and replaced
(ADR-040). A pulled image is used only when its label matches the Dockerfile
this agent-forge ships; otherwise Studio builds it locally. Only the images
agent-forge ships a Dockerfile for are handled; a custom image name is refused.
Getting an image does not change how the sandbox runs: the container keeps its
network, user and resource limits.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.observability import get_logger
from agent_forge.sandbox.image_signature import (
    SignatureCheck,
    SignaturePolicy,
    check_image_signature,
)
from agent_forge.sandbox.toolchain import TOOLCHAIN_IMAGES

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

logger = get_logger("sandbox.image_build")

_SANDBOX_DIR = Path(__file__).resolve().parent
_STEP = re.compile(r"^Step (\d+)/(\d+)\s*:\s*(.*)$")
_MAX_LINES = 200

#: Image tag → Dockerfile name next to this module (the ``make build-sandbox*`` targets).
BUNDLED_DOCKERFILES: dict[str, str] = {
    image: "Dockerfile" if toolchain == "python" else f"Dockerfile.{toolchain}"
    for toolchain, image in TOOLCHAIN_IMAGES.items()
}


#: Image label holding the SHA-256 of the Dockerfile the image was built from.
DOCKERFILE_LABEL = "org.agent-forge.dockerfile-sha256"


def bundled_dockerfile(image: str) -> Path | None:
    """Return the shipped Dockerfile that builds *image*, or ``None``."""
    name = BUNDLED_DOCKERFILES.get(image.strip())
    if name is None:
        return None
    path = _SANDBOX_DIR / name
    return path if path.is_file() else None


def dockerfile_digest(image: str) -> str | None:
    """SHA-256 of the shipped Dockerfile that builds *image*, or ``None``."""
    path = bundled_dockerfile(image)
    if path is None:
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def image_freshness(client: Any, image: str) -> str:
    """``missing``, ``fresh``, ``stale``, ``unknown`` or ``custom`` (not bundled).

    A bundled image without the label predates labels and counts as stale.
    ``unknown`` means Docker returned no label data to compare.
    """
    digest = dockerfile_digest(image)
    if digest is None:
        return "custom"
    try:
        found = client.images.get(image)
    except Exception:  # noqa: BLE001 - missing image, or Docker unreachable
        return "missing"
    labels = getattr(found, "labels", None)
    if labels is None:
        labels = {}
    if not isinstance(labels, dict):
        return "unknown"
    return "fresh" if labels.get(DOCKERFILE_LABEL) == digest else "stale"


@dataclass
class ImageBuild:
    """Progress of one image build, as Studio shows it."""

    image: str
    state: str = "idle"  # idle | building | done | failed
    step: int = 0
    total_steps: int = 0
    current: str = ""
    error: str = ""
    source: str = ""  # pull | build
    started_at: float | None = None
    finished_at: float | None = None
    lines: deque[str] = field(default_factory=lambda: deque(maxlen=_MAX_LINES))

    def apply(self, chunk: dict[str, Any]) -> None:
        """Fold one decoded Docker build chunk into the progress."""
        if "error" in chunk or "errorDetail" in chunk:
            detail = chunk.get("errorDetail") or {}
            message = detail.get("message") if isinstance(detail, dict) else None
            self.error = str(message or chunk.get("error") or "The build failed").strip()
            self.lines.append(self.error)
            return
        text = chunk.get("stream") or chunk.get("status") or ""
        for raw in str(text).splitlines():
            line = raw.rstrip()
            if not line:
                continue
            self.lines.append(line)
            match = _STEP.match(line.strip())
            if match:
                self.step = int(match.group(1))
                self.total_steps = int(match.group(2))
                self.current = match.group(3).strip()

    def to_dict(self, *, present: bool, stale: bool = False) -> dict[str, Any]:
        """JSON form for the Studio route."""
        return {
            "image": self.image,
            "present": present,
            "stale": stale,
            "source": self.source,
            "buildable": bundled_dockerfile(self.image) is not None,
            "state": self.state,
            "step": self.step,
            "totalSteps": self.total_steps,
            "current": self.current,
            "error": self.error,
            "log": list(self.lines)[-40:],
            "elapsedSeconds": (
                round((self.finished_at or time.monotonic()) - self.started_at, 1)
                if self.started_at is not None
                else None
            ),
        }


class SandboxImageBuilder:
    """Pull or build bundled sandbox images in the background, one at a time.

    Args:
        client_factory: Returns a docker-py ``DockerClient``. Defaults to
            ``docker.from_env``.
        registry: Registry namespace to pull prebuilt images from, such as
            ``ghcr.io/akoita``. Empty skips the pull and always builds.
        signature_policy: How a pulled image's signature is checked
            (``auto``, ``require`` or ``off``); see :mod:`image_signature`.
        signature_checker: Replaces :func:`check_image_signature` in tests.
    """

    def __init__(
        self,
        client_factory: Callable[[], Any] | None = None,
        *,
        registry: str = "",
        signature_policy: SignaturePolicy = "auto",
        signature_checker: Callable[[str, str, SignaturePolicy], SignatureCheck] | None = None,
    ) -> None:
        self._client_factory = client_factory or _docker_from_env
        self._registry = registry.strip().rstrip("/")
        self._signature_policy: SignaturePolicy = signature_policy
        self._check_signature = signature_checker or check_image_signature
        self._builds: dict[str, ImageBuild] = {}
        self._lock = threading.Lock()
        self._tasks: set[asyncio.Task[None]] = set()

    def _freshness(self, image: str) -> str:
        try:
            client = self._client_factory()
        except Exception:  # noqa: BLE001 - Docker unreachable
            return "missing"
        return image_freshness(client, image)

    def status(self, image: str) -> dict[str, Any]:
        """Report whether *image* exists, is current, and how its last build went."""
        build = self._builds.get(image) or ImageBuild(image=image)
        if build.state == "building":
            return build.to_dict(present=False)
        freshness = self._freshness(image)
        present = freshness in {"fresh", "stale", "unknown", "custom"}
        return build.to_dict(present=present, stale=freshness == "stale")

    def start(self, image: str) -> dict[str, Any]:
        """Start building *image* unless a build is already running.

        Raises:
            ValueError: When agent-forge ships no Dockerfile for *image*.
        """
        dockerfile = bundled_dockerfile(image)
        if dockerfile is None:
            known = ", ".join(sorted(BUNDLED_DOCKERFILES))
            msg = f"Studio can only get the images agent-forge ships: {known}"
            raise ValueError(msg)
        with self._lock:
            running = any(b.state == "building" for b in self._builds.values())
            current = self._builds.get(image)
            if current is not None and current.state == "building":
                return current.to_dict(present=False)
            if running:
                msg = "Another sandbox image is being built; wait for it to finish"
                raise ValueError(msg)
            build = ImageBuild(image=image, state="building", started_at=time.monotonic())
            self._builds[image] = build
        task = asyncio.get_running_loop().create_task(self._run(build, dockerfile))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return build.to_dict(present=False)

    async def get(self, image: str) -> dict[str, Any]:
        """Pull or build *image* and wait for the result, as :meth:`status` gives it.

        Raises:
            ValueError: As :meth:`start`.
        """
        self.start(image)
        await asyncio.gather(*self._tasks)
        return self.status(image)

    async def _run(self, build: ImageBuild, dockerfile: Path) -> None:
        logger.info("sandbox_image_build_started", image=build.image)
        try:
            pulled = await asyncio.to_thread(self._pull_blocking, build)
            if not pulled:
                build.error = ""
                await asyncio.to_thread(self._build_blocking, build, dockerfile)
        except Exception as exc:  # noqa: BLE001 - reported to the user
            build.error = build.error or str(exc) or type(exc).__name__
        build.finished_at = time.monotonic()
        build.state = "failed" if build.error else "done"
        logger.info(
            "sandbox_image_build_finished",
            image=build.image,
            state=build.state,
            source=build.source,
            seconds=round(build.finished_at - (build.started_at or build.finished_at), 1),
        )

    def _pull_blocking(self, build: ImageBuild) -> bool:
        """Pull the prebuilt image; keep it only when its Dockerfile label matches."""
        if not self._registry:
            return False
        repository, _, tag = build.image.rpartition(":")
        digest = dockerfile_digest(build.image) or ""
        remote = f"{self._registry}/{repository.rsplit('/', 1)[-1]}"
        # Published as <tag>-<12 hex of the Dockerfile SHA-256>: the image built
        # from exactly the Dockerfile this version ships.
        remote_tag = f"{tag}-{digest[:12]}"
        build.source = "pull"
        build.current = f"Pulling {remote}:{remote_tag}"
        client = self._client_factory()
        try:
            for chunk in client.api.pull(remote, tag=remote_tag, stream=True, decode=True):
                if isinstance(chunk, dict) and not ("error" in chunk or "errorDetail" in chunk):
                    build.apply(chunk)
            pulled = client.images.get(f"{remote}:{remote_tag}")
        except Exception as exc:  # noqa: BLE001 - fall back to a local build
            logger.info("sandbox_image_pull_failed", image=build.image, error=str(exc))
            build.lines.append(f"Pull failed ({exc}); building locally instead.")
            return False
        labels = getattr(pulled, "labels", None) or {}
        if labels.get(DOCKERFILE_LABEL) != digest:
            build.lines.append("The published image is for another version; building locally.")
            return False
        check = self._check_signature(
            _repo_digest(pulled, remote), self._registry, self._signature_policy
        )
        build.lines.append(check.detail)
        if not check.accepted:
            logger.warning(
                "sandbox_image_signature_rejected", image=build.image, detail=check.detail
            )
            build.lines.append("Building locally from the shipped Dockerfile instead.")
            _remove_quietly(client, f"{remote}:{remote_tag}")
            return False
        pulled.tag(repository, tag)
        return True

    def _build_blocking(self, build: ImageBuild, dockerfile: Path) -> None:
        build.source = "build"
        build.current = ""
        client = self._client_factory()
        chunks: Iterable[dict[str, Any]] = client.api.build(
            path=str(dockerfile.parent),
            dockerfile=dockerfile.name,
            tag=build.image,
            labels={DOCKERFILE_LABEL: dockerfile_digest(build.image) or ""},
            rm=True,
            forcerm=True,
            decode=True,
        )
        for chunk in chunks:
            if isinstance(chunk, dict):
                build.apply(chunk)
            if build.error:
                return


def _repo_digest(image: Any, remote: str) -> str:
    """The pulled image as ``<remote>@sha256:...``, or ``""`` when Docker reports none."""
    attrs = getattr(image, "attrs", None) or {}
    for ref in attrs.get("RepoDigests") or ():
        if isinstance(ref, str) and ref.startswith(f"{remote}@"):
            return ref
    return ""


def _remove_quietly(client: Any, ref: str) -> None:
    """Drop a rejected pulled image so it is never used by mistake."""
    try:
        client.images.remove(ref, force=True)
    except Exception:  # noqa: BLE001 - best effort; the tag is never used
        logger.info("sandbox_image_remove_failed", image=ref)


def _docker_from_env() -> Any:
    import docker

    return docker.from_env()
