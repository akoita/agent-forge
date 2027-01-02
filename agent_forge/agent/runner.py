"""Shared agent composition root and sandbox execution helpers.

Provides a single runner code path shared by the CLI and the hosted service
so sandbox configuration, system prompt rendering, ReAct execution, post-run
hooks, and cleanup stay uniform across entry points.
"""

from __future__ import annotations

import dataclasses
import inspect
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from agent_forge.agent.context import ContextEngine, ContextPolicy
from agent_forge.agent.memory import with_current_notes
from agent_forge.agent.models import AgentConfig, AgentRun
from agent_forge.agent.prompts import build_hosted_system_prompt, build_system_prompt
from agent_forge.config import ContextSettings
from agent_forge.extensions.discovery import discover_extension_prompt_fragments
from agent_forge.host_programs import sandbox_can_write
from agent_forge.llm.base import Role
from agent_forge.llm.capabilities import query_provider_capabilities
from agent_forge.protected_files import sandbox_stopped
from agent_forge.sandbox.base import (
    SandboxConfig,
    default_container_runtime,
    sanitize_sandbox_env,
)
from agent_forge.sandbox.devcontainer import (
    compute_dockerfile_image_tag,
    discover_devcontainer,
    resolve_dockerfile_spec,
)
from agent_forge.sandbox.factory import workspace_dir_for
from agent_forge.sandbox.limits import resolve_cpu_limit
from agent_forge.sandbox.network_policy import describe_egress
from agent_forge.sandbox.project_toolchains import describe_tools, detect_tool_pins
from agent_forge.sandbox.toolchain import (
    DEFAULT_SANDBOX_IMAGE,
    TOOLCHAIN_IMAGES,
    resolve_sandbox_image,
)
from agent_forge.token_budget import DEFAULT_STEP_OUTPUT_TOKENS

if TYPE_CHECKING:
    from agent_forge.agent.session import DevSession
    from agent_forge.agent.verification import VerificationWorkspace
    from agent_forge.config import ForgeConfig
    from agent_forge.connections import ConnectionOptions
    from agent_forge.llm.base import ImageContent, LLMProvider
    from agent_forge.orchestration.events import EventBus
    from agent_forge.sandbox.base import Sandbox
    from agent_forge.sandbox.warm import WarmSandbox
    from agent_forge.tools.base import ToolRegistry

PostRunHook = Callable[["AgentRun", "LLMProvider", "ToolRegistry", "Sandbox"], Awaitable[None]]


def build_agent_config(
    cfg: Any,
    provider_name: str,
    *,
    profile: Any | None = None,
    repo_path: str | Path | None = None,
    interactive: bool = False,
) -> Any:
    """Build an ``AgentConfig`` from resolved settings, guarding mocked configs.

    Every interface (``run``, terminal chat, Studio, the SDK) builds its config
    here, so a setting works the same in all of them. An interface changes only
    what the user picked in it, with :func:`dataclasses.replace`.

    *repo_path* lets the project's own hook file and plugins load, when the
    user allowed them. *interactive* is for a turn a person is watching: no
    per-step usage notes, and none of the unattended long-run settings.
    """
    from agent_forge.host_programs import sandbox_can_write
    from agent_forge.observability.cost import build_pricing_overrides

    if repo_path is not None:
        # Every interface comes through here before its first host program.
        sandbox_can_write(repo_path)

    approval = cfg.agent.approval_mode if isinstance(cfg.agent.approval_mode, str) else "auto"
    budget_action = (
        cfg.agent.budget_action if isinstance(cfg.agent.budget_action, str) else "timeout"
    )
    max_cost = cfg.agent.max_cost_usd if isinstance(cfg.agent.max_cost_usd, (int, float)) else None
    max_duration = (
        cfg.agent.max_duration_seconds
        if isinstance(cfg.agent.max_duration_seconds, (int, float))
        else None
    )
    raw_effort = getattr(cfg.agent, "reasoning_effort", None)
    raw_mode = getattr(cfg.agent, "thinking_mode", None)
    raw_budget = getattr(cfg.agent, "thinking_budget_tokens", None)
    raw_level = getattr(cfg.agent, "thinking_level", None)
    raw_exec = getattr(cfg.agent, "execution_mode", None)
    raw_diag = getattr(cfg.agent, "post_edit_diagnostics", False)
    long_run = {} if interactive else _long_run_fields(cfg.agent)
    context_on = getattr(getattr(cfg, "context", None), "enabled", True)
    return AgentConfig(
        model=cfg.agent.default_model,
        provider=provider_name,
        max_iterations=cfg.agent.max_iterations,
        max_tokens_per_run=cfg.agent.max_tokens_per_run,
        max_output_tokens=_max_output_tokens(cfg.agent),
        resume_cut_off_replies=_resume_cut_off_replies(cfg.agent),
        refusal_fallback=_refusal_fallback(cfg.agent),
        temperature=cfg.agent.temperature,
        usage_notes=not interactive,
        profile_id=profile.id if profile else None,
        approval_mode=approval,
        execution_mode=raw_exec if isinstance(raw_exec, str) else "tool_calling",
        post_edit_diagnostics=bool(raw_diag) if isinstance(raw_diag, bool) else False,
        max_cost_usd=float(max_cost) if max_cost is not None else None,
        max_duration_seconds=float(max_duration) if max_duration is not None else None,
        budget_action=budget_action,
        context_enabled=context_on if isinstance(context_on, bool) else True,
        pricing_overrides=build_pricing_overrides(cfg),
        reasoning_effort=raw_effort if isinstance(raw_effort, str) else None,
        thinking_mode=raw_mode if isinstance(raw_mode, str) else None,
        thinking_budget_tokens=(
            raw_budget if isinstance(raw_budget, int) and not isinstance(raw_budget, bool) else None
        ),
        thinking_level=raw_level if isinstance(raw_level, str) else None,
        base_url=provider_base_url(cfg, provider_name),
        hooks=_hook_specs(cfg, profile, repo_path),
        otel_enabled=bool(getattr(getattr(cfg, "telemetry", None), "otel_enabled", False)),
        otel_capture_content=bool(
            getattr(getattr(cfg, "telemetry", None), "capture_content", False)
        ),
        web_tools="web" in (getattr(profile, "capabilities", None) or []),
        guarded_paths=_guarded_paths(cfg),
        **_verify_fields(cfg),
        **long_run,
    )


