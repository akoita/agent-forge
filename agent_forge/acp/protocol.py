"""Agent Client Protocol (ACP) JSON-RPC 2.0 message helpers and event mappers."""

from __future__ import annotations

import base64
import binascii
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

from agent_forge import __version__
from agent_forge.acp.model_options import model_option_meta
from agent_forge.acp.session_admin import kept_turn_cards
from agent_forge.acp.turn_roles import AGENT_ROLE, turn_role
from agent_forge.agent.models import RunState
from agent_forge.agent.permission_levels import DEFAULT_PERMISSION_LEVEL, PERMISSION_LEVEL_INFO
from agent_forge.agent.run_limits import strip_note
from agent_forge.config import ForgeConfig, MCPServerSettings, provider_models
from agent_forge.llm.base import ImageContent, Role

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_forge.agent.session import DevSession
    from agent_forge.orchestration.event_stream import StreamEvent

ACP_PROTOCOL_VERSION = 1
AGENT_INFO: dict[str, str] = {
    "name": "agent-forge",
    "title": "Agent Forge",
    "version": __version__,
}

JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32603

ACP_MODES: tuple[dict[str, str], ...] = (
    {
        "id": "code",
        "name": "Code",
        "description": "Standard tool-calling loop; the Access level decides what asks.",
    },
    {
        "id": "code_mode",
        "name": "Code Mode",
        "description": "Programmatic sandbox orchestration via search_tools and execute_code.",
    },
    {
        "id": "ask",
        "name": "Ask / Read-Only",
        "description": "Deny mutating tool calls so edits require an explicit mode change.",
    },
    {
        "id": "plan",
        "name": "Plan",
        "description": "Read-only: the agent writes a plan you can edit and comment on first.",
    },
)

#: Mode ids older clients may still send; "auto" maps to the Full access level.
LEGACY_MODE_IDS: frozenset[str] = frozenset({"auto"})

ACP_MODE_IDS: frozenset[str] = frozenset(item["id"] for item in ACP_MODES)

ACP_AVAILABLE_COMMANDS: tuple[dict[str, Any], ...] = (
    {"name": "diff", "description": "Inspect workspace Git status and diff."},
    {"name": "undo", "description": "Roll back edits from the previous turn."},
    {
        "name": "memory",
        "description": "List, add, or clear entries in .agent-forge/memory.md.",
        "input": {"hint": "list | add <note> | clear"},
    },
    {
        "name": "apply",
        "description": "Integrate a subagent worker branch into the workspace.",
        "input": {"hint": "<branch>"},
    },
    {"name": "subagents", "description": "Inspect active or completed subagent runs."},
    {
        "name": "super",
        "description": "Route, inspect, approve, or integrate Super-Agent project tickets.",
        "input": {"hint": "run <goal> | status | inbox | approve <id> | reject <id> | integrate"},
    },
)

_TOOL_KINDS: dict[str, str] = {
    "read_file": "read",
    "list_directory": "search",
    "search_codebase": "search",
    "git_diff": "read",
    "write_file": "edit",
    "edit_file": "edit",
    "apply_patch": "edit",
    "run_shell": "execute",
    "shell_start": "execute",
    "shell_poll": "execute",
    "shell_write": "execute",
    "shell_cancel": "execute",
    "git_commit": "execute",
    "git_create_branch": "execute",
    "create_pr": "execute",
    "search_tools": "search",
    "execute_code": "execute",
    "spawn_subagent": "other",
}


def build_agent_capabilities() -> dict[str, Any]:
    """Return ACP ``agentCapabilities`` advertised during ``initialize``."""
    return {
        "loadSession": True,
        "promptCapabilities": {
            "embeddedContext": True,
            "image": True,
            "audio": False,
        },
        "mcpCapabilities": {
            "http": True,
            "sse": True,
        },
        "sessionCapabilities": {
            "list": {},
        },
    }


def build_session_modes(current_mode_id: str) -> dict[str, Any]:
    """Build ACP ``SessionModeState`` payload for ``session/new`` and ``session/load``."""
    mode = current_mode_id if current_mode_id in ACP_MODE_IDS else "code"
    return {
        "availableModes": [dict(item) for item in ACP_MODES],
        "currentModeId": mode,
    }


def model_providers(cfg: ForgeConfig) -> dict[str, list[str]]:
    """Map each configured model id to the providers that serve it.

    Studio lists every provider's default model and every model profile in one
    picker. Picking one must also switch the provider, or the request goes to
    the wrong API (for example an OpenRouter model id sent to Gemini).

    Args:
        cfg: Loaded configuration.

    Returns:
        Model id to provider names, in configuration order.
    """
    mapping: dict[str, list[str]] = {}

    def _add(model: str, provider: str) -> None:
        cleaned = model.strip()
        if not cleaned or not provider:
            return
        providers = mapping.setdefault(cleaned, [])
        if provider not in providers:
            providers.append(provider)

    _add(cfg.agent.default_model, cfg.agent.default_provider)
    for prov_name, prov in cfg.providers.items():
        for model in provider_models(prov_name, prov):
            _add(model, prov_name)
    for profile in cfg.model_profiles.values():
        _add(profile.model, profile.provider)
    return mapping


