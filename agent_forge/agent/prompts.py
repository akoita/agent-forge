"""System prompt templates for the agent."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_forge.agent.guidelines import format_guidelines
from agent_forge.sandbox.base import parse_published_port
from agent_forge.workspace_root import DEFAULT_WORKSPACE_ROOT, normalize_root, workspace_root

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_forge.llm.base import ToolDefinition

# The default task guidance. A profile's ``task_guidance`` replaces it, so the
# template itself stays task-neutral (#291).
CODING_TASK_GUIDANCE = (
    "You are an autonomous coding agent. You are given a coding task and a "
    "workspace containing a code repository."
)

_SYSTEM_PROMPT_TEMPLATE = """\
You are Agent Forge. {task_guidance}

## Rules
{rules}

{guidelines}## Sandbox
- Backend: {sandbox_backend}
- Runtime image: {sandbox_image}
- Network: {network_status}{toolchains_section}
- Files: {files_status}
- Max shell command timeout: {command_timeout_seconds}s{published_ports_section}

{workspace_facts}{repo_context}

## Task
{task_description}"""


_CHECK_STATUS = (
    "Run each check so its own exit status is the command's status: do not pipe it "
    "into tail or head, and do not append `; echo` after it."
)


def _format_rules(
    tool_names: set[str], network_rule: str, workspace_root: str, *, verify_rule: bool
) -> str:
    """Number the default prompt's rules, leaving out ones that do not apply."""
    edit_rule = "Make small, focused changes. "
    if "apply_patch" in tool_names:
        edit_rule += "Prefer apply_patch for multi-file or precondition-checked edits; "
        edit_rule += "do not rewrite entire files unnecessarily."
    else:
        edit_rule += "Do not rewrite entire files unnecessarily."
    check_rule = (
        f"After making changes, verify they work (e.g., run tests or linters). {_CHECK_STATUS}"
        if verify_rule
        else _CHECK_STATUS
    )
    rules = [
        *(
            [
                "Before anything else, check the skills listed under activate_skill. "
                "If one matches the task, load it and follow it."
            ]
            if "activate_skill" in tool_names
            else []
        ),
        "Always read relevant files before making changes.",
        edit_rule,
        check_rule,
        "If you encounter an error, analyze it and try a different approach.",
        "When the task is complete, provide a summary of what you changed and why.",
        network_rule,
        f"Stay within the {workspace_root} directory.",
    ]
    return "\n".join(f"{i}. {rule}" for i, rule in enumerate(rules, start=1))


def _format_tool_descriptions(tool_definitions: list[ToolDefinition]) -> str:
    """Format tool definitions into a readable list for system prompts."""
    tool_lines: list[str] = []
    for td in tool_definitions:
        props: dict[str, dict[str, object]] = td.parameters.get("properties", {})  # type: ignore[assignment]
        params = ", ".join(f"{k}: {v.get('type', 'any')}" for k, v in props.items())
        tool_lines.append(f"- **{td.name}**({params}) — {td.description}")
    return "\n".join(tool_lines)


def _format_network_rule(network_enabled: bool, network_egress: str = "") -> tuple[str, str]:
    """Return (network_rule, network_status) for the sandbox's network mode."""
    if network_egress:
        return (
            "Network access goes through an enforced egress proxy, so only these hosts "
            f"are reachable ({network_egress}). Other hosts get HTTP 403, and tools must "
            "honour HTTP_PROXY/HTTPS_PROXY (pip, npm, cargo, go and curl do). A tool that "
            "ignores those variables, such as Maven or Gradle, needs the proxy in its own "
            "settings: take the host, port, user and password from HTTPS_PROXY. The sandbox "
            "has no direct route and usually no DNS, so a program that ignores the proxy fails "
            "with an unknown-host, name-resolution or connection error even for an allowed host. "
            "That includes child processes a build tool starts, which may not inherit its "
            "proxy settings. Use the network only when the task needs it, such as installing "
            "dependencies.",
            f"proxied ({network_egress})",
        )
    if network_enabled:
        return (
            "Network access is enabled in this sandbox. Use it only when required for "
            "the task, such as installing dependencies or fetching remote resources.",
            "enabled",
        )
    return (
        "The sandbox network is off. Do not try to reach the internet or external services "
        "directly. Builds can still use dependencies already in the host's read-only caches. "
        "If the task needs the network, for example to install dependencies, call "
        "request_sandbox_permission when that tool is available, so the user can open it; "
        "otherwise explain what you need.",
        "disabled",
    )