def _guarded_paths(cfg: Any) -> list[str]:
    """``security.protected_paths``, guarding mocked configs."""
    from agent_forge.config import SecuritySettings

    settings = getattr(cfg, "security", None)
    return list(settings.protected_paths) if isinstance(settings, SecuritySettings) else []


def _verify_fields(cfg: Any) -> dict[str, Any]:
    """The ``[verify]`` settings of a run, guarding mocked configs."""
    from agent_forge.config import VerifySettings

    settings = getattr(cfg, "verify", None)
    if not isinstance(settings, VerifySettings):
        return {}
    return {
        "protected_paths": list(settings.protected_paths),
        "allow_check_changes": settings.allow_check_changes,
        "compare_original_tests": settings.compare_original_tests,
        "test_paths": list(settings.test_paths),
    }


def _max_output_tokens(agent: Any) -> int:
    """Per-call output cap from ``[agent] max_output_tokens``, guarding mocked configs."""
    raw = getattr(agent, "max_output_tokens", DEFAULT_STEP_OUTPUT_TOKENS)
    if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
        return raw
    return DEFAULT_STEP_OUTPUT_TOKENS


def _resume_cut_off_replies(agent: Any) -> bool:
    """``[agent] resume_cut_off_replies``, guarding mocked configs."""
    return getattr(agent, "resume_cut_off_replies", True) is not False


def _refusal_fallback(agent: Any) -> str:
    """Model to retry on after a refusal, from ``[agent] refusal_fallback``."""
    raw = getattr(agent, "refusal_fallback", "")
    return raw.strip() if isinstance(raw, str) else ""


def _long_run_fields(agent: Any) -> dict[str, Any]:
    """Context reset, done-condition and judge settings (#300), guarding mocked configs."""

    def _int(name: str, default: int) -> int:
        raw = getattr(agent, name, default)
        return raw if isinstance(raw, int) and not isinstance(raw, bool) else default

    def _str(name: str) -> str:
        raw = getattr(agent, name, "")
        return raw if isinstance(raw, str) else ""

    raw_judge = getattr(agent, "judge_enabled", False)
    return {
        "context_reset_tokens": _int("context_reset_tokens", 0),
        "done_condition_file": _str("done_condition_file"),
        "judge_enabled": raw_judge if isinstance(raw_judge, bool) else False,
        "judge_model": _str("judge_model"),
        "judge_max_iterations": _int("judge_max_iterations", 8),
    }


def _hook_specs(
    cfg: Any, profile: Any | None, repo_path: str | Path | None = None
) -> list[dict[str, Any]]:
    """Hooks from config, hook files and plugins, then the profile's, validated (#286)."""
    from agent_forge.agent.hooks import hooks_from_specs
    from agent_forge.plugins import hooks_for

    resolved = hooks_for(cfg, repo_path, profile=profile)
    if resolved.notes:
        from agent_forge.observability.logger import get_logger

        log = get_logger("agent_forge.hooks")
        for note in resolved.notes:
            log.warning("hook_discovery", detail=note)
    hooks_from_specs(resolved.specs)  # raise early on a bad spec
    if any(str(spec.get("source", "")).startswith("plugin ") for spec in resolved.specs):
        from agent_forge.plugins import plugins_for
        from agent_forge.plugins.loader import ensure_data_dirs

        ensure_data_dirs(plugins_for(cfg, repo_path).active())
    return resolved.specs


def provider_base_url(cfg: ForgeConfig, provider_name: str) -> str | None:
    """Return the configured custom base URL for *provider_name*, if any."""
    provider_cfg = cfg.providers.get(provider_name)
    raw = getattr(provider_cfg, "base_url", None) if provider_cfg is not None else None
    return raw.strip() if isinstance(raw, str) and raw.strip() else None


def _resolve_sandbox_source(
    *,
    raw_image: str,
    toolchain: str,
    dockerfile: str,
    repo_path: str | Path | None,
) -> tuple[str, str, str, str, dict[str, str], str | None, dict[str, str], tuple[str, ...]]:
    """Resolve runtime image/toolchain/dockerfile with explicit-over-devcontainer precedence."""
    if dockerfile and repo_path is not None:
        spec = resolve_dockerfile_spec(repo_path, dockerfile)
        return (
            compute_dockerfile_image_tag(spec),
            "dockerfile",
            str(spec.dockerfile),
            str(spec.build_context),
            dict(spec.build_args),
            spec.build_target,
            {},
            (),
        )

    if (raw_image and raw_image != DEFAULT_SANDBOX_IMAGE) or toolchain != "auto":
        resolved_image, resolved_toolchain = resolve_sandbox_image(
            raw_image,
            toolchain=toolchain,
            repo_path=repo_path,
        )
        return resolved_image, resolved_toolchain, dockerfile, "", {}, None, {}, ()

    if repo_path is not None:
        dc_spec = discover_devcontainer(repo_path)
        if dc_spec is not None:
            env_vars = sanitize_sandbox_env(dc_spec.container_env)
            if dc_spec.dockerfile is not None:
                ctx = dc_spec.build_context or dc_spec.source_path.parent
                return (
                    compute_dockerfile_image_tag(dc_spec),
                    "devcontainer",
                    str(dc_spec.dockerfile),
                    str(ctx),
                    dict(dc_spec.build_args),
                    dc_spec.build_target,
                    env_vars,
                    dc_spec.skipped,
                )
            if dc_spec.image:
                return dc_spec.image, "devcontainer", "", "", {}, None, env_vars, dc_spec.skipped

    resolved_image, resolved_toolchain = resolve_sandbox_image(
        raw_image,
        toolchain=toolchain,
        repo_path=repo_path,
    )
    return resolved_image, resolved_toolchain, dockerfile, "", {}, None, {}, ()