def _model_select_options(
    cfg: ForgeConfig, current_model: str, current_provider: str = ""
) -> list[dict[str, Any]]:
    """List model choices, each labeled with the provider that serves it.

    The label names the provider so that, for example, Claude through
    OpenRouter is not mistaken for Claude through the Anthropic API. ``_meta``
    adds the company and price, so a client can group the choices.
    """
    from agent_forge.observability.cost import build_pricing_overrides

    seen: set[str] = set()
    options: list[dict[str, Any]] = []
    overrides = build_pricing_overrides(cfg)

    def _add(value: str, provider: str, description: str) -> None:
        cleaned = value.strip()
        if not cleaned or cleaned in seen:
            return
        seen.add(cleaned)
        label = f"{cleaned} · {provider}" if provider else cleaned
        options.append(
            {
                "value": cleaned,
                "name": label,
                "description": description,
                "_meta": model_option_meta(cleaned, provider, overrides),
            }
        )

    providers = model_providers(cfg)
    current = current_model.strip()
    if current:
        # Label the active model with the provider requests actually go to.
        _add(current, current_provider, "Active session model")
    for model, owners in providers.items():
        _add(model, owners[0], f"Provider: {owners[0]}")
    return options


EFFORT_LEVELS: dict[str, tuple[str, str]] = {
    "default": ("Default", "The model's own default, or agent.reasoning_effort when set"),
    "low": ("Low", "Fast and cheap, for simple edits and questions"),
    "medium": ("Medium", "Balanced"),
    "high": ("High", "More reasoning for hard or unfamiliar tasks"),
}
"""Effort levels offered in Studio, sent as ``reasoning_effort`` (issue #504)."""


def build_session_config_options(
    *,
    mode_id: str,
    provider: str,
    model: str,
    execution_mode: str,
    config: ForgeConfig,
    permission_level: str = DEFAULT_PERMISSION_LEVEL,
    reasoning_effort: str = "",
) -> list[dict[str, Any]]:
    """Build ACP ``SessionConfigOption`` descriptors reflecting current session settings."""
    provider_options = [{"value": name, "name": name} for name in config.providers]
    if provider and provider not in config.providers:
        provider_options.insert(0, {"value": provider, "name": provider})
    return [
        {
            "id": "mode",
            "name": "Mode",
            "description": "How the agent works: code, Code Mode or read-only.",
            "category": "mode",
            "type": "select",
            "currentValue": mode_id if mode_id in ACP_MODE_IDS else "code",
            "options": [
                {
                    "value": item["id"],
                    "name": item["name"],
                    "description": item["description"],
                }
                for item in ACP_MODES
            ],
        },
        {
            "id": "access",
            "name": "Access",
            "description": "What the agent may do without asking. Every level stays sandboxed.",
            "category": "other",
            "type": "select",
            "currentValue": permission_level,
            "options": [
                {"value": level, "name": name, "description": description}
                for level, (name, description) in PERMISSION_LEVEL_INFO.items()
            ],
        },
        {
            "id": "model",
            "name": "Model",
            "description": "LLM model identifier used for subsequent turns.",
            "category": "model",
            "type": "select",
            "currentValue": model,
            "options": _model_select_options(config, model, provider),
        },
        {
            "id": "effort",
            "name": "Effort",
            "description": "How much the model reasons before it acts. Raise it for hard tasks.",
            "category": "thought_level",
            "type": "select",
            "currentValue": reasoning_effort if reasoning_effort in EFFORT_LEVELS else "default",
            "options": [
                {"value": value, "name": name, "description": description}
                for value, (name, description) in EFFORT_LEVELS.items()
            ],
        },
        {
            "id": "provider",
            "name": "Provider",
            "description": "Configured LLM provider adapter.",
            "category": "other",
            "type": "select",
            "currentValue": provider,
            "options": provider_options,
        },
        {
            "id": "execution_mode",
            "name": "Execution",
            "description": "Standard tool-calling loop or sandboxed Code Mode.",
            "category": "other",
            "type": "select",
            "currentValue": execution_mode,
            "options": [
                {"value": "tool_calling", "name": "Tool Calling"},
                {"value": "code_mode", "name": "Code Mode"},
            ],
        },
    ]


