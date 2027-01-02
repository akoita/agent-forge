"""`agent-forge sandbox-image`: get the Docker image sandboxes run in."""

from __future__ import annotations

import asyncio
import sys

import click
from rich.markup import escape

from agent_forge.cli._console import console, err_console
from agent_forge.config import load_config


@click.command("sandbox-image")
def sandbox_image() -> None:
    """Download, or else build, the Docker image that sandboxes run in."""
    from agent_forge.sandbox.image_build import SandboxImageBuilder, bundled_dockerfile
    from agent_forge.sandbox.toolchain import resolve_sandbox_image

    cfg = load_config().sandbox
    image, _ = resolve_sandbox_image(cfg.image, toolchain=cfg.toolchain, repo_path=".")
    if bundled_dockerfile(image) is None:
        err_console.print(
            f"[red]{escape(image)} is your own image.[/red] Build or pull it with Docker."
        )
        sys.exit(1)
    builder = SandboxImageBuilder(registry=cfg.image_registry, signature_policy=cfg.image_signature)
    current = builder.status(image)
    if current["present"] and not current["stale"]:
        console.print(f"{escape(image)} is ready.")
        return

    console.print(f"Getting {escape(image)}. This can take several minutes.")
    result = asyncio.run(builder.get(image))
    if result["state"] != "done":
        err_console.print(f"[red]Could not get {escape(image)}:[/red] {escape(result['error'])}")
        sys.exit(1)
    how = "Downloaded" if result["source"] == "pull" else "Built"
    console.print(f"{how} {escape(image)}. It is ready.")