def build_sandbox_config(
    cfg: ForgeConfig,
    *,
    repo_path: str | Path | None = None,
) -> SandboxConfig:
    """Convert resolved application settings into a :class:`SandboxConfig`."""
    raw_toolchain = getattr(cfg.sandbox, "toolchain", None)
    toolchain = raw_toolchain if isinstance(raw_toolchain, str) and raw_toolchain else "auto"
    raw_ports = getattr(cfg.sandbox, "published_ports", None)
    published_ports = list(raw_ports) if isinstance(raw_ports, (list, tuple)) else []
    raw_mount = getattr(cfg.sandbox, "mount_host_toolchains", None)
    mount_host_toolchains = raw_mount if isinstance(raw_mount, bool) else True
    raw_binds = getattr(cfg.sandbox, "extra_ro_binds", None)
    extra_ro_binds = list(raw_binds) if isinstance(raw_binds, (list, tuple)) else []
    raw_egress = getattr(cfg.sandbox, "allowed_egress_domains", None)
    allowed_egress_domains = list(raw_egress) if isinstance(raw_egress, (list, tuple)) else []
    raw_mode = getattr(cfg.sandbox, "network_mode", None)
    network_mode = raw_mode if isinstance(raw_mode, str) else ""
    raw_dockerfile = getattr(cfg.sandbox, "dockerfile", None)
    dockerfile = raw_dockerfile.strip() if isinstance(raw_dockerfile, str) else ""
    raw_setup = getattr(cfg.sandbox, "setup_command", None)
    setup_command = raw_setup.strip() if isinstance(raw_setup, str) else ""
    raw_setup_timeout = getattr(cfg.sandbox, "setup_timeout_seconds", None)
    setup_timeout = (
        raw_setup_timeout
        if isinstance(raw_setup_timeout, int)
        and not isinstance(raw_setup_timeout, bool)
        and raw_setup_timeout > 0
        else 300
    )

    (
        resolved_image,
        resolved_toolchain,
        resolved_dockerfile,
        build_context,
        build_args,
        build_target,
        env_vars,
        devcontainer_skipped,
    ) = _resolve_sandbox_source(
        raw_image=cfg.sandbox.image,
        toolchain=toolchain,
        dockerfile=dockerfile,
        repo_path=repo_path,
    )
    toolchain_pins: list[str] = []
    if repo_path is not None and resolved_toolchain not in {"dockerfile", "devcontainer"}:
        uses_stock_image = toolchain == "auto" and cfg.sandbox.image == DEFAULT_SANDBOX_IMAGE
        if uses_stock_image or resolved_toolchain == "universal":
            plan = detect_tool_pins(repo_path)
            if plan.pins:
                # Pinned versions come from mise on the universal image (#478).
                resolved_image, resolved_toolchain = TOOLCHAIN_IMAGES["universal"], "universal"
                toolchain_pins = [pin.spec for pin in plan.pins]
    if repo_path is not None:
        from agent_forge.host_programs import sandbox_can_write

        # On record before create_sandbox may run a host program for this project.
        sandbox_can_write(repo_path)
    return SandboxConfig(
        backend=cfg.sandbox.backend,
        image=resolved_image,
        runtime=_configured_runtime(cfg.sandbox),
        launcher="forge" if getattr(cfg.sandbox, "launcher", "bwrap") == "forge" else "bwrap",
        toolchain=resolved_toolchain,
        toolchain_pins=toolchain_pins,
        devcontainer_skipped=list(devcontainer_skipped),
        dockerfile=resolved_dockerfile,
        build_context=build_context,
        build_args=build_args,
        build_target=build_target,
        setup_command=setup_command,
        setup_timeout_seconds=setup_timeout,
        cpu_limit=resolve_cpu_limit(cfg.sandbox.cpu_limit, backend=cfg.sandbox.backend),
        memory_limit=cfg.sandbox.memory_limit,
        timeout_seconds=cfg.sandbox.timeout_seconds,
        check_timeout_seconds=_check_timeout(cfg.sandbox),
        network_enabled=cfg.sandbox.network_enabled,
        writable_cache_mounts=cfg.sandbox.writable_cache_mounts,
        mount_host_toolchains=mount_host_toolchains,
        extra_ro_binds=extra_ro_binds,
        allowed_egress_domains=allowed_egress_domains,
        network_mode=network_mode,
        published_ports=published_ports,
        allow_local_servers=getattr(cfg.sandbox, "allow_local_servers", False) is True,
        env_vars=env_vars,
        **_remote_fields(cfg.sandbox),
    )


def _check_timeout(sandbox_settings: Any) -> int:
    """The configured limit of a check, or 0 for the limit of any other command."""
    limit = getattr(sandbox_settings, "check_timeout_seconds", 0)
    return limit if isinstance(limit, int) else 0