def build_available_commands_update(
    session_id: str, extra: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Build an ACP ``available_commands_update`` notification payload.

    *extra* adds commands after the built-in ones, such as the folder's skills.
    """
    commands = [dict(item) for item in ACP_AVAILABLE_COMMANDS] + list(extra or [])
    return _update_payload(
        session_id,
        {"sessionUpdate": "available_commands_update", "availableCommands": commands},
    )


def build_config_option_update(
    session_id: str,
    config_options: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build an ACP ``config_option_update`` notification payload."""
    return _update_payload(
        session_id,
        {"sessionUpdate": "config_option_update", "configOptions": config_options},
    )


def build_current_mode_update(session_id: str, mode_id: str) -> dict[str, Any]:
    """Build an ACP ``current_mode_update`` notification payload."""
    return _update_payload(
        session_id,
        {"sessionUpdate": "current_mode_update", "currentModeId": mode_id},
    )


def build_plan_update(session_id: str, entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Build a normalized ACP ``plan`` notification payload."""
    normalized: list[dict[str, str]] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content", "")).strip()
        if not content:
            continue
        priority = str(item.get("priority", "medium")).lower()
        status = str(item.get("status", "pending")).lower()
        normalized.append(
            {
                "content": content,
                "priority": priority if priority in {"high", "medium", "low"} else "medium",
                "status": status
                if status in {"pending", "in_progress", "completed"}
                else "pending",
            }
        )
    return _update_payload(session_id, {"sessionUpdate": "plan", "entries": normalized})


def build_super_plan_update(session_id: str, tickets: Sequence[Any]) -> dict[str, Any]:
    """Map Super-Agent tickets into a standard ACP ``plan`` notification payload."""
    entries: list[dict[str, Any]] = []
    for ticket in tickets:
        state_val = ticket.state.value if hasattr(ticket.state, "value") else str(ticket.state)
        risk_val = (
            ticket.risk_level.value
            if hasattr(ticket.risk_level, "value")
            else str(ticket.risk_level)
        )
        if state_val in {"integrated", "ready_for_review"}:
            plan_status = "completed"
        elif state_val in {"dispatched", "verifying"}:
            plan_status = "in_progress"
        else:
            plan_status = "pending"
        entries.append(
            {
                "content": f"[{ticket.ticket_id}] ({state_val}) {ticket.title}",
                "priority": risk_val,
                "status": plan_status,
            }
        )
    return build_plan_update(session_id, entries)


def make_response(req_id: int | str | None, result: dict[str, Any]) -> dict[str, Any]:
    """Build a JSON-RPC 2.0 success response object."""
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def make_error(
    req_id: int | str | None,
    code: int,
    message: str,
    data: Any = None,
) -> dict[str, Any]:
    """Build a JSON-RPC 2.0 error response object."""
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def make_notification(method: str, params: dict[str, Any]) -> dict[str, Any]:
    """Build a JSON-RPC 2.0 notification object (no ``id``)."""
    return {"jsonrpc": "2.0", "method": method, "params": params}


def make_request(req_id: int | str, method: str, params: dict[str, Any]) -> dict[str, Any]:
    """Build an outbound JSON-RPC 2.0 request object."""
    return {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}


_READ_TOKENS = frozenset({"read", "get", "list", "search", "find", "fetch", "inspect", "view"})
_EDIT_TOKENS = frozenset({"write", "edit", "patch", "delete", "create", "update", "remove"})
_EXEC_TOKENS = frozenset({"shell", "exec", "execute", "run"})


def classify_tool_kind(tool_name: str) -> str:
    """Map an Agent Forge or MCP tool name to an ACP tool kind label."""
    if tool_name in _TOOL_KINDS:
        return _TOOL_KINDS[tool_name]
    tokens = {tok for tok in re.split(r"[^a-z0-9]+", tool_name.lower()) if tok}
    if tokens & _READ_TOKENS:
        return "read"
    if tokens & _EDIT_TOKENS:
        return "edit"
    if tokens & _EXEC_TOKENS:
        return "execute"
    return "other"


#: Titles for the context Studio attaches under ``agentforge:`` URIs.
_CONTEXT_TITLES = {
    "terminal": "Terminal output",
    "problems": "Problems in the editor",
    "changes": "Changes not reviewed yet",
    "receipt": "Receipt of turn",
}


def _workspace_path(uri: str, cwd: str | None) -> tuple[str, str] | None:
    """``(relative path, fragment)`` for a ``file://`` URI inside *cwd*."""
    if not cwd or not uri.startswith("file://"):
        return None
    path, _, fragment = unquote(uri[len("file://") :]).partition("#")
    root = Path(cwd).resolve()
    try:
        rel = Path(path).resolve().relative_to(root).as_posix()
    except (OSError, ValueError):
        return None
    if path.endswith("/") and rel != ".":
        rel += "/"
    return rel, fragment


def _describe_lines(fragment: str) -> str:
    """``"line 4"`` or ``"lines 4-9"`` from a ``L4`` or ``L4-L9`` fragment."""
    match = re.fullmatch(r"L(\d+)(?:-L?(\d+))?", fragment)
    if not match:
        return ""
    start, end = match.group(1), match.group(2)
    return f"lines {start}-{end}" if end and end != start else f"line {start}"


def _extract_resource_link(block: dict[str, Any], cwd: str | None = None) -> str:
    uri = str(block.get("uri", "")).strip()
    name = str(block.get("name", "")).strip()
    desc = str(block.get("description", "")).strip()
    local = _workspace_path(uri, cwd)
    if local is not None:
        rel, fragment = local
        where = _describe_lines(fragment)
        kind = "folder" if rel.endswith("/") or rel == "." else "file"
        header = f"[Attached {kind}: {rel}{f', {where}' if where else ''}]"
        if name and name not in (rel, rel.rstrip("/")):
            header = f"[Attached {name} in {rel}{f', {where}' if where else ''}]"
        return f"{header}\n{desc}".strip() if desc else header
    header = f"[resource_link: {name or uri}]"
    if uri and name and uri != name:
        header = f"[resource_link: {name} ({uri})]"
    return f"{header}\n{desc}".strip() if desc else header


def _extract_resource(res: dict[str, Any], cwd: str | None = None) -> str:
    uri = str(res.get("uri", ""))
    text = str(res.get("text", ""))
    local = _workspace_path(uri, cwd)
    title = ""
    if local is not None:
        rel, fragment = local
        where = _describe_lines(fragment)
        title = f"Selection from {rel}{f', {where}' if where else ''}"
    elif uri.startswith("agentforge:"):
        kind, _, rest = uri[len("agentforge:") :].lstrip("/").partition("/")
        base = _CONTEXT_TITLES.get(kind, "")
        if base:
            title = f"{base} {unquote(rest)}".strip() if rest else base
    if title and text:
        fence = "````" if "```" in text else "```"
        return f"[Attached {title}]\n{fence}\n{text.rstrip()}\n{fence}"
    return f"[{uri}]\n{text}" if uri and text else text


def _extract_prompt_block(block: Any, cwd: str | None = None) -> str:
    if isinstance(block, str):
        return block
    if not isinstance(block, dict):
        return ""
    btype = str(block.get("type", ""))
    if btype == "text":
        return str(block.get("text", ""))
    if btype == "resource":
        res = block.get("resource")
        if isinstance(res, dict):
            return _extract_resource(res, cwd)
    if btype == "resource_link":
        return _extract_resource_link(block, cwd)
    return ""


def extract_prompt_text(prompt_blocks: Any, cwd: str | None = None) -> str:
    """Extract plain prompt text from an ACP ``prompt`` content block array.

    Args:
        prompt_blocks: The ``prompt`` array of ``session/prompt``.
        cwd: The session folder. Files and selections inside it are named by
            their path relative to it, which is also the agent's view.
    """
    if isinstance(prompt_blocks, str):
        return prompt_blocks.strip()
    if not isinstance(prompt_blocks, list):
        return ""
    parts = [_extract_prompt_block(block, cwd) for block in prompt_blocks]
    return "\n\n".join(part for part in parts if part.strip()).strip()


SUPPORTED_IMAGE_MIME_TYPES: frozenset[str] = frozenset(
    {"image/png", "image/jpeg", "image/gif", "image/webp"}
)
MAX_PROMPT_IMAGES = 8
MAX_PROMPT_IMAGE_BYTES = 5 * 1024 * 1024
"""Per-image ceiling; matches the strictest provider limit (Anthropic, 5 MB)."""
IMAGE_ONLY_PROMPT_TEXT = "See the attached image."


class PromptImageError(ValueError):
    """Raised when an ACP ``image`` prompt block is malformed or too large."""


def extract_prompt_images(prompt_blocks: Any) -> list[ImageContent]:
    """Extract and validate inline ``image`` blocks from an ACP ``prompt`` array.

    Raises:
        PromptImageError: An image has no inline data, an unsupported type, invalid
            base64, or exceeds the count or size limits.
    """
    if not isinstance(prompt_blocks, list):
        return []
    images: list[ImageContent] = []
    for block in prompt_blocks:
        if not isinstance(block, dict) or block.get("type") != "image":
            continue
        mime = str(block.get("mimeType", "")).strip().lower()
        data = str(block.get("data", "")).strip()
        if not data:
            msg = "Image blocks must carry inline base64 data."
            raise PromptImageError(msg)
        if mime not in SUPPORTED_IMAGE_MIME_TYPES:
            allowed = ", ".join(sorted(SUPPORTED_IMAGE_MIME_TYPES))
            msg = f"Unsupported image type {mime or '(none)'!r}. Use one of: {allowed}."
            raise PromptImageError(msg)
        try:
            raw = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError) as exc:
            msg = "Image data is not valid base64."
            raise PromptImageError(msg) from exc
        if len(raw) > MAX_PROMPT_IMAGE_BYTES:
            limit_mb = MAX_PROMPT_IMAGE_BYTES // (1024 * 1024)
            msg = f"Image is {len(raw) / (1024 * 1024):.1f} MB; the limit is {limit_mb} MB."
            raise PromptImageError(msg)
        images.append(ImageContent(mime_type=mime, data=data))
        if len(images) > MAX_PROMPT_IMAGES:
            msg = f"A prompt can carry at most {MAX_PROMPT_IMAGES} images."
            raise PromptImageError(msg)
    return images


def _kv_list_to_dict(raw_items: Any) -> dict[str, str]:
    if isinstance(raw_items, dict):
        return {str(k): str(v) for k, v in raw_items.items()}
    if not isinstance(raw_items, list):
        return {}
    out: dict[str, str] = {}
    for entry in raw_items:
        if isinstance(entry, dict) and "name" in entry:
            out[str(entry["name"])] = str(entry.get("value", ""))
    return out


def translate_acp_mcp_servers(raw_servers: Any) -> dict[str, MCPServerSettings]:
    """Convert ACP ``session/new`` ``mcpServers`` entries into MCPServerSettings."""
    if not isinstance(raw_servers, list):
        return {}
    servers: dict[str, MCPServerSettings] = {}
    for index, entry in enumerate(raw_servers):
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or f"acp-mcp-{index}").strip()
        if not name:
            continue
        srv_type = str(entry.get("type", "stdio")).strip().lower()
        if srv_type in ("http", "sse"):
            url = str(entry.get("url", "")).strip()
            if url:
                servers[name] = MCPServerSettings(
                    transport="http",
                    url=url,
                    headers=_kv_list_to_dict(entry.get("headers")),
                )
        else:
            command = str(entry.get("command", "")).strip()
            if command:
                raw_args = entry.get("args", [])
                args = [str(item) for item in raw_args] if isinstance(raw_args, list) else []
                servers[name] = MCPServerSettings(
                    transport="stdio",
                    command=command,
                    args=args,
                    env=_kv_list_to_dict(entry.get("env")),
                )
    return servers