def _files_status(root: str) -> str:
    """What the agent may write, so it can configure any build tool itself (#665)."""
    return (
        f"write only in {root}, $HOME and the temp directory. The temp directory may be "
        "emptied after each command, so keep a file that a later command reads, such as a "
        "log, in a folder under $HOME. The rest, including "
        "toolchains and package caches mounted from the host, is read-only. When a tool "
        "writes to a fixed home or cache folder, point it at a folder under $HOME. When "
        "a tool the task needs is missing, ask the user to install it."
    )


def _workspace_fact(root: str) -> str:
    where = (
        f"{root} is a live mount of the task's folder on the host, not a copy."
        if root == DEFAULT_WORKSPACE_ROOT
        else f"{root} is the task's folder on the host itself, not a copy."
    )
    return (
        f"- {where} Your edits land there immediately, and the user's editor reads the "
        "same files. There is nothing to sync, push or pull for the user to see them."
    )


def _format_workspace_facts(
    sandbox_backend: str,
    network_enabled: bool,
    published_ports: Sequence[str] | None,
    *,
    sandbox_persists: bool = False,
    sandbox_preview: bool = False,
    workspace_dir: str | None = None,
) -> str:
    """Describe where edits land and what the user can reach, so the agent never guesses."""
    root = workspace_dir or workspace_root()
    # Only the macOS sandbox works on the real folder path, and only it blocks
    # listening until the port is published or the user allows servers (#500).
    on_macos = sandbox_backend == "seatbelt" or root != DEFAULT_WORKSPACE_ROOT
    bind_to = "127.0.0.1" if on_macos else "0.0.0.0"  # noqa: S104 - prompt text
    lines = [
        "## Where Your Work Lands",
        _workspace_fact(root),
        f"- Your commands run inside the {sandbox_backend} sandbox, not on the user's machine. "
        "The user can run commands in their own terminal.",
    ]
    if sandbox_persists:
        lines.append(
            "- This sandbox stays up between turns of this conversation. A server or "
            "watcher you start in the background keeps running after your turn ends, "
            "until the conversation closes or sits idle. Check whether one is already "
            "running before you start it again."
        )
    ports = [p.strip() for p in (published_ports or ()) if p and p.strip()]
    if ports and network_enabled:
        urls: list[str] = []
        for spec in ports:
            try:
                mapping = parse_published_port(spec)
            except ValueError:
                continue
            urls.append(
                f"container port {mapping.container_port} -> http://localhost:{mapping.host_port}"
            )
        if urls:
            lines.append(
                "- The user can reach these ports from their machine: "
                + "; ".join(urls)
                + f". A server must listen on {bind_to} to be reachable."
            )
    elif sandbox_preview:
        lines.append(
            "- The user can open any server you start here in Studio: its port appears "
            "in the status bar and opens in a preview pane beside the code. Bind to "
            f"{'127.0.0.1' if on_macos else '0.0.0.0 or 127.0.0.1'} inside the sandbox, "
            "tell the user the port, and do not "
            "tell them to run the server themselves. Start servers with shell_start, not "
            "nohup or '&', so the user can read their logs and stop them from Studio."
        )
        if on_macos:
            lines.append(
                "- This macOS sandbox lets servers listen only after the user agrees. If "
                "binding a port fails with 'Operation not permitted', call "
                "request_sandbox_permission with mode 'local_servers', then retry. Never "
                "bind 0.0.0.0, so the server stays off the user's network."
            )
    else:
        lines.append(
            "- No sandbox port is reachable from the user's machine. A server you start "
            "here cannot be opened in the user's browser. Say so plainly, and offer the "
            "command they can run in their own terminal instead."
        )
    lines.append(
        "- If the user reports something you cannot explain, such as a file that looks "
        "empty to them, report what you observe and say you do not know the cause. "
        "Do not invent facts about the environment."
    )
    return "\n".join(lines)