def _configured_runtime(sandbox_settings: Any) -> str:
    """The configured container runtime, or the ``AGENT_FORGE_SANDBOX_RUNTIME`` default."""
    runtime = getattr(sandbox_settings, "runtime", "")
    return runtime if isinstance(runtime, str) and runtime else default_container_runtime()


def _remote_fields(settings: Any) -> dict[str, Any]:
    """The ``remote`` backend's settings, ignoring stand-ins that lack them."""
    fields: dict[str, Any] = {}
    for name in ("remote_provider", "remote_template"):
        value = getattr(settings, name, "")
        if isinstance(value, str) and value:
            fields[name] = value
    lifetime = getattr(settings, "remote_lifetime_seconds", None)
    if isinstance(lifetime, int) and not isinstance(lifetime, bool) and lifetime > 0:
        fields["remote_lifetime_seconds"] = lifetime
    options = getattr(settings, "remote_options", None)
    if isinstance(options, dict) and options:
        fields["remote_options"] = {str(k): str(v) for k, v in options.items()}
    return fields


def _sync_context_engine_window(
    engine: ContextEngine, cfg: Any, agent_config: AgentConfig | None
) -> None:
    if not engine.policy.auto_size_context_window:
        return
    from agent_forge.llm.capabilities import resolve_capabilities

    agent_cfg = getattr(cfg, "agent", None)
    raw_provider = getattr(agent_cfg, "default_provider", None)
    raw_model = getattr(agent_cfg, "default_model", None)
    provider_name = (
        agent_config.provider
        if agent_config is not None
        else (raw_provider if isinstance(raw_provider, str) else "")
    )
    model_name = (
        agent_config.model
        if agent_config is not None
        else (raw_model if isinstance(raw_model, str) else "")
    )
    if not provider_name:
        return
    providers = getattr(cfg, "providers", None)
    provider_cfg = providers.get(provider_name) if isinstance(providers, dict) else None
    raw_mode = getattr(provider_cfg, "api_mode", None)
    raw_url = getattr(provider_cfg, "base_url", None)
    raw_caps = getattr(provider_cfg, "capabilities", None)
    caps = resolve_capabilities(
        provider_name,
        model_name,
        api_mode=raw_mode if isinstance(raw_mode, str) else None,
        base_url=raw_url if isinstance(raw_url, str) and raw_url else None,
        overrides=dict(raw_caps) if isinstance(raw_caps, dict) and raw_caps else None,
    )
    engine.sync_context_window(caps.max_context_tokens)


def _resolve_context_engine_for_config(
    repo_path: str | Path,
    task: str,
    cfg: Any,
    agent_config: AgentConfig | None = None,
    *,
    dev_session: DevSession | None = None,
) -> ContextEngine | None:
    ctx_cfg = getattr(cfg, "context", None)
    if isinstance(ctx_cfg, ContextSettings):
        if not ctx_cfg.enabled:
            if agent_config is not None:
                agent_config.context_enabled = False
            return None
        policy = ContextPolicy.from_settings(ctx_cfg)
        engine = (
            dev_session.build_context_engine(task=task, policy=policy)
            if dev_session is not None
            else ContextEngine(repo_path=repo_path, task=task, policy=policy)
        )
        _sync_context_engine_window(engine, cfg, agent_config)
        return engine
    return (
        dev_session.build_context_engine(task=task)
        if dev_session is not None
        else ContextEngine(repo_path=repo_path, task=task)
    )


#: Heading for an app's own instructions in the system prompt (ADR-050).
APP_INSTRUCTIONS_HEADER = "\n\n## Instructions from the app\n"


def _refresh_system_message(run: AgentRun, system_prompt: str) -> None:
    """Replace a carried-over system message with *system_prompt*.

    The session's own message list is left untouched; only the run's copy changes.
    """
    if run.messages and run.messages[0].role == Role.SYSTEM:
        run.messages[0] = dataclasses.replace(run.messages[0], content=system_prompt)


def render_task_system_prompt(
    task: str,
    tools: ToolRegistry,
    sandbox_config: SandboxConfig,
    *,
    repo_path: str | Path | None = None,
    context_engine: ContextEngine | None = None,
    prompt_scope: str | None = None,
    report_schema: str | None = None,
    discover_extensions: bool = True,
    sandbox_persists: bool = False,
    sandbox_preview: bool = False,
    task_guidance: str | None = None,
) -> str:
    """Render either the hosted or local system prompt for a task."""
    extension_prompts = (
        discover_extension_prompt_fragments() or None if discover_extensions else None
    )
    active_context = context_engine
    if active_context is None and repo_path is not None:
        active_context = ContextEngine(repo_path=repo_path, task=task)
    repo_instructions: str | None = None
    repo_map: str | None = None
    repo_memory: str | None = None
    scoped_instructions: str | None = None
    if active_context is not None:
        instructions, repo_map_obj = active_context.prepare_initial_context()
        repo_instructions = instructions.rendered or None
        repo_map = repo_map_obj.rendered or None
        # Read again: an engine kept from an earlier turn holds the notes of that turn.
        repo_memory = active_context.refresh_repo_memory().rendered or None
        scoped_instructions = active_context.task_scoped_instructions_rendered or None

    tool_definitions = tools.list_definitions()
    network_egress = describe_egress(sandbox_config, repo_path)
    toolchains = describe_tools(sandbox_config)
    if report_schema is not None:
        return build_hosted_system_prompt(
            task,
            tool_definitions,
            report_schema=report_schema,
            sandbox_backend=sandbox_config.backend,
            sandbox_image=sandbox_config.image,
            network_enabled=sandbox_config.network_enabled,
            network_egress=network_egress,
            command_timeout_seconds=sandbox_config.timeout_seconds,
            published_ports=sandbox_config.published_ports or None,
            repo_instructions=repo_instructions,
            repo_map=repo_map,
            repo_memory=repo_memory,
            scoped_instructions=scoped_instructions,
            prompt_scope=prompt_scope,
            extension_prompts=extension_prompts,
            workspace_dir=workspace_dir_for(
                sandbox_config.backend,
                str(repo_path) if repo_path else None,
                runtime=sandbox_config.runtime,
            ),
            toolchains=toolchains,
        )
    return build_system_prompt(
        task,
        tool_definitions,
        sandbox_backend=sandbox_config.backend,
        sandbox_image=sandbox_config.image,
        network_enabled=sandbox_config.network_enabled,
        network_egress=network_egress,
        command_timeout_seconds=sandbox_config.timeout_seconds,
        published_ports=sandbox_config.published_ports or None,
        repo_instructions=repo_instructions,
        repo_map=repo_map,
        repo_memory=repo_memory,
        scoped_instructions=scoped_instructions,
        prompt_scope=prompt_scope,
        extension_prompts=extension_prompts,
        sandbox_persists=sandbox_persists,
        sandbox_preview=sandbox_preview,
        workspace_dir=workspace_dir_for(
            sandbox_config.backend,
            str(repo_path) if repo_path else None,
            runtime=sandbox_config.runtime,
        ),
        task_guidance=task_guidance,
        toolchains=toolchains,
    )


