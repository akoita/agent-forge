"""Click CLI entry point for Agent Forge.

Each command group lives in its own module and is imported only when it runs,
so ``agent-forge --help`` and commands that do not need an optional extra stay
fast and work without it. The lazy group follows Click's documented pattern:
https://click.palletsprojects.com/en/stable/complex/#lazily-loading-subcommands
"""

from __future__ import annotations

import importlib
import os
from importlib.metadata import entry_points
from typing import Any

import click

# Command name -> "module:attribute" of its Click object.
_COMMANDS: dict[str, str] = {
    "acp": "agent_forge.cli.acp:acp_serve",
    "auth": "agent_forge.cli.auth:auth",
    "cancel": "agent_forge.cli.runs:cancel",
    "chat": "agent_forge.cli.chat:chat",
    "config": "agent_forge.cli.workspace:config",
    "connections": "agent_forge.cli.connections:connections",
    "doctor": "agent_forge.cli.workspace:doctor",
    "events": "agent_forge.cli.runs:events",
    "evidence": "agent_forge.cli.evidence:evidence_group",
    "extensions": "agent_forge.cli.workspace:extensions",
    "factory-report": "agent_forge.cli.factory_report:factory_report_command",
    "held": "agent_forge.cli.held:held_group",
    "hooks": "agent_forge.cli.standards:hooks_group",
    "init-extension": "agent_forge.cli.workspace:init_extension",
    "list": "agent_forge.cli.runs:list_runs",
    "mcp": "agent_forge.cli.mcp:mcp",
    "memory": "agent_forge.cli.memory:memory_group",
    "merged": "agent_forge.cli.merged:merged",
    "models": "agent_forge.cli.models:models",
    "plan": "agent_forge.cli.plan:plan_group",
    "plugins": "agent_forge.cli.standards:plugins_group",
    "release-review": "agent_forge.cli.release_review:release_review_command",
    "replay": "agent_forge.cli.runs:replay",
    "resume": "agent_forge.cli.runs:resume",
    "run": "agent_forge.cli.runs:run",
    "session": "agent_forge.cli.session:session_group",
    "share": "agent_forge.cli.share:share_group",
    "skills": "agent_forge.cli.standards:skills_group",
    "status": "agent_forge.cli.runs:status",
    "studio": "agent_forge.cli.studio:studio_launch",
    "super": "agent_forge.cli.super_agent:super_group",
    "verify-evidence": "agent_forge.cli.verify_evidence:verify_evidence",
    "worktrees": "agent_forge.cli.workspace:worktrees",
}

