"""`agent-forge deploy`: control-plane deployments."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click
from rich.table import Table

if TYPE_CHECKING:
    from typing import Literal

from agent_forge.cli._console import console, err_console
from agent_forge_cloud.cli.system import _load_system_or_exit

# ---------------------------------------------------------------------------
# deploy
# ---------------------------------------------------------------------------


def _resolve_control_plane_connection(
    url: str | None,
    api_key: str | None,
) -> tuple[str, str]:
    resolved_url = (
        url or os.environ.get("AGENT_FORGE_CONTROL_PLANE_URL") or "http://127.0.0.1:8000"
    ).rstrip("/")
    resolved_key = api_key if api_key is not None else os.environ.get("AGENT_FORGE_API_KEY", "")
    return resolved_url, resolved_key


def _execute_control_plane_call(coro: Any) -> Any:
    import httpx

    from agent_forge_cloud.service.client import HostedServiceClientError

    try:
        return asyncio.run(coro)
    except HostedServiceClientError as exc:
        code_prefix = f"[{exc.code}] " if exc.code else ""
        err_console.print(f"[red]Control plane error ({exc.status_code}):[/red] {code_prefix}{exc}")
        sys.exit(1)
    except (httpx.HTTPError, OSError, TimeoutError, ValueError, RuntimeError) as exc:
        err_console.print(f"[red]Control plane request failed:[/red] {exc}")
        sys.exit(1)


@click.group("deploy")
def deploy_group() -> None:
    """Deploy, promote, roll back, and run systems on the managed control plane."""


@deploy_group.command("apply")
@click.argument("spec_path", type=click.Path(dir_okay=False, path_type=Path))
@click.option("--url", default=None, help="Control-plane URL (env: AGENT_FORGE_CONTROL_PLANE_URL).")
@click.option("--api-key", default=None, help="API key (env: AGENT_FORGE_API_KEY).")
@click.option("--tenant", default=None, help="Tenant header for local auth-disabled dev servers.")
@click.option(
    "--strategy",
    default="replace",
    type=click.Choice(["replace", "canary"], case_sensitive=False),
)
@click.option("--canary-weight", default=10, type=int, help="Canary traffic percentage (1-99).")
@click.option("--notes", default="", help="Optional revision notes.")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def deploy_apply(
    spec_path: Path,
    url: str | None,
    api_key: str | None,
    tenant: str | None,
    strategy: str,
    canary_weight: int,
    notes: str,
    output_format: str,
) -> None:
    """Validate SPEC_PATH locally and deploy a versioned revision to the control plane."""
    from agent_forge_cloud.service.client import ControlPlaneClient
    from agent_forge_cloud.service.control_plane_models import SystemDeployRequest
    from agent_forge_cloud.systems.validator import validate_system

    spec = _load_system_or_exit(spec_path)
    report = validate_system(spec)
    if not report.valid:
        for issue in report.errors:
            err_console.print(f"[red][{issue.code}][/red] {issue.path}: {issue.message}")
        sys.exit(1)

    base_url, key = _resolve_control_plane_connection(url, api_key)
    raw_yaml = spec_path.read_text(encoding="utf-8")
    norm_strategy: Literal["replace", "canary"] = (
        "canary" if strategy.lower() == "canary" else "replace"
    )

    async def _run() -> Any:
        client = ControlPlaneClient(base_url=base_url, api_key=key, tenant_id=tenant)
        try:
            return await client.deploy_system(
                SystemDeployRequest(
                    spec_yaml=raw_yaml,
                    strategy=norm_strategy,
                    canary_weight=canary_weight,
                    notes=notes,
                )
            )
        finally:
            await client.aclose()

    dep = _execute_control_plane_call(_run())
    if output_format.lower() == "json":
        click.echo(json.dumps(dep.model_dump(mode="json"), indent=2))
        return
    canary_info = (
        f" | canary=rev {dep.canary_revision.revision_number} ({dep.canary_weight}%)"
        if dep.canary_revision is not None
        else ""
    )
    console.print(
        f"[green]Deployed[/green] {dep.system_name} (tenant={dep.tenant_id}): "
        f"stable=rev {dep.stable_revision.revision_number}{canary_info}"
    )


@deploy_group.command("list")
@click.option("--url", default=None, help="Control-plane URL (env: AGENT_FORGE_CONTROL_PLANE_URL).")
@click.option("--api-key", default=None, help="API key (env: AGENT_FORGE_API_KEY).")
@click.option("--tenant", default=None, help="Tenant header for local auth-disabled dev servers.")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def deploy_list(
    url: str | None,
    api_key: str | None,
    tenant: str | None,
    output_format: str,
) -> None:
    """List systems registered for the authenticated tenant."""
    from agent_forge_cloud.service.client import ControlPlaneClient

    base_url, key = _resolve_control_plane_connection(url, api_key)

    async def _run() -> Any:
        client = ControlPlaneClient(base_url=base_url, api_key=key, tenant_id=tenant)
        try:
            return await client.list_systems()
        finally:
            await client.aclose()

    result = _execute_control_plane_call(_run())
    if output_format.lower() == "json":
        click.echo(json.dumps(result.model_dump(mode="json"), indent=2))
        return
    table = Table(title=f"Deployed Systems ({result.tenant_id})")
    table.add_column("System")
    table.add_column("Stable Rev", justify="right")
    table.add_column("Canary")
    table.add_column("Updated By")
    for dep in result.systems:
        canary_col = (
            f"rev {dep.canary_revision.revision_number} ({dep.canary_weight}%)"
            if dep.canary_revision is not None
            else "-"
        )
        table.add_row(
            dep.system_name,
            str(dep.stable_revision.revision_number),
            canary_col,
            dep.updated_by,
        )
    console.print(table)


@deploy_group.command("status")
@click.argument("system_name")
@click.option("--url", default=None, help="Control-plane URL (env: AGENT_FORGE_CONTROL_PLANE_URL).")
@click.option("--api-key", default=None, help="API key (env: AGENT_FORGE_API_KEY).")
@click.option("--tenant", default=None, help="Tenant header for local auth-disabled dev servers.")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def deploy_status(
    system_name: str,
    url: str | None,
    api_key: str | None,
    tenant: str | None,
    output_format: str,
) -> None:
    """Inspect active revisions for SYSTEM_NAME on the control plane."""
    from agent_forge_cloud.service.client import ControlPlaneClient

    base_url, key = _resolve_control_plane_connection(url, api_key)

    async def _run() -> Any:
        client = ControlPlaneClient(base_url=base_url, api_key=key, tenant_id=tenant)
        try:
            return await client.get_system(system_name)
        finally:
            await client.aclose()

    dep = _execute_control_plane_call(_run())
    if output_format.lower() == "json":
        click.echo(json.dumps(dep.model_dump(mode="json"), indent=2))
        return
    console.print(
        f"[bold]{dep.system_name}[/bold] (tenant={dep.tenant_id}) — "
        f"stable=rev {dep.stable_revision.revision_number}"
    )


@deploy_group.command("promote")
@click.argument("system_name")
@click.option("--url", default=None, help="Control-plane URL (env: AGENT_FORGE_CONTROL_PLANE_URL).")
@click.option("--api-key", default=None, help="API key (env: AGENT_FORGE_API_KEY).")
@click.option("--tenant", default=None, help="Tenant header for local auth-disabled dev servers.")
@click.option("--notes", default="", help="Optional promotion notes.")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def deploy_promote(
    system_name: str,
    url: str | None,
    api_key: str | None,
    tenant: str | None,
    notes: str,
    output_format: str,
) -> None:
    """Promote active canary revision of SYSTEM_NAME to stable."""
    from agent_forge_cloud.service.client import ControlPlaneClient

    base_url, key = _resolve_control_plane_connection(url, api_key)

    async def _run() -> Any:
        client = ControlPlaneClient(base_url=base_url, api_key=key, tenant_id=tenant)
        try:
            return await client.promote_system(system_name, notes=notes)
        finally:
            await client.aclose()

    dep = _execute_control_plane_call(_run())
    if output_format.lower() == "json":
        click.echo(json.dumps(dep.model_dump(mode="json"), indent=2))
        return
    console.print(
        f"[green]Promoted[/green] {dep.system_name} to stable "
        f"rev {dep.stable_revision.revision_number}"
    )


@deploy_group.command("rollback")
@click.argument("system_name")
@click.option("--revision", default=None, type=int, help="Explicit target revision number.")
@click.option("--url", default=None, help="Control-plane URL (env: AGENT_FORGE_CONTROL_PLANE_URL).")
@click.option("--api-key", default=None, help="API key (env: AGENT_FORGE_API_KEY).")
@click.option("--tenant", default=None, help="Tenant header for local auth-disabled dev servers.")
@click.option("--notes", default="", help="Optional rollback reason.")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def deploy_rollback(
    system_name: str,
    revision: int | None,
    url: str | None,
    api_key: str | None,
    tenant: str | None,
    notes: str,
    output_format: str,
) -> None:
    """Roll back SYSTEM_NAME to its previous or specified revision."""
    from agent_forge_cloud.service.client import ControlPlaneClient

    base_url, key = _resolve_control_plane_connection(url, api_key)

    async def _run() -> Any:
        client = ControlPlaneClient(base_url=base_url, api_key=key, tenant_id=tenant)
        try:
            return await client.rollback_system(system_name, target_revision=revision, notes=notes)
        finally:
            await client.aclose()

    dep = _execute_control_plane_call(_run())
    if output_format.lower() == "json":
        click.echo(json.dumps(dep.model_dump(mode="json"), indent=2))
        return
    console.print(
        f"[yellow]Rolled back[/yellow] {dep.system_name} to stable "
        f"rev {dep.stable_revision.revision_number}"
    )


@deploy_group.command("run")
@click.argument("system_name")
@click.option("--goal", required=True, help="Goal prompt dispatched to the deployed system.")
@click.option("--idempotency-key", default=None, help="Optional idempotency key.")
@click.option(
    "--track",
    default=None,
    type=click.Choice(["stable", "canary"], case_sensitive=False),
)
@click.option("--dry-run/--live", default=True, help="Execute safely in simulation mode.")
@click.option("--wait/--no-wait", default=False, help="Poll until execution completes.")
@click.option("--url", default=None, help="Control-plane URL (env: AGENT_FORGE_CONTROL_PLANE_URL).")
@click.option("--api-key", default=None, help="API key (env: AGENT_FORGE_API_KEY).")
@click.option("--tenant", default=None, help="Tenant header for local auth-disabled dev servers.")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def deploy_run(
    system_name: str,
    goal: str,
    idempotency_key: str | None,
    track: str | None,
    dry_run: bool,
    wait: bool,
    url: str | None,
    api_key: str | None,
    tenant: str | None,
    output_format: str,
) -> None:
    """Dispatch a durable goal execution against SYSTEM_NAME on the control plane."""
    from agent_forge_cloud.service.client import ControlPlaneClient
    from agent_forge_cloud.service.control_plane_models import SystemDispatchRequest

    base_url, key = _resolve_control_plane_connection(url, api_key)
    norm_track: Literal["stable", "canary"] | None = None
    if track is not None:
        norm_track = "canary" if track.lower() == "canary" else "stable"

    async def _run() -> Any:
        client = ControlPlaneClient(base_url=base_url, api_key=key, tenant_id=tenant)
        try:
            exe = await client.dispatch_execution(
                system_name,
                SystemDispatchRequest(
                    goal=goal,
                    track=norm_track,
                    dry_run=dry_run,
                    idempotency_key=idempotency_key,
                ),
                idempotency_key=idempotency_key,
            )
            if wait:
                return await client.wait_for_execution(exe.execution_id)
            return exe
        finally:
            await client.aclose()

    exe = _execute_control_plane_call(_run())
    if output_format.lower() == "json":
        click.echo(json.dumps(exe.model_dump(mode="json"), indent=2))
        return
    outcome = f" outcome={exe.outcome}" if exe.outcome else ""
    console.print(
        f"[bold]{exe.execution_id}[/bold] {exe.system_name} rev {exe.revision_number} "
        f"({exe.track}) — status={exe.status}{outcome}"
    )
    if exe.simulated:
        from agent_forge_cloud.systems.simulator import SIMULATION_NOTICE

        err_console.print(f"[yellow]{SIMULATION_NOTICE}[/yellow]")
    elif exe.result is None:
        err_console.print(
            "[yellow]Result pending. A control plane without a configured executor runs "
            "the stub simulator and calls no model. Use --wait to see the outcome.[/yellow]"
        )