def _build_react_loop_kwargs(
    *,
    event_bus: EventBus | None,
    verify: Any,
    approval_gate: Any,
    on_checkpoint: Any,
    emit_lifecycle: bool,
    cancellation_token: Any,
    journal: Any,
    raise_on_cancel: bool,
    base_revision: str,
    verify_command: str | None,
    completion_contract: Any = None,
    context_engine: ContextEngine | None = None,
    stream_tokens: bool = False,
) -> dict[str, Any]:
    optional = {
        "verify": verify,
        "approval_gate": approval_gate,
        "on_checkpoint": on_checkpoint,
        "cancellation_token": cancellation_token,
        "journal": journal,
        "verify_command": verify_command,
        "completion_contract": completion_contract,
        "context_engine": context_engine,
    }
    loop_kwargs: dict[str, Any] = {
        "event_bus": event_bus,
        **{k: v for k, v in optional.items() if v is not None},
    }
    if not emit_lifecycle:
        loop_kwargs["emit_lifecycle"] = False
    if not raise_on_cancel:
        loop_kwargs["raise_on_cancel"] = False
    if base_revision:
        loop_kwargs["base_revision"] = base_revision
    if stream_tokens:
        loop_kwargs["stream_tokens"] = True
    return loop_kwargs


async def execute_agent_run(
    agent_run: AgentRun,
    sandbox_config: SandboxConfig,
    llm: LLMProvider,
    tools: ToolRegistry,
    sandbox: Sandbox,
    *,
    repo_path: str | None = None,
    event_bus: EventBus | None = None,
    verify: Any = None,
    approval_gate: Any = None,
    on_checkpoint: Any = None,
    emit_lifecycle: bool = True,
    cancellation_token: Any = None,
    journal: Any = None,
    raise_on_cancel: bool = True,
    base_revision: str = "",
    verify_command: str | None = None,
    completion_contract: Any = None,
    context_engine: ContextEngine | None = None,
    on_sandbox_started: Callable[[Sandbox], None] | None = None,
    post_run_hook: PostRunHook | None = None,
    react_loop_fn: Any = None,
    manage_sandbox: bool = True,
    stream_tokens: bool = False,
) -> AgentRun:
    """Start the sandbox if managed, run ``react_loop``, run post-hook, and clean up."""
    if react_loop_fn is None:
        from agent_forge.agent.core import react_loop as default_react_loop

        loop_fn = default_react_loop
    else:
        loop_fn = react_loop_fn

    loop_kwargs = _build_react_loop_kwargs(
        event_bus=event_bus,
        verify=verify,
        approval_gate=approval_gate,
        on_checkpoint=on_checkpoint,
        emit_lifecycle=emit_lifecycle,
        cancellation_token=cancellation_token,
        journal=journal,
        raise_on_cancel=raise_on_cancel,
        base_revision=base_revision,
        verify_command=verify_command,
        completion_contract=completion_contract,
        context_engine=context_engine,
        stream_tokens=stream_tokens,
    )

    try:
        if manage_sandbox:
            await sandbox.start(repo_path=repo_path or agent_run.repo_path, config=sandbox_config)
        if on_sandbox_started is not None:
            on_sandbox_started(sandbox)
        result: AgentRun = await loop_fn(agent_run, llm, tools, sandbox, **loop_kwargs)
        if post_run_hook is not None:
            await post_run_hook(agent_run, llm, tools, sandbox)
        return result
    finally:
        try:
            if manage_sandbox:
                await sandbox.stop()
                await sandbox_stopped(sandbox)
        finally:
            await llm.close()


def _provider_settings_kwargs(cfg: ForgeConfig, provider_name: str) -> dict[str, Any]:
    from agent_forge.llm.factory import provider_kwargs_from_settings

    providers = getattr(cfg, "providers", None)
    provider_cfg = providers.get(provider_name) if isinstance(providers, dict) else None
    if provider_cfg is None:
        return {}
    return dict(provider_kwargs_from_settings(provider_name, provider_cfg))