def map_run_state_to_stop_reason(state: RunState) -> str:
    """Translate terminal :class:`RunState` to an ACP ``stopReason`` string."""
    if state == RunState.CANCELLED:
        return "cancelled"
    if state == RunState.TIMEOUT:
        return "max_turn_requests"
    return "end_turn"


def _tool_output_text(data: dict[str, Any]) -> str:
    output = str(data.get("output", "") or "")
    error = str(data.get("error", "") or "")
    if error and output:
        return f"{output}\n[error] {error}"
    return error or output


def _update_payload(session_id: str, update: dict[str, Any]) -> dict[str, Any]:
    return {"sessionId": session_id, "update": update}


def _extract_locations(raw_locations: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_locations, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_locations:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path", "")).strip()
        if not path:
            continue
        loc: dict[str, Any] = {"path": path}
        line = item.get("line")
        if isinstance(line, int) and not isinstance(line, bool):
            loc["line"] = line
        out.append(loc)
    return out


def _locations_from_arguments(arguments: Any) -> list[dict[str, Any]]:
    if not isinstance(arguments, dict):
        return []
    path = str(arguments.get("path", "")).strip()
    if not path:
        return []
    loc: dict[str, Any] = {"path": path}
    line = arguments.get("line")
    if isinstance(line, int) and not isinstance(line, bool):
        loc["line"] = line
    return [loc]


def _diff_block(raw_diff: Any) -> dict[str, Any] | None:
    if not isinstance(raw_diff, dict):
        return None
    path = str(raw_diff.get("path", "")).strip()
    if not path:
        return None
    old_text = raw_diff.get("old_text", raw_diff.get("oldText"))
    new_text = raw_diff.get("new_text", raw_diff.get("newText", ""))
    return {
        "type": "diff",
        "path": path,
        "oldText": str(old_text) if isinstance(old_text, str) else None,
        "newText": str(new_text) if new_text is not None else "",
    }


def _map_tool_completed(data: dict[str, Any], call_id: str) -> dict[str, Any]:
    exit_code = int(data.get("exit_code", 0))
    if exit_code == 0 and data.get("has_error"):
        exit_code = 1
    content: list[dict[str, Any]] = []
    diff = _diff_block(data.get("diff"))
    if diff is not None:
        content.append(diff)
    text = _tool_output_text(data)
    if text:
        content.append({"type": "content", "content": {"type": "text", "text": text}})
    update: dict[str, Any] = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": call_id,
        "status": "completed" if exit_code == 0 else "failed",
        "rawOutput": {
            "exit_code": exit_code,
            "output": data.get("output", ""),
            "error": data.get("error"),
            **(
                {"duration_ms": data["duration_ms"]}
                if isinstance(data.get("duration_ms"), int)
                else {}
            ),
        },
    }
    if content:
        update["content"] = content
    locations = _extract_locations(data.get("locations"))
    if locations:
        update["locations"] = locations
    return update


