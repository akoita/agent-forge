"""Run a ``system.yaml`` for real on this machine (#575).

:func:`run_system` with ``live=True`` runs every agent of a system with
:class:`~agent_forge_cloud.service.system_executor.SystemRunExecutor`, the same
executor the control plane uses for ``deploy run --live``. The run works on a
scratch copy of the repository, so the repository is not modified unless
``apply=True`` writes the verified patch back.

Provider keys follow the control plane's rules: a local
:class:`~agent_forge_cloud.service.secrets_broker.HostSecretBroker` leases only
the secrets each agent declares, from this process's environment. An agent
without a declared secret for its provider fails before any model call, and
keys never enter a sandbox. Without ``live``, the run is the stub simulation.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.host_git import git_argv
from agent_forge.host_programs import program_path, sandbox_can_write
from agent_forge_cloud.systems.simulator import SIMULATION_NOTICE, simulate_system

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_forge.config import ForgeConfig
    from agent_forge.sandbox.base import Sandbox, SandboxConfig
    from agent_forge.tools.base import ToolRegistry
    from agent_forge_cloud.service.system_executor import ProviderFactory
    from agent_forge_cloud.systems.schema import MultiAgentSystemSpec

__all__ = ["LocalRunError", "apply_patch", "run_system"]

_LOCAL_TENANT = "local"


class LocalRunError(RuntimeError):
    """The system could not run locally (a missing key, a patch that does not apply)."""


def _run_git(cwd: Path, *args: str, stdin: bytes | None = None) -> bytes:
    sandbox_can_write(cwd)
    proc = subprocess.run(  # noqa: S603
        git_argv(*args, cwd=cwd),
        cwd=cwd,
        input=stdin,
        capture_output=True,
        check=False,
        timeout=120,
    )
    if proc.returncode != 0:
        msg = f"git {' '.join(args)} failed: {proc.stderr.decode(errors='replace').strip()}"
        raise LocalRunError(msg)
    return proc.stdout


def seed_workspace(repo: Path, workspace: Path) -> None:
    """Copy *repo* into *workspace*: its committed files when it is a Git repo.

    Uncommitted changes are left out, so the run starts from ``HEAD`` and its
    patch applies to it.
    """
    workspace.mkdir(parents=True, exist_ok=True)
    if (repo / ".git").exists():
        archive = _run_git(repo, "archive", "--format=tar", "HEAD")
        subprocess.run(  # noqa: S603
            [program_path("tar"), "-x", "-C", str(workspace)],
            input=archive,
            check=True,
            capture_output=True,
            timeout=120,
        )
        return
    shutil.copytree(repo, workspace, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git"))


def _record(spec: MultiAgentSystemSpec, goal: str, workspace: Path, execution_id: str) -> Any:
    from agent_forge_cloud.service.control_plane_store import SystemExecutionRecord

    now = datetime.now(UTC)
    return SystemExecutionRecord(
        execution_id=execution_id,
        tenant_id=_LOCAL_TENANT,
        system_name=spec.metadata.name,
        revision_id="local",
        revision_number=0,
        track="local",
        goal=goal,
        idempotency_key=None,
        request_fingerprint="",
        workspace_dir=workspace,
        status="running",
        dispatch_state="running",
        attempt=1,
        lease_owner=None,
        lease_token=None,
        lease_expires_at=None,
        estimated_tokens=spec.budgets.max_total_tokens,
        estimated_cost_usd=spec.budgets.max_total_cost_usd or 0.0,
        dry_run=False,
        result_json=None,
        error_json=None,
        created_by="local",
        created_at=now,
        started_at=now,
        completed_at=None,
    )


async def run_system(
    spec: MultiAgentSystemSpec,
    *,
    goal: str,
    repo: str | Path = ".",
    live: bool = False,
    apply: bool = False,
    config: ForgeConfig | None = None,
    provider_factory: ProviderFactory | None = None,
    sandbox_factory: Callable[[SandboxConfig], Sandbox] | None = None,
    tools_factory: Callable[[], ToolRegistry] | None = None,
    keep_workspace: bool = False,
) -> dict[str, Any]:
    """Run *spec* on *goal* against *repo* and return the run report.

    Args:
        spec: A validated system.
        goal: The input passed to the system.
        repo: The project folder (a Git repository or a plain folder).
        live: Run real agents. ``False`` runs the stub simulation.
        apply: After a live run whose contract passed, apply the merged patch
            to *repo*.
        config: Agent Forge settings; defaults to :func:`load_config`.
        provider_factory: ``(provider, key, model) -> LLMProvider``, for tests.
        sandbox_factory: Builds sandboxes for workers and checks, for tests.
        tools_factory: The built-in tool registry agents choose from.
        keep_workspace: Keep the scratch workspace; its path is in the report.

    Returns:
        The executor's report: ``outcome``, ``contract_passed``, ``steps``,
        ``patch``, ``usage``... plus ``workspace`` and ``applied``.

    Raises:
        LocalRunError: A declared secret is missing, or the patch does not apply.
    """
    repo_path = Path(repo).expanduser().resolve()
    if not live:
        report = (
            await simulate_system(spec, goal=goal, repo_path=repo_path, dry_run=True)
        ).to_dict()
        report["notice"] = SIMULATION_NOTICE
        return report

    from agent_forge_cloud.service.secrets_broker import (
        HostSecretBroker,
        SecretLeaseError,
        SecretPolicyError,
    )
    from agent_forge_cloud.service.system_executor import SystemRunExecutor

    execution_id = f"local-{uuid.uuid4().hex[:12]}"
    root = Path(tempfile.mkdtemp(prefix="agent-forge-system-"))
    workspace = root / "workspace"
    broker = HostSecretBroker()
    try:
        await _to_thread(seed_workspace, repo_path, workspace)
        try:
            leases = broker.issue_execution_leases(
                spec, tenant_id=_LOCAL_TENANT, execution_id=execution_id, ttl_seconds=3600.0
            )
        except (SecretLeaseError, SecretPolicyError) as exc:
            raise LocalRunError(str(exc)) from exc
        executor = SystemRunExecutor(
            broker=broker,
            config=config,
            provider_factory=provider_factory,
            sandbox_factory=sandbox_factory,
            tools_factory=tools_factory,
        )
        rec = _record(spec, goal, workspace, execution_id)
        try:
            report = await executor(rec, spec, workspace, leases, {})
        except Exception as exc:
            from agent_forge_cloud.service.system_executor import SystemExecutionError

            if isinstance(exc, SystemExecutionError):
                raise LocalRunError(str(exc)) from exc
            raise
        report["workspace"] = str(workspace) if keep_workspace else ""
        report["applied"] = False
        if apply and report.get("contract_passed") and report.get("patch"):
            await _to_thread(apply_patch, repo_path, str(report["patch"]))
            report["applied"] = True
        return report
    finally:
        broker.revoke_execution_leases(execution_id)
        if not keep_workspace:
            shutil.rmtree(root, ignore_errors=True)


def apply_patch(repo: Path, patch: str) -> None:
    """Apply *patch* to *repo*'s working tree, refusing if it does not apply cleanly.

    Raises:
        LocalRunError: *repo* is not a Git repository or the patch does not apply.
    """
    if not (repo / ".git").exists():
        msg = f"--apply needs a Git repository: {repo} is not one"
        raise LocalRunError(msg)
    data = patch if patch.endswith("\n") else patch + "\n"
    _run_git(repo, "apply", "--check", "-", stdin=data.encode())
    _run_git(repo, "apply", "-", stdin=data.encode())


async def _to_thread(fn: Callable[..., Any], *args: Any) -> Any:
    import asyncio

    return await asyncio.to_thread(fn, *args)