def _accepts_var_kwargs(fn: Callable[..., Any]) -> bool:
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(param.kind is inspect.Parameter.VAR_KEYWORD for param in params)


def _create_provider_from_config(
    cfg: ForgeConfig,
    provider_name: str,
    api_key: str,
) -> LLMProvider:
    from agent_forge.llm.factory import create_provider as default_provider_factory
    from agent_forge.llm.factory import provider_kwargs_from_settings

    providers = getattr(cfg, "providers", None)
    provider_cfg = providers.get(provider_name) if isinstance(providers, dict) else None
    kwargs = provider_kwargs_from_settings(provider_name, provider_cfg)
    return default_provider_factory(provider_name, api_key, **kwargs)


def _build_llm_instance(
    cfg: ForgeConfig,
    provider_name: str,
    api_key: str,
    provider_factory: Callable[[str, str], LLMProvider] | None = None,
) -> LLMProvider:
    if provider_factory is not None:
        kwargs = _provider_settings_kwargs(cfg, provider_name)
        if kwargs and _accepts_var_kwargs(provider_factory):
            # Keep base_url, api_mode and similar settings when a caller injects
            # the stock factory (the hosted service does); dropping them sent
            # OpenAI-compatible runs to the public OpenAI endpoint.
            return cast("Callable[..., LLMProvider]", provider_factory)(
                provider_name, api_key, **kwargs
            )
        return provider_factory(provider_name, api_key)
    from agent_forge.config import RoutingSettings
    from agent_forge.llm.router import RoutingLLMProvider

    routing_cfg = getattr(cfg, "routing", None)
    if isinstance(routing_cfg, RoutingSettings) and routing_cfg.enabled:
        return RoutingLLMProvider.from_config(cfg)
    return _create_provider_from_config(cfg, provider_name, api_key)


def attach_subagent_tool(
    cfg: Any,
    tools: ToolRegistry,
    *,
    repo_path: str,
    sandbox_config: SandboxConfig,
    agent_config: AgentConfig,
    run_holder: list[AgentRun],
    llm_factory: Callable[[], LLMProvider],
    sandbox_factory: Callable[[SandboxConfig], Sandbox] | None = None,
    event_bus: EventBus | None = None,
    approval_gate: Any = None,
    cancellation_token: Any = None,
    react_loop_fn: Any = None,
) -> Any:
    """Register or rebind ``spawn_subagent`` when ``cfg.subagents.enabled`` is True."""
    from agent_forge.config import SubagentSettings

    sub_cfg = getattr(cfg, "subagents", None)
    if not isinstance(sub_cfg, SubagentSettings) or not sub_cfg.enabled:
        return None

    from agent_forge.agent.subagent import SubagentLimits, SubagentRunner
    from agent_forge.tools.subagent import SpawnSubagentTool

    def _default_sandbox_factory(sb_cfg: SandboxConfig) -> Sandbox:
        from agent_forge.sandbox.factory import create_sandbox

        return create_sandbox(sb_cfg)

    def _on_tokens(usage: Any) -> None:
        if run_holder:
            run_holder[0].total_tokens = run_holder[0].total_tokens + usage

    runner = SubagentRunner(
        repo_path=repo_path,
        parent_config=agent_config,
        sandbox_config=sandbox_config,
        llm_factory=llm_factory,
        sandbox_factory=sandbox_factory or _default_sandbox_factory,
        parent_tools=tools,
        limits=SubagentLimits.from_settings(sub_cfg),
        parent_run_id=run_holder[0].id if run_holder else "",
        event_bus=event_bus,
        approval_gate=approval_gate,
        cancellation_token=cancellation_token,
        on_tokens=_on_tokens,
        react_loop_fn=react_loop_fn,
    )
    existing = tools.get("spawn_subagent") if tools.has("spawn_subagent") else None
    if isinstance(existing, SpawnSubagentTool):
        existing.set_runner(runner)
    else:
        tools.register(SpawnSubagentTool(runner))
    return runner


def attach_skill_tool(cfg: Any, tools: ToolRegistry, repo_path: str | Path | None) -> int:
    """Discover Agent Skills and register ``activate_skill`` when any exist (#285).

    Returns:
        The number of skills the model can see. With none, no tool is added,
        so the first request carries no skill catalog at all.
    """
    from agent_forge.plugins import skills_for
    from agent_forge.tools.activate_skill import ActivateSkillTool

    catalog = skills_for(cfg, repo_path)
    if catalog is None:
        return 0
    if catalog.diagnostics:
        from agent_forge.observability.logger import get_logger

        log = get_logger("agent_forge.skills")
        for note in catalog.diagnostics:
            log.warning("skill_discovery", detail=note)
    if not catalog.model_visible():
        return 0
    tools.register(ActivateSkillTool(catalog, repo_path), replace=True)
    return len(catalog.model_visible())


async def _attach_mcp_tools(
    cfg: Any, tools: ToolRegistry, repo_path: str | Path | None = None
) -> Any:
    """Connect configured and plugin MCP servers and register their tools into *tools*."""
    from agent_forge.config import MCPSettings
    from agent_forge.plugins import plugins_for
    from agent_forge.plugins.loader import ensure_data_dirs
    from agent_forge.tools.mcp import MCPClientManager

    raw_mcp = getattr(cfg, "mcp", None)
    if not isinstance(raw_mcp, MCPSettings) or not raw_mcp.enabled:
        return None
    plugins = plugins_for(cfg, repo_path)
    extra = {k: v for k, v in plugins.mcp_servers().items() if k not in raw_mcp.servers}
    if not raw_mcp.servers and not extra:
        return None
    if extra:
        ensure_data_dirs(plugins.active())
        raw_mcp = raw_mcp.model_copy(update={"servers": {**raw_mcp.servers, **extra}})
    manager = MCPClientManager.from_settings(raw_mcp)
    await manager.connect_all()
    manager.register_tools(tools)
    return manager


