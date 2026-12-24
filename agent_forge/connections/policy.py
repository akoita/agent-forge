"""Decide what each of a connection's tools may do. The model has no say in it."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.git_remote import describe_remote
from agent_forge.host_git import safe_git_argv

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.connections.model import Connection, ServiceDefinition
    from agent_forge.tools.mcp import MCPToolDescriptor

_FACT_RE = re.compile(r"\{([a-z.]+)\}")

Kind = Literal["read", "change", "off"]


@dataclass(frozen=True)
class Rule:
    """What one tool may do: run, ask first, or stay off, and why it is off."""

    kind: Kind
    reason: str = ""


@dataclass(frozen=True)
class Limits:
    """A connection's limits, worked out for one project."""

    fixed: dict[str, str] = field(default_factory=dict)
    blocked: frozenset[str] = frozenset()
    problem: str = ""
    """Why the connection cannot be used in this project. Empty when it can."""

    @property
    def target(self) -> str:
        """The fixed values, for people: ``owner/name``."""
        return "/".join(self.fixed.values())


def project_facts(project_dir: str | Path | None) -> dict[str, str]:
    """Return facts about the project's ``origin`` remote, or none without one."""
    if project_dir is None:
        return {}
    try:
        proc = subprocess.run(  # noqa: S603 — fixed git argv, hardened by safe_git_argv
            safe_git_argv(project_dir, "remote", "get-url", "origin"),
            cwd=project_dir,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0:
        return {}
    remote = describe_remote("origin", proc.stdout)
    owner, _, name = remote.path.rpartition("/")
    if not remote.host or not owner or not name:
        return {}
    return {
        "repo.host": remote.host.lower(),
        "repo.path": remote.path,
        "repo.owner": owner,
        "repo.name": name,
    }


def resolve_limits(service: ServiceDefinition, facts: dict[str, str]) -> Limits:
    """Fill the project's facts into a service's limits."""
    for fact, wanted in service.requires.items():
        if facts.get(fact) != wanted:
            return Limits(problem=f"This project has no origin remote on {wanted}.")
    fixed: dict[str, str] = {}
    for argument, template in service.limits.items():
        missing = [fact for fact in _FACT_RE.findall(template) if fact not in facts]
        if missing:
            return Limits(problem=f"This project has no value for {', '.join(missing)}.")
        fixed[argument] = _FACT_RE.sub(lambda match: facts[match.group(1)], template)
    return Limits(fixed=fixed, blocked=frozenset(service.drop_args))


def tool_digest(tool: MCPToolDescriptor) -> str:
    """Fingerprint what the model is told about a tool, to notice a later change."""
    body = json.dumps(
        [tool.remote_name, tool.description, tool.input_schema, tool.annotations.title],
        sort_keys=True,
        ensure_ascii=True,
    )
    return hashlib.sha256(body.encode()).hexdigest()


def rule_for(connection: Connection, tool: MCPToolDescriptor, limits: Limits) -> Rule:
    """Classify one tool of a connection.

    A server's "read-only" label never decides: only the catalog's or the user's
    own list lets a tool run without asking.
    """
    if limits.problem:
        return Rule("off", limits.problem)
    name = tool.remote_name
    service = connection.service
    if connection.catalog:
        if name in service.read_tools:
            kind: Kind = "read"
        elif name in service.change_tools:
            kind = "change"
        else:
            return Rule("off", "Not offered by the catalog.")
    else:
        seen = connection.reviewed.get(name)
        if seen is None:
            return Rule("off", "New: review it before the agent can use it.")
        if seen != tool_digest(tool):
            return Rule("off", "Changed since you reviewed it: review it again.")
        kind = "read" if name in connection.reads else "change"
    properties: Any = tool.input_schema.get("properties")
    accepted = properties if isinstance(properties, dict) else {}
    loose = [argument for argument in limits.fixed if argument not in accepted]
    if loose:
        return Rule("off", f"Cannot be limited: it takes no {', '.join(loose)}.")
    return Rule(kind)