def _map_patch_applied(data: dict[str, Any], call_id: str) -> dict[str, Any]:
    changed = data.get("changed_files", [])
    content: list[dict[str, Any]] = []
    raw_diffs = data.get("diffs")
    if isinstance(raw_diffs, list):
        for item in raw_diffs:
            diff = _diff_block(item)
            if diff is not None:
                content.append(diff)
    preview = str(data.get("diff_preview", "") or "")
    summary = preview or f"Modified files: {', '.join(str(p) for p in changed)}"
    if summary:
        content.append({"type": "content", "content": {"type": "text", "text": summary}})
    update: dict[str, Any] = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": call_id,
        "status": "completed",
        "content": content,
    }
    if isinstance(changed, list):
        locs = [{"path": str(p)} for p in changed if str(p).strip()]
        if locs:
            update["locations"] = locs
    return update


def _map_tool_output(data: dict[str, Any], session_id: str, call_id: str) -> list[dict[str, Any]]:
    delta = str(data.get("delta", "") or "")
    if not delta:
        return []
    update = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": call_id,
        "content": [{"type": "content", "content": {"type": "text", "text": delta}}],
        # Clients that know the flag append the delta; others replace the
        # content. The completing update carries the full output either way.
        "_meta": {"agentForge": {"outputDelta": True}},
    }
    return [_update_payload(session_id, update)]