def _use_project_notes(
    tools: ToolRegistry, active_context: ContextEngine | None, folder: str | None
) -> None:
    """Read the project's notes from *folder*, and let the agent suggest more."""
    if folder is None:
        return
    from agent_forge.tools.suggest_note import attach_note_tool

    if active_context is not None:
        active_context.notes_folder = Path(folder)
    attach_note_tool(tools, folder)


def _prepare_agent_run_for_task(
    task: str,
    repo_path: str,
    tools: ToolRegistry,
    sandbox_config: SandboxConfig,
    agent_config: AgentConfig,
    *,
    run_id: str | None,
    active_context: ContextEngine | None,
    prompt_scope: str | None,
    report_schema: str | None,
    discover_extensions: bool,
    dev_session: DevSession | None,
    task_images: list[ImageContent] | None = None,
    sandbox_persists: bool = False,
    sandbox_preview: bool = False,
    system_prompt: str | None = None,
    task_guidance: str | None = None,
    instructions: str | None = None,
    renew_prompt: bool = False,
    connections_note: str = "",
) -> AgentRun:
    if system_prompt:
        system_prompt += connections_note
    if dev_session is not None and dev_session.messages and not renew_prompt:
        if system_prompt:
            # A caller-built prompt describes this turn (folder, access level, web);
            # refresh it so a conversation started under an older prompt sees it.
            agent_config.system_prompt = system_prompt
            run = dev_session.prepare_next_run(
                task, config=agent_config, run_id=run_id, images=task_images
            )
            _refresh_system_message(run, system_prompt)
            return run
        if dev_session.system_prompt and agent_config.system_prompt is None:
            agent_config.system_prompt = dev_session.system_prompt
        run = dev_session.prepare_next_run(
            task, config=agent_config, run_id=run_id, images=task_images
        )
        if active_context is not None and run.messages[0].role == Role.SYSTEM:
            notes = active_context.refresh_repo_memory().rendered
            _refresh_system_message(run, with_current_notes(run.messages[0].content, notes))
        return run

    agent_config.system_prompt = system_prompt or render_task_system_prompt(
        task,
        tools,
        sandbox_config,
        repo_path=repo_path,
        context_engine=active_context,
        prompt_scope=prompt_scope,
        report_schema=report_schema,
        discover_extensions=discover_extensions,
        sandbox_persists=sandbox_persists,
        sandbox_preview=sandbox_preview,
        task_guidance=task_guidance,
    )
    if system_prompt is None:
        agent_config.system_prompt += connections_note
    if instructions and instructions.strip() and system_prompt is None:
        agent_config.system_prompt += APP_INSTRUCTIONS_HEADER + instructions.strip()
    if dev_session is not None:
        run = dev_session.prepare_next_run(
            task, config=agent_config, run_id=run_id, images=task_images
        )
        # Only a renewed prompt has an earlier one to replace.
        _refresh_system_message(run, agent_config.system_prompt)
        return run
    run_kwargs: dict[str, Any] = {
        "task": task,
        "repo_path": repo_path,
        "config": agent_config,
        "task_images": list(task_images or ()),
    }
    if run_id is not None:
        run_kwargs["id"] = run_id
    return AgentRun(**run_kwargs)


class ImageInputUnsupportedError(ValueError):
    """Raised when a task carries images but the selected model cannot read them."""


async def _ensure_image_support(
    llm: LLMProvider,
    agent_config: AgentConfig,
    task_images: list[ImageContent] | None,
) -> None:
    if not task_images:
        return
    caps = query_provider_capabilities(llm, agent_config.model)
    if caps.vision:
        return
    await llm.close()
    msg = (
        f"Model '{agent_config.model}' on provider '{agent_config.provider}' does not accept "
        "images. Choose a vision-capable model, or, if it can read images, add "
        "`vision = true` to its `capabilities` in agent-forge.toml."
    )
    raise ImageInputUnsupportedError(msg)


