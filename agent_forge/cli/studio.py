"""`agent-forge studio`: build and launch the Studio UI."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import click

from agent_forge.config import load_config
from agent_forge.shell_path import adopt_terminal_path

if TYPE_CHECKING:
    from rich.console import Console

from agent_forge.cli._console import console, err_console
from agent_forge.cli._extras import missing_extra_message
from agent_forge.cli.acp import _build_acp_server_factory
from agent_forge.cli.run_support import _build_cli_overrides

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_REPO_STUDIO_APP = Path(__file__).resolve().parents[2] / "apps" / "studio"

#: The built UI inside an installed wheel (``hatch_build.py`` puts it there).
_PACKAGED_STUDIO_DIST = Path(__file__).resolve().parents[1] / "studio_dist"


def _resolve_studio_dist_dir(explicit: Path | None) -> Path | None:
    if explicit is not None:
        resolved = explicit.expanduser().resolve()
        return resolved if (resolved / "index.html").is_file() else None
    for dist in (_REPO_STUDIO_APP / "dist", _PACKAGED_STUDIO_DIST):
        if (dist / "index.html").is_file():
            return dist
    return None


def _require_studio_ui(dist: Path | None) -> None:
    """Exit when an installed package has no UI to serve; every page would be a 404.

    A repo checkout may run without a built UI, for the Vite dev server.
    """
    if dist is not None or (_REPO_STUDIO_APP / "package.json").is_file():
        return
    err_console.print(
        "[red]This Agent Forge install has no Studio UI.[/red]\n"
        "Install a newer release wheel, which includes it, run Studio from a "
        "checkout, or pass --studio-dist with a built UI folder."
    )
    sys.exit(1)


_STUDIO_SOURCE_INPUTS = ("src", "index.html", "package.json", "package-lock.json")


def _studio_ui_is_stale(dist_dir: Path) -> bool:
    """Return True when the Studio source changed after ``dist_dir`` was built.

    Only a repo checkout has the source next to ``dist/``; a packaged UI is
    never reported stale. ``git pull`` gives changed files a new mtime, so a
    pull without ``npm run build`` shows up here.
    """
    app_root = dist_dir.parent
    built_at = (dist_dir / "index.html").stat().st_mtime
    for name in _STUDIO_SOURCE_INPUTS:
        source = app_root / name
        if not source.exists():
            continue
        paths = source.rglob("*") if source.is_dir() else (source,)
        for path in paths:
            if path.is_file() and path.stat().st_mtime > built_at:
                return True
    return False


def _ensure_studio_ui_built(app_root: Path, out: Console) -> None:
    """Rebuild the Studio UI of a repo checkout when it is missing or stale.

    ``git pull`` alone then picks up Studio changes. Runs ``npm ci`` only when
    the lockfile changed since the last install. Without npm, or when the build
    fails, it prints the command to run and Studio serves the old build.
    """
    if not (app_root / "package.json").is_file():
        return  # installed package: no source to build from
    dist = app_root / "dist"
    if (dist / "index.html").is_file() and not _studio_ui_is_stale(dist):
        return
    command = f"cd {app_root} && npm ci && npm run build"
    from agent_forge.doctor import WINDOWS_NODE_HINT, find_node_tools

    node, npm, windows_only = find_node_tools()
    if node is None or npm is None:
        install = WINDOWS_NODE_HINT if windows_only else "Install Node.js 22 or newer."
        out.print(
            "[bold yellow]Studio UI is missing or older than its source[/bold yellow], "
            f"and npm is not installed. {install} Then run:\n  {command}"
        )
        return
    installed = app_root / "node_modules" / ".package-lock.json"
    lockfile = app_root / "package-lock.json"
    steps: list[list[str]] = []
    if not installed.is_file() or (
        lockfile.is_file() and lockfile.stat().st_mtime > installed.stat().st_mtime
    ):
        steps.append([npm, "ci", "--no-audit", "--no-fund"])  # boundary-ok: npm flag
    steps.append([npm, "run", "build"])
    if (dist / "index.html").is_file():
        out.print("Studio UI is older than its source; rebuilding it (npm run build)...")
    else:
        out.print(
            "Building the Studio UI for its first start (npm ci, npm run build, about a minute)..."
        )
    for step in steps:
        result = subprocess.run(  # noqa: S603 — fixed npm argv, no shell
            step, cwd=app_root, capture_output=True, text=True, check=False
        )
        if result.returncode != 0:
            tail = "\n".join((result.stdout + result.stderr).strip().splitlines()[-15:])
            out.print(
                f"[bold yellow]Rebuilding the Studio UI failed[/bold yellow] "
                f"({' '.join(step[1:])}), so Studio serves the previous build.\n{tail}\n"
                f"Fix the error, then run:\n  {command}"
            )
            return
    out.print("[green]Studio UI rebuilt.[/green]")


def _build_studio_allowed_origins(host: str, port: int, extra: tuple[str, ...]) -> tuple[str, ...]:
    # Only Studio's own origin. The Vite dev server's origin is not trusted by
    # default: a server the agent starts on that port would otherwise be able
    # to call Studio's API. Developers pass --allowed-origin for it.
    origins = [f"http://{host}:{port}"]
    if host == "127.0.0.1":
        origins.append(f"http://localhost:{port}")
    elif host == "localhost":
        origins.append(f"http://127.0.0.1:{port}")
    for item in extra:
        if item.strip() and item not in origins:
            origins.append(item.strip())
    return tuple(origins)


def _prepare_host_mode(ready_json: bool, host: str, port: int) -> None:
    if ready_json and host not in _LOOPBACK_HOSTS:
        raise click.UsageError("--ready-json needs a loopback --host, such as 127.0.0.1.")
    if port == 0 and not ready_json:
        raise click.UsageError("--port 0 needs --ready-json, which reports the chosen port.")
    if ready_json:
        # Started from an icon, not a terminal: find the tools the user's terminal finds.
        adopt_terminal_path()


def _resolve_workspace(workspace: Path | None) -> Path | None:
    """Return the folder to open at start, or exit when it does not exist."""
    if workspace is None:
        return None
    resolved = workspace.expanduser().resolve()
    if not resolved.is_dir():
        err_console.print(
            f"[red]Workspace folder not found: {resolved}[/red]\n"
            "Create it first, or run `agent-forge studio` without --workspace "
            "and open or create a folder from Studio."
        )
        sys.exit(2)
    return resolved


@click.command("studio")
@click.option(
    "--workspace",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help=(
        "Folder to open at start, and nothing else. Omit it to open what was open last, or pick or "
        "create one in Studio."
    ),
)
@click.option("--host", default="127.0.0.1", show_default=True, help="Bind host address.")
@click.option("--port", type=int, default=8765, show_default=True, help="Bind TCP port.")
@click.option("--provider", default=None, help="Override configured LLM provider.")
@click.option("--model", default=None, help="Override configured LLM model.")
@click.option(
    "--approval-mode",
    default="prompt",
    type=click.Choice(["prompt", "auto", "deny"], case_sensitive=False),
    show_default=True,
    help="Approval policy for gated operations in ACP sessions.",
)
@click.option(
    "--sessions-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Directory for durable ACP session storage.",
)
@click.option(
    "--auth-token-env",
    default="AGENT_FORGE_ACP_TOKEN",
    show_default=True,
    help="Environment variable holding the bearer token.",
)
@click.option(
    "--studio-dist",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Built Studio UI folder (default: apps/studio/dist, or the UI in the wheel).",
)
@click.option(
    "--rebuild-ui/--no-rebuild-ui",
    default=True,
    show_default=True,
    help="Rebuild apps/studio/dist with npm when it is missing or older than its source.",
)
@click.option(
    "--open/--no-open",
    "open_browser",
    default=True,
    show_default=True,
    help="Open Studio in the default local browser.",
)
@click.option(
    "--allowed-origin",
    "allowed_origins",
    multiple=True,
    help="Additional allowed browser Origin header(s).",
)
@click.option(
    "--remember-browser/--no-remember-browser",
    default=True,
    show_default=True,
    help=(
        "Keep a browser signed in across Studio restarts, on a loopback --host only. "
        "--no-remember-browser also signs out every remembered browser."
    ),
)
@click.option(
    "--ready-json",
    is_flag=True,
    help=(
        "For a host program such as the desktop app: print one JSON line with the connect "
        "URL when Studio listens, and stop when stdin closes. Loopback only. Opens and "
        "remembers no browser, and --port 0 picks a free port."
    ),
)
def studio_launch(
    workspace: Path | None,
    host: str,
    port: int,
    provider: str | None,
    model: str | None,
    approval_mode: str,
    sessions_dir: Path | None,
    auth_token_env: str,
    studio_dist: Path | None,
    rebuild_ui: bool,
    open_browser: bool,
    allowed_origins: tuple[str, ...],
    remember_browser: bool,
    ready_json: bool,
) -> None:
    """Launch Agent Forge Studio and its authenticated ACP/workspace bridge locally.

    Without --workspace, Studio opens the projects and conversations that were open
    when it last stopped. With none, it starts on an empty conversation.
    """
    import secrets
    import webbrowser

    _prepare_host_mode(ready_json, host, port)
    resolved_workspace = _resolve_workspace(workspace)
    try:
        import uvicorn

        from agent_forge.acp.browser_signin import BrowserSignInStore
        from agent_forge.acp.ws_transport import create_acp_ws_app
        from agent_forge.cli.studio_host import bind_studio_socket, serve_for_host
    except ImportError as exc:
        err_console.print(missing_extra_message("Agent Forge Studio", "service", exc))
        sys.exit(1)

    cfg = load_config(
        cli_overrides=_build_cli_overrides(
            model=model,
            provider=provider,
            max_iterations=None,
            sandbox_backend=None,
        )
    )
    server_factory = _build_acp_server_factory(
        cfg,
        approval_mode=approval_mode,
        provider=provider,
        model=model,
        sandbox_backend=None,
        max_iterations=None,
        sessions_dir=sessions_dir,
    )
    env_token = os.environ.get(auth_token_env, "").strip()
    bearer_token = env_token or secrets.token_urlsafe(32)
    # The browser opens on a single-use token, never the real one: a launcher's
    # command line is readable by other local users, and a sandboxed browser
    # (snap, Flatpak, WSL) cannot open a private file under /tmp.
    launch_token = secrets.token_urlsafe(32)
    browsers: BrowserSignInStore | None = BrowserSignInStore(bridge_token=env_token)
    if not remember_browser and browsers is not None:
        browsers.clear()
    if not remember_browser or ready_json or host not in _LOOPBACK_HOSTS:
        # A host program gets a connect URL at each start and needs no lasting cookie.
        # Studio speaks plain HTTP: a lasting cookie must not cross a network.
        browsers = None
    if studio_dist is None and rebuild_ui:
        _ensure_studio_ui_built(_REPO_STUDIO_APP, console)
    resolved_dist = _resolve_studio_dist_dir(studio_dist)
    _require_studio_ui(resolved_dist)
    host_socket = bind_studio_socket(host, port) if ready_json else None
    if host_socket is not None:
        port = host_socket.getsockname()[1]
    origins = _build_studio_allowed_origins(host, port, allowed_origins)
    app = create_acp_ws_app(
        workspace_root=resolved_workspace,
        server_factory=server_factory,
        bearer_token=bearer_token,
        token_env_var=auth_token_env,
        allowed_origins=origins,
        studio_dist_dir=resolved_dist,
        browse_start=Path.cwd(),
        sandbox_idle_timeout_seconds=cfg.sandbox.session_idle_timeout_seconds,
        config_loader=lambda: cfg,
        # Read again while Studio runs, so turning sharing off needs no restart.
        sharing_config=load_config,
        launch_token=launch_token,
        browsers=browsers,
        cookie_suffix=f"_{port}",
        # A named folder is an explicit choice: open that one and nothing else.
        restore_projects=resolved_workspace is None,
    )
    url = f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"
    if host_socket is not None:
        serve_for_host(app, host_socket, url=url, bearer_token=bearer_token)
        return
    # The token rides in the URL fragment, which browsers never send to a server.
    # Studio reads it once, connects, and removes it from the address bar.
    connect_url = f"{url}/#token={bearer_token}"
    ui_note = f"static_ui={resolved_dist}" if resolved_dist else "static_ui=none (API/dev proxy)"
    console.print(
        f"[bold green]Agent Forge Studio[/bold green] -> {url} "
        f"(workspace={resolved_workspace or 'none, pick one in Studio'}, {ui_note}, "
        f"token_env={auth_token_env})"
    )
    if not env_token:
        # A token generated for this launch only; showing it is how the user connects.
        console.print(f"Connect link (valid until Studio stops): {connect_url}")
        if browsers is not None:
            console.print("A browser that already signed in reconnects without the link.")
    if open_browser and not webbrowser.open(f"{url}/#token={launch_token}"):
        hint = "the connect link above" if not env_token else f"{url} and enter ${auth_token_env}"
        console.print(f"No browser opened. Open {hint} in your browser.")
    uvicorn.run(app, host=host, port=port)
