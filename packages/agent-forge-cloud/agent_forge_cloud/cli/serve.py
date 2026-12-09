"""`agent-forge serve`: run the hosted FastAPI service."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import click

from agent_forge.cli._console import err_console
from agent_forge.config import load_config

# ---------------------------------------------------------------------------
# serve
# ---------------------------------------------------------------------------


@click.command()
@click.option("--host", default=None, help="Bind host override.")
@click.option("--port", default=None, type=int, help="Bind port override.")
@click.option(
    "--service-root",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Override the hosted service root directory.",
)
@click.option(
    "--persona",
    default=None,
    help="Agent profile to bind this instance to (multi-instance mode).",
)
@click.option(
    "--instance-id",
    default=None,
    help="Unique instance ID for workspace isolation (multi-instance mode).",
)
def serve(
    host: str | None,
    port: int | None,
    service_root: Path | None,
    persona: str | None,
    instance_id: str | None,
) -> None:
    """Run the hosted FastAPI service."""
    try:
        import uvicorn

        from agent_forge_cloud.service import create_app
    except ImportError:
        err_console.print(
            "[red]Hosted service dependencies missing.[/red] "
            "Install with: pip install 'agent-forge\\[service]' agent-forge-cloud"
        )
        sys.exit(1)

    cli_overrides: dict[str, Any] = {}
    if host is not None:
        cli_overrides["service.host"] = host
    if port is not None:
        cli_overrides["service.port"] = port
    if service_root is not None:
        cli_overrides["service.root_dir"] = str(service_root)

    cfg = load_config(cli_overrides=cli_overrides or None)

    try:
        app = create_app(
            service_root=Path(cfg.service.root_dir).expanduser(),
            config=cfg,
            instance_id=instance_id,
            persona=persona,
        )
    except (ImportError, RuntimeError) as exc:
        from rich.markup import escape

        err_console.print(f"[red]Hosted service unavailable:[/red] {escape(str(exc))}")
        sys.exit(1)

    uvicorn.run(app, host=cfg.service.host, port=cfg.service.port)