def map_stream_event_to_acp_updates(
    event: StreamEvent,
    session_id: str,
    *,
    tool_call_id: str | None = None,
) -> list[dict[str, Any]]:
    """Map one typed :class:`StreamEvent` onto ACP ``session/update`` notifications."""
    data = event.data
    etype = event.type
    call_id = tool_call_id or f"call-{event.seq}"

    if etype == "assistant.delta":
        delta = str(data.get("delta", "") or "")
        if not delta:
            return []
        return [
            _update_payload(
                session_id,
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": delta},
                },
            )
        ]

    if etype == "plan.updated":
        entries = data.get("entries")
        if not isinstance(entries, list) or not entries:
            return []
        payload = build_plan_update(session_id, entries)
        return [payload] if payload["update"]["entries"] else []

    if etype == "tool.called":
        tool_name = str(data.get("tool_name", "tool"))
        title = f"[code-mode] {tool_name}" if data.get("code_mode") else tool_name
        args = data.get("arguments", {})
        update: dict[str, Any] = {
            "sessionUpdate": "tool_call",
            "toolCallId": call_id,
            "title": title,
            "kind": classify_tool_kind(tool_name),
            "status": "in_progress",
            "rawInput": args,
        }
        locations = _locations_from_arguments(args)
        if locations:
            update["locations"] = locations
        return [_update_payload(session_id, update)]

    if etype == "tool.completed":
        return [_update_payload(session_id, _map_tool_completed(data, call_id))]

    if etype == "tool.output":
        return _map_tool_output(data, session_id, call_id)

    if etype == "patch.applied":
        return [_update_payload(session_id, _map_patch_applied(data, call_id))]

    return _map_thought_or_terminal_event(event, session_id)


def _thought_update(session_id: str, text: str) -> list[dict[str, Any]]:
    return [
        _update_payload(
            session_id,
            {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": text}},
        )
    ]


def _progress_note(etype: str, data: dict[str, Any]) -> str | None:
    """Return a model note to show as a thought line.

    The model's own note between tool calls (Claude 5.5 progress updates), or
    the switch to the refusal fallback model.
    """
    if etype == "model.fallback":
        return (
            f"{data.get('from', 'The model')} declined this request; "
            f"continuing on {data.get('to', 'the fallback model')}."
        )
    if etype != "assistant.progress":
        return None
    return str(data.get("text", "") or "").strip() or None


def _format_super_thought(etype: str, data: dict[str, Any]) -> str | None:
    ticket_id = str(data.get("ticket_id", "") or "")
    if etype == "super.input.received":
        return (
            f"Super-Agent received input {data.get('input_id', '')} ({data.get('source', 'acp')})"
        )
    if etype == "super.ticket.dispatched":
        return f"Super-Agent dispatched ticket {ticket_id} (attempt {data.get('attempt', 1)})"
    if etype == "super.ticket.verified":
        return f"Super-Agent verified ticket {ticket_id} ({data.get('verification_reason', 'ok')})"
    if etype == "super.ticket.integrated":
        return f"Super-Agent integrated ticket {ticket_id} ({data.get('merged_revision', '')})"
    if etype == "super.ticket.conflict":
        files = ", ".join(str(f) for f in (data.get("conflicted_files") or ()))
        return f"Super-Agent conflict on ticket {ticket_id}: {files or 'merge collision'}"
    if etype == "super.ticket.failed":
        return f"Super-Agent ticket {ticket_id} failed: {data.get('error', '')}"
    if etype == "super.ticket.updated":
        return f"Super-Agent ticket {ticket_id} -> {data.get('state', '')}"
    if etype == "super.inbox.updated":
        ids = ", ".join(str(t) for t in (data.get("ticket_ids") or ()))
        return f"Super-Agent Inbox item {data.get('item_id', '')} queued ({ids})"
    if etype == "super.run.completed":
        return (
            f"Super-Agent run completed: integrated={data.get('integrated', 0)}, "
            f"ready={data.get('ready_for_review', 0)}, blocked={data.get('blocked', 0)}, "
            f"failed={data.get('failed', 0)}"
        )
    return None


def _map_thought_or_terminal_event(
    event: StreamEvent,
    session_id: str,
) -> list[dict[str, Any]]:
    data = event.data
    etype = event.type
    super_msg = _format_super_thought(etype, data) or _progress_note(etype, data)
    if super_msg is not None:
        return _thought_update(session_id, super_msg)
    if etype == "iteration.started":
        # A loop counter is not a thought; clients show thoughts as model reasoning.
        return []
    if etype == "approval.requested":
        prefix = "[code-mode] " if data.get("code_mode") else ""
        return _thought_update(
            session_id,
            f"{prefix}Approval requested ({data.get('category', 'policy')}) "
            f"for {data.get('tool_name', 'tool')}: {data.get('reason', '')}",
        )
    if etype == "approval.decided":
        prefix = "[code-mode] " if data.get("code_mode") else ""
        verdict = "approved" if data.get("approved") else "denied"
        return _thought_update(
            session_id,
            f"{prefix}Approval {verdict} ({data.get('decided_by', 'policy')}) "
            f"for {data.get('tool_name', 'tool')}",
        )
    if etype == "subagent.started":
        return _thought_update(
            session_id,
            f"Subagent {data.get('subagent_id', 'sub')} started "
            f"({data.get('mode', 'research')}): {data.get('task', '')}",
        )
    if etype == "subagent.completed":
        tokens = int(data.get("total_tokens", 0) or 0)
        branch = data.get("branch")
        branch_note = f", branch={branch}" if branch else ""
        return _thought_update(
            session_id,
            f"Subagent {data.get('subagent_id', 'sub')} {data.get('state', 'completed')} "
            f"({data.get('mode', 'research')}, {tokens:,} tokens{branch_note})",
        )
    if etype == "run.failed":
        from agent_forge.acp.error_catalog import describe_error

        info = describe_error(
            str(data.get("error") or etype), error_type=str(data.get("error_type") or "")
        )
        text = info.as_text() + (f"\n\n{info.detail}" if info.detail else "")
        return [
            _update_payload(
                session_id,
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": text},
                    # Clients that show the error card from the prompt response skip this text.
                    "_meta": {"agentForge": {"runError": True}},
                },
            )
        ]
    if etype == "run.cancelled":
        detail = str(data.get("error") or data.get("reason") or etype)
        return [
            _update_payload(
                session_id,
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": detail},
                },
            )
        ]
    return []