# Helpers that lived in the single ``agent_forge/cli.py`` module, kept importable
# from ``agent_forge.cli`` for existing callers. Patch them in their own module.
_LEGACY_NAMES: dict[str, str] = {
    "_REPO_STUDIO_APP": "studio",
    "_STUDIO_SOURCE_INPUTS": "studio",
    "_apply_model_profile": "run_support",
    "_apply_resume_budget_overrides": "run_support",
    "_build_acp_server_factory": "acp",
    "_build_agent_config": "run_support",
    "_build_approval_gate": "run_support",
    "_build_capability_entry": "models",
    "_build_cli_overrides": "run_support",
    "_build_cli_worktree_manager": "workspace",
    "_build_sandbox_config": "run_support",
    "_build_studio_allowed_origins": "studio",
    "_build_super_dispatcher": "super_agent",
    "_config_for_resume": "run_support",
    "_consume_event_stream": "run_support",
    "_copy_profile_agent_defaults": "run_support",
    "_create_chat_runtime": "chat",
    "_create_configured_provider": "run_support",
    "_display_run_summary": "run_support",
    "_emit_run_output": "run_support",
    "_ensure_run_or_stream_exists": "run_support",
    "_ensure_studio_ui_built": "studio",
    "_execute_with_workspace": "run_support",
    "_exit_unless_completed": "run_support",
    "_follow_event_stream": "run_support",
    "_format_stream_event_text": "run_support",
    "_grade_model_fix": "models",
    "_inspect_mcp_servers": "mcp",
    "_install_interrupt_handlers": "run_support",
    "_load_or_create_chat_session": "chat",
    "_make_checkpoint_callback": "run_support",
    "_make_task_runner": "run_support",
    "_print_reported_problems": "run_support",
    "_provider_base_url": "run_support",
    "_render_capabilities_table": "models",
    "_render_replay_text": "runs",
    "_render_super_tickets_table": "super_agent",
    "_reported_problems": "run_support",
    "_require_provider_key": "run_support",
    "_resolve_studio_dist_dir": "studio",
    "_run_agent": "run_support",
    "_run_agent_queued": "run_support",
    "_run_created_sort_key": "runs",
    "_run_output_payload": "run_support",
    "_run_with_interrupt_handlers": "run_support",
    "_saved_run_cost": "run_support",
    "_serialize_session_summary": "session",
    "_serve_acp_ws": "acp",
    "_studio_ui_is_stale": "studio",
    "_super_tickets_need_attention": "super_agent",
    "_tool_call_counts": "run_support",
    "_validate_fix_options": "models",
    "_validate_verification_mode": "run_support",
    "acp_serve": "acp",
    "auth": "auth",
    "auth_import_gh": "auth",
    "auth_login": "auth",
    "auth_logout": "auth",
    "auth_mcp": "auth",
    "auth_status": "auth",
    "benchmark_models": "models",
    "cancel": "runs",
    "chat": "chat",
    "config": "workspace",
    "console": "_console",
    "doctor": "workspace",
    "err_console": "_console",
    "events": "runs",
    "extensions": "workspace",
    "extensions_list": "workspace",
    "init_extension": "workspace",
    "list_runs": "runs",
    "mcp": "mcp",
    "mcp_inspect": "mcp",
    "mcp_list": "mcp",
    "mcp_serve": "mcp",
    "memory_add": "memory",
    "memory_clear": "memory",
    "memory_dismiss": "memory",
    "memory_group": "memory",
    "memory_keep": "memory",
    "memory_list": "memory",
    "memory_remove": "memory",
    "memory_suggestions": "memory",
    "model_capabilities": "models",
    "models": "models",
    "models_list": "models",
    "plugins": "agent_forge.cli.standards:plugins_group",
    "replay": "runs",
    "resume": "runs",
    "run": "runs",
    "session_compact": "session",
    "session_delete": "session",
    "session_group": "session",
    "session_list": "session",
    "session_show": "session",
    "skills": "agent_forge.cli.standards:skills_group",
    "status": "runs",
    "studio_launch": "studio",
    "super_approve": "super_agent",
    "super_group": "super_agent",
    "super_inbox": "super_agent",
    "super_integrate": "super_agent",
    "super_run": "super_agent",
    "super_status": "super_agent",
    "validate_model": "models",
    "worktrees": "workspace",
    "worktrees_cleanup": "workspace",
    "worktrees_integrate": "workspace",
    "worktrees_list": "workspace",
}


#: Entry-point group through which optional packages add commands (ADR-048).
COMMAND_ENTRY_POINT_GROUP = "agent_forge.cli"

# Commands that optional packages provide, and the package that provides each.
_OPTIONAL_COMMANDS: dict[str, str] = {
    "deploy": "agent-forge-cloud",
    "serve": "agent-forge-cloud",
    "system": "agent-forge-cloud",
}


_RELEASES_URL = "https://github.com/akoita/agent-forge/releases"


def _plugin_commands() -> dict[str, str]:
    """``name -> "module:attribute"`` for commands registered by installed packages."""
    return {ep.name: ep.value for ep in entry_points(group=COMMAND_ENTRY_POINT_GROUP)}


