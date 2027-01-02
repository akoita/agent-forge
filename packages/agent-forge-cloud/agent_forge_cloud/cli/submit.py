"""`agent-forge submit`: run a coding task on an Agent Forge server."""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import click
from rich.markup import escape

from agent_forge.cli._console import console, err_console

if TYPE_CHECKING:
    from agent_forge_cloud.service.submission import SubmittedTask

DEFAULT_SERVER = "http://127.0.0.1:8000"
SERVER_ENV = "AGENT_FORGE_SERVER"
KEY_ENV = "AGENT_FORGE_LOCAL_CLIENT_KEY"


@click.command()
@click.option("--task", required=True, help="What the agent must do.")
@click.option("--verify-command", required=True, help="Command that must pass on the result.")
@click.option(
    "--repo",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=Path(),
    show_default="current folder",
    help="Git repository to work on. Its last commit is sent.",
)
@click.option("--server", default=None, help=f"Server address (env: {SERVER_ENV}).")
@click.option(
    "--api-key-env",
    default=KEY_ENV,
    show_default=True,
    help="Environment variable that holds your client key.",
)
@click.option("--profile", default="thorough", show_default=True, help="Agent profile.")
@click.option("--apply", "apply_patch", is_flag=True, help="Apply the verified patch to --repo.")
@click.option(
    "--output",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Where to save the patch. Default: <run id>.patch in the current folder.",
)
def submit(
    task: str,
    verify_command: str,
    repo: Path,
    server: str | None,
    api_key_env: str,
    profile: str,
    apply_patch: bool,
    output: Path | None,
) -> None:
    """Run a coding task on an Agent Forge server and bring the patch back."""
    import httpx

    from agent_forge_cloud.service.client import HostedServiceClient, HostedServiceClientError
    from agent_forge_cloud.service.submission import (
        SubmissionError,
        apply_to,
        has_uncommitted_changes,
        pack_last_commit,
        run_coding_task,
    )

    address = (server or os.environ.get(SERVER_ENV) or DEFAULT_SERVER).rstrip("/")

    async def _run() -> SubmittedTask:
        archive = pack_last_commit(repo)
        if has_uncommitted_changes(repo):
            err_console.print(
                "[yellow]Your uncommitted changes are not sent:[/yellow] only the last commit is."
            )
        async with httpx.AsyncClient(base_url=address, timeout=60) as http:
            client = HostedServiceClient(
                base_url=address, api_key=os.environ.get(api_key_env, ""), http_client=http
            )
            return await run_coding_task(
                client,
                archive=archive,
                instruction=task,
                verify_command=verify_command,
                profile=profile,
                request_id=uuid.uuid4().hex,
                on_status=lambda run_id, status: err_console.print(f"{run_id}: {status}"),
            )

    try:
        result = asyncio.run(_run())
        patch_file = output or Path(f"{result.run_id}.patch")
        patch_file.write_bytes(result.patch)
        console.print(escape(result.summary), soft_wrap=True)
        console.print(f"Changed: {escape(', '.join(result.files) or 'nothing')}")
        console.print(f"Patch: {escape(str(patch_file))}", soft_wrap=True)
        if apply_patch and result.patch:
            apply_to(repo, result.patch)
            console.print("Applied to your files. Nothing is committed.")
    except HostedServiceClientError as exc:
        hint = f". Set {api_key_env} to your client key." if exc.status_code == 401 else ""
        err_console.print(
            f"[red]The server refused or failed the run:[/red] {escape(str(exc))}{hint}",
            soft_wrap=True,
        )
        sys.exit(1)
    except httpx.HTTPError as exc:
        detail = str(exc) or type(exc).__name__
        err_console.print(
            f"[red]Cannot reach {escape(address)}:[/red] {escape(detail)}", soft_wrap=True
        )
        sys.exit(1)
    except (SubmissionError, OSError, ValueError) as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}", soft_wrap=True)
        sys.exit(1)