#: Session metadata key for the turn in flight, saved before the run starts.
PENDING_TURN_KEY = "pending_turn"
_CUT_OFF_TEXT = (
    "This turn was cut off when Agent Forge Studio stopped. Its steps were not saved; "
    "files it changed before that stay changed. Send a message to continue."
)

#: Replayed on a step whose turn ended before it reported back.
UNFINISHED_STEP_TEXT = "Did not finish: the turn ended before this step returned."
#: Replayed after a turn that ended without an answer, by its stored state.
_ENDED_EARLY_TEXT = {
    "cancelled": "This turn was stopped before the agent answered.",
    "paused": "This turn paused before the agent answered. Send a message to continue.",
    "failed": "This turn failed before the agent answered.",
}


def _replay_turn_tool_updates(
    dev_session: DevSession,
    start_idx: int,
    end_idx: int,
    *,
    interrupted: bool = False,
) -> list[dict[str, Any]]:
    updates: list[dict[str, Any]] = []
    turn_messages = dev_session.messages[start_idx:end_idx]
    tool_outputs: dict[str, str] = {
        msg.tool_call_id: strip_note(msg.content)
        for msg in turn_messages
        if msg.role == Role.TOOL and msg.tool_call_id
    }
    failed_ids = {
        msg.tool_call_id
        for msg in turn_messages
        if msg.role == Role.TOOL and msg.tool_call_id and msg.is_error
    }
    for msg in turn_messages:
        if msg.role != Role.ASSISTANT or not msg.tool_calls:
            continue
        for tc in msg.tool_calls:
            start_upd: dict[str, Any] = {
                "sessionUpdate": "tool_call",
                "toolCallId": tc.id,
                "title": tc.name,
                "kind": classify_tool_kind(tc.name),
                "status": "in_progress",
                "rawInput": tc.arguments,
            }
            locs = _locations_from_arguments(tc.arguments)
            if locs:
                start_upd["locations"] = locs
            updates.append(_update_payload(dev_session.id, start_upd))
            if tc.id not in tool_outputs:
                if not interrupted:
                    continue
                # The turn ended (Stop, restart) before this step reported back.
                updates.append(
                    _update_payload(
                        dev_session.id,
                        {
                            "sessionUpdate": "tool_call_update",
                            "toolCallId": tc.id,
                            "status": "failed",
                            "content": [
                                {
                                    "type": "content",
                                    "content": {"type": "text", "text": UNFINISHED_STEP_TEXT},
                                }
                            ],
                        },
                    )
                )
                continue
            if tc.id in tool_outputs:
                text = tool_outputs[tc.id]
                # ``is_error`` is set from the exit code; sessions saved before it
                # only carry the ``[ERROR]`` marker.
                is_err = tc.id in failed_ids or text.startswith("[ERROR]") or "\n[ERROR] " in text
                tool_upd: dict[str, Any] = {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": tc.id,
                    "status": "failed" if is_err else "completed",
                }
                if text:
                    tool_upd["content"] = [
                        {"type": "content", "content": {"type": "text", "text": text}}
                    ]
                updates.append(_update_payload(dev_session.id, tool_upd))
    return updates


