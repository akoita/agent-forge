"""MCP protocol revision helpers (#289).

Implements the client side of the stateless ``2026-07-28`` revision: per-request
``_meta``, Streamable HTTP request headers, ``x-mcp-header`` parameter headers,
and the errors that mark a server as modern. Older servers that need the
``initialize`` handshake are handled by :mod:`agent_forge.tools.mcp`.

Spec: https://modelcontextprotocol.io/specification/2026-07-28
"""

from __future__ import annotations

import base64
import re
from typing import Any

MODERN_PROTOCOL_VERSION = "2026-07-28"
"""Preferred revision. Requests carry version and capabilities in ``_meta``."""

MODERN_PROTOCOL_VERSIONS: tuple[str, ...] = (MODERN_PROTOCOL_VERSION,)
LEGACY_PROTOCOL_VERSIONS: tuple[str, ...] = ("2025-11-25", "2025-06-18", "2025-03-26")
"""Handshake-based revisions this client still speaks, newest first."""

META_PROTOCOL_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
META_CLIENT_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"

ERROR_METHOD_NOT_FOUND = -32601
ERROR_HEADER_MISMATCH = -32020
ERROR_MISSING_CLIENT_CAPABILITY = -32021
ERROR_UNSUPPORTED_PROTOCOL_VERSION = -32022
MODERN_ERROR_CODES = frozenset(
    {ERROR_HEADER_MISMATCH, ERROR_MISSING_CLIENT_CAPABILITY, ERROR_UNSUPPORTED_PROTOCOL_VERSION}
)
"""Errors only a ``2026-07-28`` server returns; they rule out a legacy fallback."""

_NAME_HEADER_METHODS = {"tools/call": "name", "prompts/get": "name", "resources/read": "uri"}
_TOKEN_RE = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_SENTINEL_PREFIX = "=?base64?"
_SENTINEL_SUFFIX = "?="
_MAX_SAFE_INT = 2**53 - 1
_UNSAFE_KEYWORDS = frozenset(
    {"items", "prefixItems", "oneOf", "anyOf", "allOf", "not", "if", "then", "else", "$ref"}
)


def request_meta(version: str, client_info: dict[str, str]) -> dict[str, Any]:
    """The ``_meta`` every modern request carries.

    The client declares no capabilities: it does not offer sampling,
    elicitation or roots, so a server should not ask for them.
    """
    return {
        META_PROTOCOL_VERSION: version,
        META_CLIENT_INFO: dict(client_info),
        META_CLIENT_CAPABILITIES: {},
    }


def encode_header_value(value: str) -> str:
    """Encode *value* for an ``Mcp-Name`` or ``Mcp-Param-*`` header.

    Plain visible ASCII passes through. Anything else, leading or trailing
    whitespace, or a value that looks like the sentinel, becomes
    ``=?base64?...?=`` of its UTF-8 bytes.
    """
    plain = (
        value == value.strip()
        and all(0x20 <= ord(ch) <= 0x7E or ch == "\t" for ch in value)
        and not (value.startswith(_SENTINEL_PREFIX) and value.endswith(_SENTINEL_SUFFIX))
    )
    if plain:
        return value
    encoded = base64.b64encode(value.encode("utf-8")).decode("ascii")
    return f"{_SENTINEL_PREFIX}{encoded}{_SENTINEL_SUFFIX}"


def standard_headers(method: str, params: dict[str, Any] | None, version: str) -> dict[str, str]:
    """``MCP-Protocol-Version``, ``Mcp-Method`` and, where required, ``Mcp-Name``."""
    headers = {"MCP-Protocol-Version": version, "Mcp-Method": method}
    field = _NAME_HEADER_METHODS.get(method)
    if field and params and isinstance(params.get(field), str):
        headers["Mcp-Name"] = encode_header_value(params[field])
    return headers


def x_mcp_header_paths(schema: dict[str, Any]) -> dict[str, tuple[str, ...]]:
    """Map each ``x-mcp-header`` name in *schema* to its property path.

    Raises:
        ValueError: An annotation breaks the spec's constraints, so the tool
            must be left out.
    """
    found: dict[str, tuple[str, ...]] = {}

    def walk(node: Any, path: tuple[str, ...], reachable: bool) -> None:
        if not isinstance(node, dict):
            return
        if "x-mcp-header" in node:
            _check_annotation(node, path, reachable, found)
        for key, child in node.items():
            if key == "properties" and isinstance(child, dict):
                for prop, sub in child.items():
                    walk(sub, (*path, str(prop)), reachable)
            elif key in _UNSAFE_KEYWORDS or key in {"$defs", "definitions"}:
                for sub in child if isinstance(child, list) else [child]:
                    walk(sub, path, False)
            elif isinstance(child, dict) and key not in {"x-mcp-header"}:
                walk(child, path, False)

    walk(schema, (), True)
    return found


def _check_annotation(
    node: dict[str, Any],
    path: tuple[str, ...],
    reachable: bool,
    found: dict[str, tuple[str, ...]],
) -> None:
    name = node.get("x-mcp-header")
    if not isinstance(name, str) or not name or not _TOKEN_RE.match(name):
        msg = f"invalid x-mcp-header name {name!r}"
        raise ValueError(msg)
    if not reachable or not path:
        msg = f"x-mcp-header {name!r} is not reachable through properties only"
        raise ValueError(msg)
    if node.get("type") not in {"string", "integer", "boolean"}:
        msg = f"x-mcp-header {name!r} must annotate a string, integer or boolean"
        raise ValueError(msg)
    if name.lower() in {existing.lower() for existing in found}:
        msg = f"duplicate x-mcp-header {name!r}"
        raise ValueError(msg)
    found[name] = path


def param_headers(paths: dict[str, tuple[str, ...]], arguments: dict[str, Any]) -> dict[str, str]:
    """``Mcp-Param-{Name}`` headers for the annotated values present in *arguments*."""
    headers: dict[str, str] = {}
    for name, path in paths.items():
        value: Any = arguments
        for key in path:
            value = value.get(key) if isinstance(value, dict) else None
        if value is None:
            continue
        if isinstance(value, bool):
            text = "true" if value else "false"
        elif isinstance(value, int):
            if abs(value) > _MAX_SAFE_INT:
                continue
            text = str(value)
        else:
            text = str(value)
        headers[f"Mcp-Param-{name}"] = encode_header_value(text)
    return headers


def pick_version(offered: Any, preferred: tuple[str, ...]) -> str | None:
    """First version of *preferred* that the server lists in *offered*."""
    if not isinstance(offered, list):
        return None
    return next((v for v in preferred if v in offered), None)


__all__ = [
    "LEGACY_PROTOCOL_VERSIONS",
    "MODERN_ERROR_CODES",
    "MODERN_PROTOCOL_VERSION",
    "MODERN_PROTOCOL_VERSIONS",
    "encode_header_value",
    "param_headers",
    "pick_version",
    "request_meta",
    "standard_headers",
    "x_mcp_header_paths",
]