def _format_repo_context(
    repo_instructions: str | None,
    repo_map: str | None,
    repo_memory: str | None = None,
) -> str:
    blocks = [
        block.strip()
        for block in (repo_instructions, repo_memory, repo_map)
        if block and block.strip()
    ]
    if not blocks:
        return ""
    return "\n\n" + "\n\n".join(blocks)


def render_system_prompt(
    template: str,
    task: str,
    tool_definitions: list[ToolDefinition],
    *,
    sandbox_backend: str = "docker",
    sandbox_image: str = "agent-forge-sandbox:latest",
    network_enabled: bool = False,
    network_egress: str = "",
    command_timeout_seconds: int = 300,
    published_ports: Sequence[str] | None = None,
    repo_instructions: str | None = None,
    repo_map: str | None = None,
    repo_memory: str | None = None,
    scoped_instructions: str | None = None,
    prompt_scope: str | None = None,
    extension_prompts: list[str] | None = None,
    workspace_dir: str | None = None,
    sandbox_persists: bool = False,
    sandbox_preview: bool = False,
    verify_rule: bool = True,
    guidelines: bool = True,
    toolchains: str = "",
    **template_vars: object,
) -> str:
    """Render a system prompt template with runtime context and extensions."""
    network_rule, network_status = _format_network_rule(network_enabled, network_egress)
    root = normalize_root(workspace_dir or workspace_root())
    if "{rules}" in template:
        template_vars["rules"] = _format_rules(
            {td.name for td in tool_definitions}, network_rule, root, verify_rule=verify_rule
        )
    format_vars: dict[str, object] = {
        "tool_descriptions": _format_tool_descriptions(tool_definitions),
        "sandbox_backend": sandbox_backend,
        "sandbox_image": sandbox_image,
        "guidelines": format_guidelines() + "\n\n" if guidelines else "",
        "network_rule": network_rule,
        "network_status": network_status,
        "command_timeout_seconds": command_timeout_seconds,
        "toolchains_section": f"\n- Toolchains: {toolchains}" if toolchains else "",
        "files_status": _files_status(root),
        "repo_context": _format_repo_context(repo_instructions, repo_map, repo_memory),
        "task_description": task,
        "workspace_root": root,
        **template_vars,
    }
    if "{workspace_facts}" in template:
        format_vars["workspace_facts"] = _format_workspace_facts(
            sandbox_backend,
            network_enabled,
            published_ports,
            sandbox_persists=sandbox_persists,
            sandbox_preview=sandbox_preview,
            workspace_dir=root,
        )
    if "{published_ports_section}" in template:
        ports_list = [p.strip() for p in (published_ports or ()) if p and p.strip()]
        format_vars["published_ports_section"] = (
            f"\n- Published ports: {', '.join(ports_list)}" if ports_list else ""
        )

    prompt = template.format(**format_vars)

    if scoped_instructions and scoped_instructions.strip():
        prompt += f"\n\n{scoped_instructions.strip()}"

    if prompt_scope:
        prompt += f"\n\n## Profile Scope\n{prompt_scope}"

    if extension_prompts:
        prompt += "\n\n## Extension Prompts"
        for fragment in extension_prompts:
            prompt += f"\n{fragment}"

    return prompt