def build_replay_updates(
    dev_session: DevSession, *, live_turn: bool = False
) -> list[dict[str, Any]]:
    """Build ordered ACP ``session/update`` payloads replaying stored turns on ``session/load``.

    Args:
        dev_session: The stored session.
        live_turn: A turn of this session is running now, so a saved pending
            turn is that turn and not one cut off by a crash.
    """
    updates: list[dict[str, Any]] = []
    session_role = str(dev_session.metadata.get("role") or AGENT_ROLE)
    for number, turn in enumerate(dev_session.turns, start=1):
        cards = kept_turn_cards(dev_session, number)
        prompt: dict[str, Any] = {
            "sessionUpdate": "user_message_chunk",
            "content": {"type": "text", "text": turn.prompt},
        }
        role = turn_role(dev_session, number, session_role)
        if role != session_role:
            # The user handed this turn to the other agent (RFC-011).
            prompt["_meta"] = {"agentForge": {"role": role}}
        updates.append(_update_payload(dev_session.id, prompt))
        ended_early = turn.state != "completed"
        updates.extend(
            _replay_turn_tool_updates(
                dev_session,
                turn.message_start_index,
                turn.message_end_index,
                interrupted=ended_early,
            )
        )
        if not turn.response and turn.state in _ENDED_EARLY_TEXT and "error" not in cards:
            updates.append(
                _update_payload(
                    dev_session.id,
                    {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": _ENDED_EARLY_TEXT[turn.state]},
                    },
                )
            )
        if turn.response:
            updates.append(
                _update_payload(
                    dev_session.id,
                    {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": turn.response},
                    },
                )
            )
        if cards:
            # The turn's receipt and error card, as its prompt reply carried them (#561).
            updates.append(
                _update_payload(
                    dev_session.id,
                    {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": ""},
                        "_meta": {"agentForge": cards},
                    },
                )
            )
    pending = dev_session.metadata.get(PENDING_TURN_KEY)
    if isinstance(pending, dict) and pending.get("prompt") and not live_turn:
        prompt = {
            "sessionUpdate": "user_message_chunk",
            "content": {"type": "text", "text": str(pending["prompt"])},
        }
        if pending.get("role", session_role) != session_role:
            prompt["_meta"] = {"agentForge": {"role": pending["role"]}}
        cut_off = {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": _CUT_OFF_TEXT},
        }
        updates.extend(_update_payload(dev_session.id, u) for u in (prompt, cut_off))
    return updates


#: ACP extension notification (leading underscore) with the live run meter.
USAGE_NOTIFICATION = "_agentforge/usage"


def _blended_price(model: str, config: ForgeConfig) -> float | None:
    """Return input plus output USD per token for *model*, or ``None`` if unknown."""
    from agent_forge.observability.cost import build_pricing_overrides, lookup_model_pricing

    rates = lookup_model_pricing(model, pricing_overrides=build_pricing_overrides(config))
    if not rates:
        return None
    return float(rates.get("input_cost_per_token", 0.0)) + float(
        rates.get("output_cost_per_token", 0.0)
    )


def _model_providers(config: ForgeConfig) -> dict[str, set[str]]:
    """Map each configured model id to the providers it is configured for."""
    providers: dict[str, set[str]] = {}
    for name, settings in config.providers.items():
        if settings.default_model:
            providers.setdefault(settings.default_model, set()).add(name)
    for profile in config.model_profiles.values():
        providers.setdefault(profile.model, set()).add(profile.provider)
    return providers


def cheaper_model_options(
    current_model: str, provider: str, config: ForgeConfig
) -> list[dict[str, str]]:
    """Return the session's model choices priced below *current_model*, cheapest first.

    Only models configured for the session's *provider* qualify, since a model
    switch keeps the provider. Models without a known price are left out, so
    the list never suggests a switch it cannot justify.
    """
    current = _blended_price(current_model, config)
    if current is None:
        return []
    providers = _model_providers(config)
    priced: list[tuple[float, dict[str, str]]] = []
    for option in _model_select_options(config, current_model):
        value = option["value"]
        if value == current_model or provider not in providers.get(value, set()):
            continue
        price = _blended_price(value, config)
        if price is not None and price < current:
            priced.append((price, {"value": value, "name": option["name"]}))
    return [option for _, option in sorted(priced, key=lambda item: item[0])]


def build_usage_notification(
    event: StreamEvent,
    session_id: str,
    *,
    cheaper_models: Sequence[dict[str, str]] = (),
) -> dict[str, Any] | None:
    """Return ``_agentforge/usage`` params for a ``token.usage`` event, else ``None``.

    ACP clients ignore extension notifications they do not know, so the meter
    reaches Studio without changing what other clients see.
    """
    if event.type != "token.usage":
        return None
    meter = event.data.get("run")
    if not isinstance(meter, dict):
        return None
    return {
        "sessionId": session_id,
        "runId": event.run_id,
        "usage": dict(meter),
        "cheaperModels": [dict(option) for option in cheaper_models],
    }
