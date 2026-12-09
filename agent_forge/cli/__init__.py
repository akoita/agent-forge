"""Click CLI entry point for Agent Forge.

Each command group lives in its own module and is imported only when it runs,
so ``agent-forge --help`` and commands that do not need an optional extra stay
fast and work without it. The lazy group follows Click's documented pattern:
https://click.palletsprojects.com/en/stable/complex/#lazily-loading-subcommands
"""

from __future__ import annotations

import importlib
import os
from typing import Any

import click

# Command name -> "module:attribute" of its Click object.
_COMMANDS: dict[str, str] = {
    "acp": "agent_forge.cli.acp:acp_serve",
    "auth": "agent_forge.cli.auth:auth",
    "cancel": "agent_forge.cli.runs:cancel",
    "chat": "agent_forge.cli.chat:chat",
    "config": "agent_forge.cli.workspace:config",
    "deploy": "agent_forge.cli.deploy:deploy_group",
    "doctor": "agent_forge.cli.workspace:doctor",
    "events": "agent_forge.cli.runs:events",
    "extensions": "agent_forge.cli.workspace:extensions",
    "init-extension": "agent_forge.cli.workspace:init_extension",
    "list": "agent_forge.cli.runs:list_runs",
    "mcp": "agent_forge.cli.mcp:mcp",
    "memory": "agent_forge.cli.memory:memory_group",
    "models": "agent_forge.cli.models:models",
    "replay": "agent_forge.cli.runs:replay",
    "resume": "agent_forge.cli.runs:resume",
    "run": "agent_forge.cli.runs:run",
    "serve": "agent_forge.cli.workspace:serve",
    "session": "agent_forge.cli.session:session_group",
    "status": "agent_forge.cli.runs:status",
    "studio": "agent_forge.cli.studio:studio_launch",
    "super": "agent_forge.cli.super_agent:super_group",
    "system": "agent_forge.cli.system:system_group",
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
    "_execute_control_plane_call": "deploy",
    "_execute_with_workspace": "run_support",
    "_exit_on_verification_failure": "run_support",
    "_follow_event_stream": "run_support",
    "_format_stream_event_text": "run_support",
    "_grade_model_fix": "models",
    "_inspect_mcp_servers": "mcp",
    "_install_interrupt_handlers": "run_support",
    "_load_or_create_chat_session": "chat",
    "_load_system_or_exit": "system",
    "_make_checkpoint_callback": "run_support",
    "_make_task_runner": "run_support",
    "_print_reported_problems": "run_support",
    "_provider_base_url": "run_support",
    "_render_capabilities_table": "models",
    "_render_replay_text": "runs",
    "_render_super_tickets_table": "super_agent",
    "_reported_problems": "run_support",
    "_require_provider_key": "run_support",
    "_resolve_control_plane_connection": "deploy",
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
    "_write_studio_redirect_file": "studio",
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
    "deploy_apply": "deploy",
    "deploy_group": "deploy",
    "deploy_list": "deploy",
    "deploy_promote": "deploy",
    "deploy_rollback": "deploy",
    "deploy_run": "deploy",
    "deploy_status": "deploy",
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
    "memory_group": "memory",
    "memory_list": "memory",
    "memory_remove": "memory",
    "model_capabilities": "models",
    "models": "models",
    "models_list": "models",
    "replay": "runs",
    "resume": "runs",
    "run": "runs",
    "serve": "workspace",
    "session_compact": "session",
    "session_delete": "session",
    "session_group": "session",
    "session_list": "session",
    "session_show": "session",
    "status": "runs",
    "studio_launch": "studio",
    "super_approve": "super_agent",
    "super_group": "super_agent",
    "super_inbox": "super_agent",
    "super_integrate": "super_agent",
    "super_run": "super_agent",
    "super_status": "super_agent",
    "system_group": "system",
    "system_plan": "system",
    "system_run": "system",
    "system_validate": "system",
    "validate_model": "models",
    "worktrees": "workspace",
    "worktrees_cleanup": "workspace",
    "worktrees_integrate": "workspace",
    "worktrees_list": "workspace",
}


class LazyGroup(click.Group):
    """A group that imports a subcommand's module the first time it is used."""

    def __init__(
        self, *args: Any, lazy_subcommands: dict[str, str] | None = None, **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        self.lazy_subcommands = dict(lazy_subcommands or {})

    def list_commands(self, ctx: click.Context) -> list[str]:
        return sorted({*super().list_commands(ctx), *self.lazy_subcommands})

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        target = self.lazy_subcommands.get(cmd_name)
        if target is None:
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
    """Agent Forge — Sandboxed AI coding agent runtime."""
    _configure_cli_logging(ctx.invoked_subcommand, verbose)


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