def build_system_prompt(
    task: str,
    tool_definitions: list[ToolDefinition],
    *,
    sandbox_backend: str = "docker",
    sandbox_image: str = "agent-forge-sandbox:latest",
    network_enabled: bool = False,
    network_egress: str = "",
    command_timeout_seconds: int = 300,
    published_ports: Sequence[str] | None = None,
    repo_instructions: str | None = None,
    repo_map: str | None = None,
    repo_memory: str | None = None,
    scoped_instructions: str | None = None,
    prompt_scope: str | None = None,
    extension_prompts: list[str] | None = None,
    workspace_dir: str | None = None,
    sandbox_persists: bool = False,
    sandbox_preview: bool = False,
    verify_rule: bool = True,
    guidelines: bool = True,
    task_guidance: str | None = None,
    toolchains: str = "",
) -> str:
    """Render the system prompt with tool descriptions and task.

    *task_guidance* says what kind of task this is, usually from the profile;
    it defaults to :data:`CODING_TASK_GUIDANCE`.

    ``verify_rule=False`` drops the instruction to verify changes, for models
    that check their own work unprompted (#508). The harness's own final
    verification runs either way. ``guidelines=False`` drops the shared guidelines,
    only to measure what they change.
    """
    return render_system_prompt(
        _SYSTEM_PROMPT_TEMPLATE,
        task,
        tool_definitions,
        sandbox_backend=sandbox_backend,
        sandbox_image=sandbox_image,
        network_enabled=network_enabled,
        network_egress=network_egress,
        command_timeout_seconds=command_timeout_seconds,
        published_ports=published_ports,
        repo_instructions=repo_instructions,
        repo_map=repo_map,
        repo_memory=repo_memory,
        scoped_instructions=scoped_instructions,
        prompt_scope=prompt_scope,
        extension_prompts=extension_prompts,
        workspace_dir=workspace_dir,
        sandbox_persists=sandbox_persists,
        sandbox_preview=sandbox_preview,
        verify_rule=verify_rule,
        guidelines=guidelines,
        task_guidance=(task_guidance or "").strip() or CODING_TASK_GUIDANCE,
        toolchains=toolchains,
    )


_HOSTED_SYSTEM_PROMPT_TEMPLATE = """\
You are Agent Forge running a hosted coding agent task.

## Output
This run's result is a JSON report at .agent-forge/report.json. Write it with \
write_file once the work is done; the service reads that file to finish the run, \
and a run without it fails.

## Report Schema ({report_schema})
The report has these top-level fields:
- "schema_version": exactly "{report_schema}"
- "run_id": the run identifier (use the task description for reference)
- "summary": a brief natural-language overall assessment

Optional report fields: confidence, benchmark_id, target, provenance

The active profile or the extension instructions below may require more fields.

## Rules
1. Always read relevant files before making changes.
2. Make small, focused changes. Do not rewrite entire files unnecessarily.
3. Follow all scope and modification constraints specified in the task or profile.
4. {network_rule}
5. Stay within the {workspace_root} directory.

{guidelines}## Sandbox
- Backend: {sandbox_backend}
- Runtime image: {sandbox_image}
- Network: {network_status}{toolchains_section}
- Files: {files_status}
- Max shell command timeout: {command_timeout_seconds}s{published_ports_section}{repo_context}

## Task
{task_description}"""


def build_hosted_system_prompt(
    task: str,
    tool_definitions: list[ToolDefinition],
    *,
    report_schema: str = "agent-forge-report-v1",
    sandbox_backend: str = "docker",
    sandbox_image: str = "agent-forge-sandbox:latest",
    network_enabled: bool = False,
    network_egress: str = "",
    command_timeout_seconds: int = 300,
    published_ports: Sequence[str] | None = None,
    repo_instructions: str | None = None,
    repo_map: str | None = None,
    repo_memory: str | None = None,
    scoped_instructions: str | None = None,
    prompt_scope: str | None = None,
    extension_prompts: list[str] | None = None,
    workspace_dir: str | None = None,
    toolchains: str = "",
) -> str:
    """Render the hosted system prompt with structured report emission."""
    return render_system_prompt(
        _HOSTED_SYSTEM_PROMPT_TEMPLATE,
        task,
        tool_definitions,
        sandbox_backend=sandbox_backend,
        sandbox_image=sandbox_image,
        network_enabled=network_enabled,
        network_egress=network_egress,
        command_timeout_seconds=command_timeout_seconds,
        published_ports=published_ports,
        repo_instructions=repo_instructions,
        repo_map=repo_map,
        repo_memory=repo_memory,
        scoped_instructions=scoped_instructions,
        prompt_scope=prompt_scope,
        extension_prompts=extension_prompts,
        workspace_dir=workspace_dir,
        report_schema=report_schema,
        toolchains=toolchains,
    )
