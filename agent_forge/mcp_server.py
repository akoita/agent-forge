"""``agent-forge mcp serve``: verified runs as MCP tools (#290, ADR-045).

Other agents and IDEs call four tools: start a verified run on a repository
and revision, poll its status, fetch the verified patch and report, and cancel
it. Runs use the same runner, budgets and approval policy as ``agent-forge
run``, through the public :class:`agent_forge.Agent`. A run returns a handle at
once and is polled, because runs outlast a tool call.

The protocol side is the official MCP Python SDK (``mcp`` extra), which serves
revision ``2026-07-28`` and answers older clients' ``initialize``.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.agent.check_integrity import normalize_protected_paths

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_forge.sdk import Agent, RunResult

_FINAL_STATES = frozenset({"completed", "verification_failed", "failed", "timeout", "cancelled"})
_MAX_PATCH_CHARS = 200_000


class ServeError(ValueError):
    """A tool call the server refuses; the message is shown to the caller."""


@dataclass
class _Run:
    handle: str
    repo: str
    task: str
    revision: str
    started_at: float
    job: asyncio.Task[RunResult] | None = None
    result: RunResult | None = None
    error: str = ""
    cancelled: bool = False
    finished_at: float = 0.0


class RunRegistry:
    """Runs started through the server, with a cap on how many run at once."""

    def __init__(
        self,
        agent_factory: Callable[[dict[str, Any]], Agent],
        *,
        allowed_roots: list[Path],
        max_concurrent: int = 2,
    ) -> None:
        self._agent_factory = agent_factory
        self._roots = [root.resolve() for root in allowed_roots]
        self._slots = asyncio.Semaphore(max_concurrent)
        self._max_concurrent = max_concurrent
        self._runs: dict[str, _Run] = {}

    def _check_repo(self, repo: str) -> Path:
        path = Path(repo).expanduser().resolve()
        if not any(path == root or root in path.parents for root in self._roots):
            allowed = ", ".join(str(r) for r in self._roots)
            msg = f"{path} is outside the folders this server may use ({allowed})"
            raise ServeError(msg)
        if not (path / ".git").exists():
            msg = f"{path} is not a Git repository"
            raise ServeError(msg)
        return path

    def _get(self, run_id: str) -> _Run:
        run = self._runs.get(run_id)
        if run is None:
            msg = f"no run with id {run_id!r}"
            raise ServeError(msg)
        return run

    def start(
        self,
        *,
        repo: str,
        task: str,
        verify_command: str,
        revision: str = "",
        max_cost_usd: float | None = None,
        protected_paths: list[str] | None = None,
    ) -> dict[str, Any]:
        """Validate the request and start the run in the background."""
        if not task.strip():
            raise ServeError("task must not be empty")
        if not verify_command.strip():
            raise ServeError("verify_command is required: this server only starts verified runs")
        if max_cost_usd is not None and max_cost_usd <= 0:
            raise ServeError("max_cost_usd must be positive")
        try:
            protected = normalize_protected_paths(protected_paths)
        except ValueError as exc:
            raise ServeError(str(exc)) from exc
        path = self._check_repo(repo)
        handle = uuid.uuid4().hex
        run = _Run(
            handle=handle, repo=str(path), task=task, revision=revision, started_at=time.time()
        )
        options: dict[str, Any] = {}
        if max_cost_usd is not None:
            options["max_cost_usd"] = max_cost_usd
        agent = self._agent_factory(options)
        run.job = asyncio.create_task(
            self._execute(run, agent, verify_command, protected), name=f"mcp-serve-{handle}"
        )
        self._runs[handle] = run
        return {"run_id": handle, "status": "queued" if self._slots.locked() else "running"}

    async def _execute(
        self, run: _Run, agent: Agent, verify_command: str, protected_paths: list[str]
    ) -> RunResult:
        async with self._slots:
            try:
                result = await agent.run(
                    run.task,
                    repo=run.repo,
                    verify_command=verify_command,
                    base_revision=run.revision or None,
                    protected_paths=protected_paths,
                )
            except asyncio.CancelledError:
                run.cancelled = True
                run.finished_at = time.time()
                raise
            except Exception as exc:
                run.error = f"{type(exc).__name__}: {exc}"
                run.finished_at = time.time()
                raise
            run.result = result
            run.finished_at = time.time()
            return result

    def status(self, run_id: str) -> dict[str, Any]:
        """Where the run is now."""
        run = self._get(run_id)
        if run.cancelled:
            state = "cancelled"
        elif run.result is not None:
            state = run.result.state
        elif run.error:
            state = "failed"
        else:
            state = "running"
        end = run.finished_at or time.time()
        out: dict[str, Any] = {
            "run_id": run.handle,
            "state": state,
            "done": state in _FINAL_STATES,
            "repo": run.repo,
            "revision": run.revision or "HEAD",
            "elapsed_seconds": round(end - run.started_at, 1),
        }
        if run.result is not None:
            out.update(
                verified=run.result.verified,
                iterations=run.result.iterations,
                total_tokens=run.result.total_tokens,
                agent_run_id=run.result.run_id,
            )
        if run.error:
            out["error"] = run.error
        return out

    def result(self, run_id: str) -> dict[str, Any]:
        """The verified patch and report of a finished run."""
        run = self._get(run_id)
        status = self.status(run_id)
        if not status["done"]:
            msg = f"run {run_id} is still {status['state']}; poll get_run_status until done"
            raise ServeError(msg)
        if run.result is None:
            return {**status, "verified": False, "patch": "", "report": {}}
        verification = run.result.run.verification
        report: dict[str, Any] = {}
        if verification is not None:
            report = {k: v for k, v in asdict(verification).items() if k != "patch"}
            report["passed"] = verification.passed
        patch = run.result.patch
        truncated = len(patch) > _MAX_PATCH_CHARS
        return {
            **status,
            "verified": run.result.verified,
            "patch": patch[:_MAX_PATCH_CHARS],
            "patch_truncated": truncated,
            "message": run.result.message,
            "error": run.result.error,
            "report": report,
        }

    def cancel(self, run_id: str) -> dict[str, Any]:
        """Stop a running run; a finished one is left as it is."""
        run = self._get(run_id)
        if run.job is not None and not run.job.done():
            run.job.cancel()
            run.cancelled = True
            run.finished_at = time.time()
        return self.status(run_id)

    async def shutdown(self) -> None:
        """Cancel every unfinished run."""
        jobs = [r.job for r in self._runs.values() if r.job is not None and not r.job.done()]
        for job in jobs:
            job.cancel()
        for job in jobs:
            with contextlib.suppress(BaseException):
                await job


def build_server(registry: RunRegistry) -> Any:
    """The MCP server with the four run tools.

    Raises:
        ImportError: The ``mcp`` extra is not installed.
    """
    try:
        from mcp.server.mcpserver import MCPServer
    except ImportError as exc:  # pragma: no cover - depends on the environment
        msg = "agent-forge mcp serve needs the extra: pip install 'agent-forge[mcp]'"
        raise ImportError(msg) from exc

    server = MCPServer(
        "agent-forge",
        instructions=(
            "Runs coding tasks in an isolated sandbox and verifies the result with a command "
            "you choose. Call start_verified_run, poll get_run_status until done is true, "
            "then call get_run_result for the patch."
        ),
    )

    @server.tool()
    async def start_verified_run(
        repo: str,
        task: str,
        verify_command: str,
        revision: str = "",
        max_cost_usd: float | None = None,
        protected_paths: list[str] | None = None,
    ) -> dict[str, Any]:
        """Start a coding task on a Git repository and verify it with a command.

        The agent works on a copy at `revision` (default HEAD); your repository
        is not modified. Returns a run_id to poll with get_run_status.

        Args:
            repo: Absolute path of the Git repository on the server's machine.
            task: What to change, in plain language.
            verify_command: Shell command that must pass on a clean checkout with the patch.
            revision: Commit, branch or tag to start from.
            max_cost_usd: Spend cap for this run, at most the server's own cap.
            protected_paths: Files, folders or globs the check relies on, such as "tests". If the
                agent changes one, the run fails with check_tampered and the report lists it.
        """
        return registry.start(
            repo=repo,
            task=task,
            verify_command=verify_command,
            revision=revision,
            max_cost_usd=max_cost_usd,
            protected_paths=protected_paths,
        )

    @server.tool()
    async def get_run_status(run_id: str) -> dict[str, Any]:
        """State of a run started with start_verified_run; `done` is true once it ended."""
        return registry.status(run_id)

    @server.tool()
    async def get_run_result(run_id: str) -> dict[str, Any]:
        """Verified patch, verification report and final message of a finished run."""
        return registry.result(run_id)

    @server.tool()
    async def cancel_run(run_id: str) -> dict[str, Any]:
        """Stop a running run."""
        return registry.cancel(run_id)

    return server


def bearer_guard(app: Any, token: str) -> Any:
    """ASGI wrapper that answers 401 unless ``Authorization: Bearer <token>`` matches."""
    expected = f"Bearer {token}".encode()

    async def guarded(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            supplied = dict(scope.get("headers") or []).get(b"authorization", b"")
            if not secrets.compare_digest(supplied, expected):
                await send(
                    {
                        "type": "http.response.start",
                        "status": 401,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"www-authenticate", b'Bearer realm="agent-forge"'),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": b'{"error":"unauthorized"}'})
                return
        await app(scope, receive, send)

    return guarded


def is_loopback(host: str) -> bool:
    """Whether *host* only accepts connections from this machine."""
    return host in {"127.0.0.1", "::1", "localhost"}


__all__ = ["RunRegistry", "ServeError", "bearer_guard", "build_server", "is_loopback"]
