"""Build the bundled sandbox images from the Dockerfiles shipped with agent-forge.

Studio offers this when a session asks for a sandbox image that Docker does not
have, so the user does not have to find the right ``make build-sandbox-*``
target. Only the images agent-forge ships a Dockerfile for can be built here;
a custom image name is refused. Building an image does not change how the
sandbox runs: the container keeps its network, user and resource limits.
"""

from __future__ import annotations

import asyncio
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.observability import get_logger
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


def bundled_dockerfile(image: str) -> Path | None:
    """Return the shipped Dockerfile that builds *image*, or ``None``."""
    name = BUNDLED_DOCKERFILES.get(image.strip())
    if name is None:
        return None
    path = _SANDBOX_DIR / name
    return path if path.is_file() else None


@dataclass
class ImageBuild:
    """Progress of one image build, as Studio shows it."""

    image: str
    state: str = "idle"  # idle | building | done | failed
    step: int = 0
    total_steps: int = 0
    current: str = ""
    error: str = ""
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

    def to_dict(self, *, present: bool) -> dict[str, Any]:
        """JSON form for the Studio route."""
        return {
            "image": self.image,
            "present": present,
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
    """Build bundled sandbox images in the background, one at a time.

    Args:
        client_factory: Returns a docker-py ``DockerClient``. Defaults to
            ``docker.from_env``.
    """

    def __init__(self, client_factory: Callable[[], Any] | None = None) -> None:
        self._client_factory = client_factory or _docker_from_env
        self._builds: dict[str, ImageBuild] = {}
        self._lock = threading.Lock()
        self._tasks: set[asyncio.Task[None]] = set()

    def _present(self, image: str) -> bool:
        try:
            client = self._client_factory()
            client.images.get(image)
        except Exception:  # noqa: BLE001 - missing image, or Docker unreachable
            return False
        return True

    def status(self, image: str) -> dict[str, Any]:
        """Report whether *image* exists and how its last build went."""
        build = self._builds.get(image) or ImageBuild(image=image)
        present = build.state != "building" and self._present(image)
        return build.to_dict(present=present)

    def start(self, image: str) -> dict[str, Any]:
        """Start building *image* unless a build is already running.

        Raises:
            ValueError: When agent-forge ships no Dockerfile for *image*.
        """
        dockerfile = bundled_dockerfile(image)
        if dockerfile is None:
            known = ", ".join(sorted(BUNDLED_DOCKERFILES))
            msg = f"Studio can only build the images agent-forge ships: {known}"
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

    async def _run(self, build: ImageBuild, dockerfile: Path) -> None:
        logger.info("sandbox_image_build_started", image=build.image)
        try:
            await asyncio.to_thread(self._build_blocking, build, dockerfile)
        except Exception as exc:  # noqa: BLE001 - reported to the user
            build.error = build.error or str(exc) or type(exc).__name__
        build.finished_at = time.monotonic()
        build.state = "failed" if build.error else "done"
        logger.info(
            "sandbox_image_build_finished",
            image=build.image,
            state=build.state,
            seconds=round(build.finished_at - (build.started_at or build.finished_at), 1),
        )

    def _build_blocking(self, build: ImageBuild, dockerfile: Path) -> None:
        client = self._client_factory()
        chunks: Iterable[dict[str, Any]] = client.api.build(
            path=str(dockerfile.parent),
            dockerfile=dockerfile.name,
            tag=build.image,
            rm=True,
            forcerm=True,
            decode=True,
        )
        for chunk in chunks:
            if isinstance(chunk, dict):
                build.apply(chunk)
            if build.error:
                return


def _docker_from_env() -> Any:
    import docker

    return docker.from_env()
