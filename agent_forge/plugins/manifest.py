"""Validate ``plugin.json`` and ``mcp.json`` of an Agent Plugins package (#624).

Implements the client rules of the Agent Plugins specification v1.0.0
(https://agent-plugins.org/specification). Section numbers below refer to it.
Schemas are checked in code: a client must not fetch them while loading (§10).
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

SPEC_VERSION = "1.0.0"
PLUGIN_SCHEMA = f"https://agent-plugins.org/schemas/{SPEC_VERSION}/plugin.schema.json"
MCP_SCHEMA = f"https://agent-plugins.org/schemas/{SPEC_VERSION}/mcp.schema.json"
#: Reverse-domain namespace for Agent Forge's own data in a plugin (§8).
EXTENSION_NAMESPACE = "io.github.akoita.agent-forge"

_TOP_LEVEL = frozenset(
    {
        "$schema",
        "name",
        "version",
        "description",
        "author",
        "homepage",
        "repository",
        "license",
        "keywords",
        "extensions",
    }
)
_STRING_FIELDS = ("version", "description", "homepage", "repository", "license")
_NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,62}[a-z0-9])?$")
_STDIO_FIELDS = frozenset({"type", "command", "args", "env", "cwd"})
_HTTP_FIELDS = frozenset({"type", "url", "headers"})
_RESERVED_ENV = frozenset({"PLUGIN_ROOT", "PLUGIN_DATA"})
#: Headers the client writes itself; a package's value never replaces them (§7.2).
CLIENT_HEADERS = frozenset(
    {"content-type", "accept", "authorization", "mcp-session-id", "mcp-protocol-version"}
)


class PluginManifestError(ValueError):
    """``plugin.json`` breaks the specification; the plugin must not load (§5.3)."""


@dataclass(frozen=True)
class PluginManifest:
    """A validated ``plugin.json``."""

    name: str
    version: str = ""
    description: str = ""
    author: str = ""
    homepage: str = ""
    repository: str = ""
    license: str = ""
    keywords: tuple[str, ...] = ()
    extensions: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class McpServerEntry:
    """One valid server from ``mcp.json``, before paths are resolved."""

    name: str
    type: str
    command: str = ""
    args: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    cwd: str = ""
    url: str = ""
    headers: tuple[tuple[str, str], ...] = ()


def valid_plugin_name(name: str) -> bool:
    """Whether *name* follows §5.5: 1-64 of ``a-z 0-9 - .``, no ``--`` or ``..``."""
    return bool(_NAME_RE.match(name)) and "--" not in name and ".." not in name


def _check_schema(schema: Any) -> None:
    if not isinstance(schema, str) or not schema:
        msg = "required field '$schema' is missing"
        raise PluginManifestError(msg)
    if schema != PLUGIN_SCHEMA:
        msg = f"unsupported $schema '{schema}' (this client supports {SPEC_VERSION})"
        raise PluginManifestError(msg)


def _string_fields(data: dict[str, Any], *, allow_empty: bool) -> dict[str, str]:
    values: dict[str, str] = {}
    for key in _STRING_FIELDS:
        if key not in data:
            continue
        if not isinstance(data[key], str) or (not allow_empty and not data[key]):
            msg = f"field '{key}' must be a non-empty string"
            raise PluginManifestError(msg)
        values[key] = data[key]
    return values


def _author_name(author: Any, *, allow_text: bool) -> str:
    if author is None:
        return ""
    if isinstance(author, str) and allow_text:
        return author
    if isinstance(author, dict) and all(
        k in ("name", "email", "url") and isinstance(v, str) for k, v in author.items()
    ):
        return str(author.get("name", ""))
    msg = "field 'author' must be an object with string name, email, url"
    raise PluginManifestError(msg)


def parse_manifest(data: Any, *, strict_schema: bool = True) -> tuple[PluginManifest, list[str]]:
    """Validate a parsed ``plugin.json``.

    Args:
        data: The parsed JSON.
        strict_schema: Require the v1.0.0 ``$schema``. Off for the Claude Code
            layout, whose manifest has no ``$schema``.

    Returns:
        The manifest, and notes for what was reported and ignored.

    Raises:
        PluginManifestError: A fatal violation (§5.3).
    """
    if not isinstance(data, dict):
        msg = "plugin.json is not a JSON object"
        raise PluginManifestError(msg)
    notes: list[str] = []
    if strict_schema:
        _check_schema(data.get("$schema"))
    name = data.get("name")
    if not isinstance(name, str) or not name:
        msg = "required field 'name' is missing"
        raise PluginManifestError(msg)
    if not valid_plugin_name(name):
        msg = f"name '{name}' breaks the naming rules"
        raise PluginManifestError(msg)
    for key in sorted(set(data) - _TOP_LEVEL):
        notes.append(f"unknown field '{key}' ignored")
    values = _string_fields(data, allow_empty=not strict_schema)
    author_name = _author_name(data.get("author"), allow_text=not strict_schema)
    keywords = data.get("keywords", [])
    if not isinstance(keywords, list) or any(not isinstance(k, str) for k in keywords):
        msg = "field 'keywords' must be a list of strings"
        raise PluginManifestError(msg)
    extensions = data.get("extensions", {})
    if not isinstance(extensions, dict):
        notes.append("'extensions' is not an object, ignored")
        extensions = {}
    return (
        PluginManifest(
            name=name,
            author=author_name,
            keywords=tuple(keywords),
            extensions=extensions,
            **values,
        ),
        notes,
    )


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _string_map(raw: Any) -> dict[str, str] | None:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or any(not isinstance(v, str) for v in raw.values()):
        return None
    return {str(k): v for k, v in raw.items()}


def _parse_stdio(name: str, raw: dict[str, Any], *, strict: bool) -> McpServerEntry | str:
    command = raw.get("command")
    if not isinstance(command, str) or not command or command != command.strip():
        return "'command' must be one executable"
    if any(ch.isspace() for ch in command) or (strict and "${" in command):
        return "'command' must be one executable token, without spaces or placeholders"
    args = raw.get("args", [])
    if not isinstance(args, list) or any(not isinstance(a, str) for a in args):
        return "'args' must be a list of strings"
    env = _string_map(raw.get("env"))
    if env is None:
        return "'env' must map names to strings"
    if _RESERVED_ENV & env.keys():
        return "'env' may not set PLUGIN_ROOT or PLUGIN_DATA"
    cwd = raw.get("cwd", "")
    if not isinstance(cwd, str):
        return "'cwd' must be a string"
    return McpServerEntry(
        name=name,
        type="stdio",
        command=command,
        args=tuple(args),
        env=tuple(env.items()),
        cwd=cwd,
    )


def _parse_http(name: str, kind: str, raw: dict[str, Any]) -> McpServerEntry | str:
    url = raw.get("url")
    if not isinstance(url, str) or not url:
        return "'url' is required"
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "'url' must be an absolute http(s) URL"
    if parts.scheme == "http" and not _is_loopback(parts.hostname):
        return "a remote 'url' must use https"
    headers = _string_map(raw.get("headers"))
    if headers is None:
        return "'headers' must map names to strings"
    return McpServerEntry(name=name, type=kind, url=url, headers=tuple(headers.items()))


def parse_mcp_config(
    data: Any, *, strict_schema: bool = True
) -> tuple[list[McpServerEntry], list[str]]:
    """Validate a parsed ``mcp.json`` (§7.2). A bad server skips only itself.

    Args:
        data: The parsed JSON.
        strict_schema: Apply the v1.0.0 file rules. Off for the Claude Code
            layout, where ``type`` may be left out and servers may sit at the top.

    Returns:
        The valid servers, and a note per skipped server or file problem. A
        fatal file problem returns no servers.
    """
    if not isinstance(data, dict):
        return [], ["mcp.json is not a JSON object"]
    if strict_schema:
        if data.get("$schema") != MCP_SCHEMA:
            return [], [f"mcp.json: unsupported or missing $schema (expected {MCP_SCHEMA})"]
        extra = sorted(set(data) - {"$schema", "mcpServers"})
        if extra:
            return [], [f"mcp.json: unknown top-level field '{extra[0]}'"]
        servers = data.get("mcpServers")
    else:
        servers = data.get("mcpServers", data)
    if not isinstance(servers, dict):
        return [], ["mcp.json: 'mcpServers' must be an object"]
    entries: list[McpServerEntry] = []
    notes: list[str] = []
    for name, raw in servers.items():
        result = _parse_server(str(name), raw, strict_schema=strict_schema)
        if isinstance(result, str):
            notes.append(f"mcp.json: server '{name}' skipped, {result}")
        else:
            entries.append(result)
    return entries, notes


def _parse_server(name: str, raw: Any, *, strict_schema: bool) -> McpServerEntry | str:
    if not isinstance(raw, dict):
        return "it is not an object"
    kind = raw.get("type")
    if kind is None and not strict_schema:
        kind = "stdio" if "command" in raw else "streamable-http"
    if kind == "http" and not strict_schema:
        kind = "streamable-http"
    if kind == "stdio":
        allowed = _STDIO_FIELDS
    elif kind in ("streamable-http", "sse"):
        allowed = _HTTP_FIELDS
    else:
        return f"unknown type '{kind}'"
    extra = sorted(set(raw) - allowed)
    if extra:
        return f"field '{extra[0]}' is not allowed for type '{kind}'"
    if kind == "stdio":
        return _parse_stdio(name, raw, strict=strict_schema)
    return _parse_http(name, str(kind), raw)


__all__ = [
    "CLIENT_HEADERS",
    "EXTENSION_NAMESPACE",
    "MCP_SCHEMA",
    "PLUGIN_SCHEMA",
    "SPEC_VERSION",
    "McpServerEntry",
    "PluginManifest",
    "PluginManifestError",
    "parse_manifest",
    "parse_mcp_config",
    "valid_plugin_name",
]