async def run_agent_task(
    task: str,
    repo_path: str,
    cfg: ForgeConfig,
    agent_config: AgentConfig,
    provider_name: str,
    api_key: str,
    *,
    run_id: str | None = None,
    prompt_scope: str | None = None,
    report_schema: str | None = None,
    discover_extensions: bool = True,
    event_bus: EventBus | None = None,
    emit_lifecycle: bool = True,
    cancellation_token: Any = None,
    completion_contract: Any = None,
    context_engine: ContextEngine | None = None,
    dev_session: DevSession | None = None,
    approval_gate: Any = None,
    on_sandbox_started: Callable[[Sandbox], None] | None = None,
    post_run_hook: PostRunHook | None = None,
    tools_factory: Callable[[], ToolRegistry] | None = None,
    sandbox_factory: Callable[[SandboxConfig], Sandbox] | None = None,
    provider_factory: Callable[[str, str], LLMProvider] | None = None,
    react_loop_fn: Any = None,
    stream_tokens: bool = False,
    verification: VerificationWorkspace | None = None,
    task_images: list[ImageContent] | None = None,
    warm_sandbox: WarmSandbox | None = None,
    system_prompt: str | None = None,
    journal_factory: Callable[[str], Any] | None = None,
    task_guidance: str | None = None,
    instructions: str | None = None,
    renew_prompt: bool = False,
    connections: ConnectionOptions | None = None,
    notes_folder: str | None = None,
) -> AgentRun:
    """Compose dependencies and execute an agent task via :func:`execute_agent_run`.

    Pass *journal_factory* to choose where the run's journal lives: it gets the
    run id and returns a :class:`RunJournal` (the public ``SessionStore`` seam).

    Pass *warm_sandbox* from an interactive session to reuse one sandbox across
    turns: the turn borrows it instead of starting and stopping its own.

    Pass an entered :class:`VerificationWorkspace` as *verification* and its
    ``workspace`` as *repo_path* to check the patch on a clean checkout.
    Pass *task_images* to attach images to the task's user message; the
    selected model must declare the ``vision`` capability. Pass *system_prompt*
    to replace the rendered coding-agent prompt, for a session with its own role.
    Pass *task_guidance* to replace the opening coding guidance (as a profile
    does), and *instructions* to add an app's own instructions after the rules.
    *renew_prompt* writes a new system prompt for a session that carries another
    role's, instead of keeping the one it has. Pass *connections* to let the agent
    use the services the user connected; without it the run has none. Pass
    *notes_folder*, the user's own folder, to read the project's notes from there when
    *repo_path* is a copy, and to let the agent suggest notes the user can keep.

    Raises:
        ImageInputUnsupportedError: *task_images* is set and the model cannot read images.
    """
    if tools_factory is None:
        from agent_forge.tools import create_default_registry as default_tools_factory

        tools = default_tools_factory()
    else:
        tools = tools_factory()

    attach_skill_tool(cfg, tools, repo_path)
    from agent_forge.tools.web import attach_web_tools

    attach_web_tools(cfg, tools, enabled=agent_config.web_tools)
    from agent_forge.connections import attach_connections

    connection_session = await attach_connections(cfg, tools, connections, repo_path)
    mcp_manager = await _attach_mcp_tools(cfg, tools, repo_path)
    borrowed_sandbox = False
    try:
        active_context = (
            context_engine
            if context_engine is not None
            else _resolve_context_engine_for_config(
                repo_path,
                task,
                cfg,
                agent_config,
                dev_session=dev_session,
            )
        )
        _use_project_notes(tools, active_context, notes_folder)
        sandbox_config = build_sandbox_config(cfg, repo_path=repo_path)
        run_holder: list[AgentRun] = []
        attach_subagent_tool(
            cfg,
            tools,
            repo_path=repo_path,
            sandbox_config=sandbox_config,
            agent_config=agent_config,
            run_holder=run_holder,
            llm_factory=lambda: _build_llm_instance(cfg, provider_name, api_key, provider_factory),
            sandbox_factory=sandbox_factory,
            event_bus=event_bus,
            approval_gate=approval_gate,
            cancellation_token=cancellation_token,
            react_loop_fn=react_loop_fn,
        )
        agent_run = _prepare_agent_run_for_task(
            task,
            repo_path,
            tools,
            sandbox_config,
            agent_config,
            run_id=run_id,
            active_context=active_context,
            prompt_scope=prompt_scope,
            report_schema=report_schema,
            discover_extensions=discover_extensions,
            dev_session=dev_session,
            task_images=task_images,
            sandbox_persists=warm_sandbox is not None,
            sandbox_preview=warm_sandbox is not None and warm_sandbox.previewable,
            system_prompt=system_prompt,
            task_guidance=task_guidance,
            instructions=instructions,
            renew_prompt=renew_prompt,
            connections_note=connection_session.note if connection_session else "",
        )
        run_holder.append(agent_run)

        llm = _build_llm_instance(cfg, provider_name, api_key, provider_factory)
        await _ensure_image_support(llm, agent_config, task_images)

        # On record before any factory or sandbox runs a host program for this project.
        sandbox_can_write(repo_path)
        if warm_sandbox is not None:
            from agent_forge.sandbox.warm import WARM_TERMINAL_SESSION_MAX_SECONDS

            sandbox_config.session_max_duration_seconds = WARM_TERMINAL_SESSION_MAX_SECONDS
            sandbox = await warm_sandbox.acquire(repo_path, sandbox_config, sandbox_factory)
            borrowed_sandbox = True
        elif sandbox_factory is None:
            from agent_forge.sandbox.factory import create_sandbox as default_sandbox_factory

            sandbox = default_sandbox_factory(sandbox_config)
        else:
            sandbox = sandbox_factory(sandbox_config)

        verify = None
        if verification is not None:
            workspace = verification

            async def verify() -> Any:
                return await workspace.verify(
                    sandbox_config, sandbox, sandbox_factory=sandbox_factory
                )

        result_run = await execute_agent_run(
            agent_run,
            sandbox_config,
            llm,
            tools,
            sandbox,
            verify=verify,
            base_revision=verification.base_revision if verification is not None else "",
            verify_command=verification.own_command if verification is not None else None,
            event_bus=event_bus,
            emit_lifecycle=emit_lifecycle,
            cancellation_token=cancellation_token,
            completion_contract=completion_contract,
            approval_gate=approval_gate,
            context_engine=active_context,
            on_sandbox_started=on_sandbox_started,
            post_run_hook=post_run_hook,
            react_loop_fn=react_loop_fn,
            stream_tokens=stream_tokens,
            manage_sandbox=warm_sandbox is None,
            journal=journal_factory(agent_run.id) if journal_factory is not None else None,
        )
        if dev_session is not None:
            dev_session.record_turn(
                prompt=task,
                run=result_run,
                context_engine=active_context,
            )
        return result_run
    finally:
        if borrowed_sandbox and warm_sandbox is not None:
            warm_sandbox.release()
        if connection_session is not None:
            await connection_session.close()
        if mcp_manager is not None:
            await mcp_manager.close()