def _missing_package_command(name: str, package: str) -> click.Command:
    """A stand-in for a command whose package is not installed."""

    @click.command(
        name,
        context_settings={"ignore_unknown_options": True, "allow_extra_args": True},
        add_help_option=False,
        help=f"Needs the optional {package} package (not installed).",
    )
    def _missing() -> None:
        click.echo(
            f"`agent-forge {name}` is part of the optional {package} package, "
            f"which is not installed. It is not on PyPI yet. From an Agent Forge "
            f"checkout, run: pip install -e packages/{package}\n"
            f"With a release wheel, install the {package.replace('-', '_')} wheel of the "
            f"same version: {_RELEASES_URL}",
            err=True,
        )
        raise SystemExit(1)

    return _missing


class LazyGroup(click.Group):
    """A group that imports a subcommand's module the first time it is used."""

    def __init__(
        self, *args: Any, lazy_subcommands: dict[str, str] | None = None, **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        self.lazy_subcommands = dict(lazy_subcommands or {})

    def _targets(self) -> dict[str, str]:
        return {**_plugin_commands(), **self.lazy_subcommands}

    def list_commands(self, ctx: click.Context) -> list[str]:
        return sorted({*super().list_commands(ctx), *self._targets(), *_OPTIONAL_COMMANDS})

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        target = self._targets().get(cmd_name)
        if target is None:
            package = _OPTIONAL_COMMANDS.get(cmd_name)
            if package is not None:
                return _missing_package_command(cmd_name, package)
            return super().get_command(ctx, cmd_name)
        module_name, attribute = target.split(":")
        command = getattr(importlib.import_module(module_name), attribute)
        if not isinstance(command, click.Command):  # pragma: no cover - programming error
            msg = f"{target} is not a Click command"
            raise TypeError(msg)
        return command


# Commands whose console log level follows ``logging.level`` (long-running servers).
_SERVER_COMMANDS = frozenset({"serve"})


@click.group(cls=LazyGroup, lazy_subcommands=_COMMANDS)
@click.version_option(package_name="agent-forge")
@click.option(
    "-v",
    "--verbose",
    count=True,
    help="Show runtime logs on stderr: -v for INFO, -vv for DEBUG.",
)
@click.pass_context
def main(ctx: click.Context, verbose: int) -> None:
    """Agent Forge — build, run and host AI agents whose results are verified."""
    from agent_forge.host_programs import record_current_folder

    _configure_cli_logging(ctx.invoked_subcommand, verbose)
    # Before any command looks a host program up, and after logs go to stderr.
    record_current_folder()


def _configure_cli_logging(command: str | None, verbose: int) -> None:
    """Send runtime logs to stderr and keep interactive commands quiet by default.

    Interactive commands log warnings and errors only, so results stay readable.
    ``-v``/``-vv`` or an explicit ``AGENT_FORGE_LOGGING_LEVEL`` raise the level.
    Server commands use the configured ``logging.level``.
    """
    from agent_forge.config import LoggingSettings
    from agent_forge.config import load_config as load_forge_config
    from agent_forge.observability.logger import setup_logging

    try:
        settings = load_forge_config().logging
    except Exception:  # noqa: BLE001 — a bad config is reported by the command itself
        settings = None
    if not isinstance(settings, LoggingSettings):
        settings = None
    if verbose >= 2:
        level = "DEBUG"
    elif verbose == 1:
        level = "INFO"
    elif os.environ.get("AGENT_FORGE_LOGGING_LEVEL") or command in _SERVER_COMMANDS:
        level = settings.level if settings is not None else "INFO"
    else:
        level = "WARNING"
    setup_logging(
        level=level,
        log_file=settings.log_file if settings is not None else "",
        console_format=settings.format if settings is not None else "text",
    )


def __getattr__(name: str) -> Any:
    module = _LEGACY_NAMES.get(name)
    if module is None:
        msg = f"module 'agent_forge.cli' has no attribute {name!r}"
        raise AttributeError(msg)
    return getattr(importlib.import_module(f"agent_forge.cli.{module}"), name)


if __name__ == "__main__":
    main()
