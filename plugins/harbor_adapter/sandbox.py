"""Agent Forge ``Sandbox`` backed by a Harbor task environment.

Harbor owns the task container's lifecycle, image, network policy and
resource limits. This sandbox only routes Agent Forge tool calls into that
container through Harbor's ``exec``, ``upload_file`` and ``download_file``
methods. API keys stay on the host because the model client runs in the
Harbor process, not in the container.
"""

from __future__ import annotations

import shlex
import tempfile
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Protocol

from agent_forge.sandbox.base import ExecResult, Sandbox, SandboxConfig, SandboxState

if TYPE_CHECKING:
    from collections.abc import Mapping

WORKSPACE_PATH = "/workspace"
_TIMEOUT_EXIT_CODE = 124


class HarborEnvironmentLike(Protocol):
    """Subset of ``harbor.environments.base.BaseEnvironment`` the sandbox needs."""

    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_sec: int | None = None,
        user: str | int | None = None,
    ) -> Any:
        """Run *command* in the task container and return stdout, stderr and return_code."""
        ...

    async def upload_file(self, source_path: Path | str, target_path: str) -> Any:
        """Copy a host file into the task container."""
        ...

    async def download_file(self, source_path: str, target_path: Path | str) -> Any:
        """Copy a task container file to the host."""
        ...


class HarborEnvironmentSandbox(Sandbox):
    """Run Agent Forge tools inside a Harbor task environment.

    Agent Forge tools address files under ``/workspace``. On :meth:`start` the
    sandbox links ``/workspace`` to the task working directory (the container's
    default directory unless *workdir* is given), so file tools and shell
    commands act on the files the Harbor verifier grades.

    Args:
        environment: A started Harbor environment.
        workdir: Task working directory in the container. Discovered with
            ``pwd`` when omitted.
        env: Extra environment variables for every command. Never put API keys here.
    """

    def __init__(
        self,
        environment: HarborEnvironmentLike,
        *,
        workdir: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._env = environment
        self._workdir = workdir
        self._exec_env = dict(env) if env else None
        self._state = SandboxState.IDLE
        self._timeout_cap = 300

    @property
    def workdir(self) -> str | None:
        """Task working directory that ``/workspace`` points to, once started."""
        return self._workdir

    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        """Link ``/workspace`` to the task working directory.

        Args:
            repo_path: Ignored. The repository already lives in the task container.
            config: Optional config; only ``timeout_seconds`` is used, as a cap.
        """
        del repo_path
        if config is not None:
            self._timeout_cap = config.timeout_seconds
        if self._workdir is None:
            res = await self._env.exec("pwd", timeout_sec=30)
            self._workdir = (getattr(res, "stdout", "") or "").strip() or "/"
        workdir = self._workdir
        if workdir.rstrip("/") != WORKSPACE_PATH:
            quoted = shlex.quote(workdir)
            link = (
                f"if [ ! -e {WORKSPACE_PATH} ]; then ln -s {quoted} {WORKSPACE_PATH}; fi && "
                f'[ "$(cd {WORKSPACE_PATH} && pwd -P)" = "$(cd {quoted} && pwd -P)" ]'
            )
            res = await self._env.exec(link, timeout_sec=30)
            if int(getattr(res, "return_code", 1)) != 0:
                stderr = getattr(res, "stderr", "") or ""
                msg = (
                    f"Could not map {WORKSPACE_PATH} to {workdir}: the path exists and points "
                    f"elsewhere, or the link failed. {stderr.strip()}"
                )
                raise RuntimeError(msg)
        self._state = SandboxState.RUNNING

    async def exec(self, command: str, *, timeout_seconds: int = 30) -> ExecResult:
        """Run *command* with ``/workspace`` as the working directory."""
        self._require_running()
        timeout = max(1, min(timeout_seconds, self._timeout_cap))
        try:
            res = await self._env.exec(
                command, cwd=WORKSPACE_PATH, env=self._exec_env, timeout_sec=timeout
            )
        except TimeoutError:
            return ExecResult(
                exit_code=_TIMEOUT_EXIT_CODE,
                stdout="",
                stderr=f"Command timed out after {timeout}s",
            )
        return ExecResult(
            exit_code=int(getattr(res, "return_code", 1)),
            stdout=getattr(res, "stdout", "") or "",
            stderr=getattr(res, "stderr", "") or "",
        )

    async def read_file(self, path: str) -> str:
        """Read *path* from the task container."""
        self._require_running()
        probe = await self._env.exec(f"test -f {shlex.quote(path)}", timeout_sec=30)
        if int(getattr(probe, "return_code", 1)) != 0:
            raise FileNotFoundError(path)
        with tempfile.TemporaryDirectory(prefix="af-harbor-read-") as tmp:
            local = Path(tmp) / "file"
            await self._env.download_file(path, local)
            return local.read_text(encoding="utf-8", errors="replace")

    async def write_file(self, path: str, content: str) -> None:
        """Write *content* to *path* in the task container, creating parents."""
        self._require_running()
        parent = str(PurePosixPath(path).parent)
        await self._env.exec(f"mkdir -p {shlex.quote(parent)}", timeout_sec=30)
        with tempfile.TemporaryDirectory(prefix="af-harbor-write-") as tmp:
            local = Path(tmp) / "file"
            local.write_text(content, encoding="utf-8")
            await self._env.upload_file(local, path)

    async def stop(self) -> None:
        """Mark the sandbox stopped. Harbor stops and deletes the container."""
        self._state = SandboxState.STOPPED

    async def is_alive(self) -> bool:
        """Return whether :meth:`start` ran and :meth:`stop` has not."""
        return self._state == SandboxState.RUNNING

    def _require_running(self) -> None:
        if self._state != SandboxState.RUNNING:
            msg = "HarborEnvironmentSandbox is not started"
            raise RuntimeError(msg)


__all__ = ["WORKSPACE_PATH", "HarborEnvironmentLike", "HarborEnvironmentSandbox"]
