"""Tool base classes: Tool ABC, ToolResult, and ToolRegistry.

Defines the pluggable tool interface per spec § 4.2.
"""

from __future__ import annotations

import posixpath
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from agent_forge.llm.base import ToolDefinition
from agent_forge.workspace_root import (
    DEFAULT_WORKSPACE_ROOT,
    is_under,
    normalize_root,
    under_root,
    workspace_root,
)

if TYPE_CHECKING:
    from agent_forge.sandbox.base import Sandbox

# ---------------------------------------------------------------------------
# Data Classes
# ---------------------------------------------------------------------------

WORKSPACE_ROOT = DEFAULT_WORKSPACE_ROOT
"""Default root; the root of the current run comes from :func:`workspace_root`."""


@dataclass
class ToolResult:
    """Result of a tool execution."""

    output: str
    error: str | None = None
    exit_code: int = 0
    execution_time_ms: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Path Validation
# ---------------------------------------------------------------------------


def validate_path(path: str, root: str | None = None) -> str:
    """Validate and normalize a workspace-relative path.

    Rejects path traversal (``..``) and ensures the resolved path is
    under the workspace root (``/workspace``, or the project's real path
    in the macOS sandbox).

    Args:
        path: Relative or absolute path within the workspace.
        root: Workspace root; defaults to the current run's root.

    Returns:
        Normalized absolute path under the workspace root. A path under the
        default ``/workspace`` is moved onto *root* when they differ.

    Raises:
        ValueError: If the path escapes the workspace root.
    """
    base = normalize_root(root or workspace_root())
    # Reject obvious traversal
    if ".." in path.split("/"):
        msg = f"Path traversal detected: '{path}'"
        raise ValueError(msg)

    # Make absolute if relative
    resolved = posixpath.join(base, path) if not posixpath.isabs(path) else path

    # Normalize (collapse //, resolve . etc.)
    resolved = posixpath.normpath(resolved)

    # A /workspace path from the prompt or an older transcript maps onto the root.
    if base != WORKSPACE_ROOT and is_under(resolved, WORKSPACE_ROOT):
        resolved = under_root(posixpath.relpath(resolved, WORKSPACE_ROOT), base)

    # Must be under workspace (the root itself or below it, never a sibling prefix)
    if not is_under(resolved, base):
        msg = f"Path must be within {base}: '{path}'"
        raise ValueError(msg)

    return resolved


# ---------------------------------------------------------------------------
# Tool ABC
# ---------------------------------------------------------------------------


class Tool(ABC):
    """Base class for all agent tools."""

    #: How long a call may still finish after Stop, before it is cut off. Zero ends
    #: it at once, which suits a command. A tool that is worse half done, such as
    #: one that writes a file, asks for time.
    stop_grace_seconds: float = 0.0

    @property
    @abstractmethod
    def name(self) -> str:
        """Unique tool name, e.g. ``'read_file'``."""
        ...

    @property
    @abstractmethod
    def description(self) -> str:
        """Human-readable description for the LLM."""
        ...

    @property
    @abstractmethod
    def parameters(self) -> dict[str, Any]:
        """JSON Schema describing accepted arguments."""
        ...

    @property
    def side_effecting(self) -> bool:
        """Whether this tool can mutate workspace/external state (safe default: True)."""
        return True

    @property
    def sends_text_outside(self) -> bool:
        """Whether the arguments go to an outside service, so private details stay out."""
        return False

    @property
    def requires_approval(self) -> bool:
        """Whether invoking this tool always requires an explicit ``ApprovalGate`` check."""
        return False

    @property
    def approval_category(self) -> str:
        """Approval category label surfaced when ``requires_approval`` is True."""
        return "tool_action"

    def approval_summary(self, arguments: dict[str, Any]) -> str:
        """Render a human-readable approval prompt summary for *arguments*."""
        keys = ", ".join(sorted(arguments)) if arguments else "none"
        return f"Invoke tool '{self.name}' with arguments: {keys}."

    @abstractmethod
    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
        """Execute the tool inside the given sandbox."""
        ...

    def to_definition(self) -> ToolDefinition:
        """Convert this tool to an LLM-facing ToolDefinition."""
        return ToolDefinition(
            name=self.name,
            description=self.description,
            parameters=self.parameters,
        )


# ---------------------------------------------------------------------------
# Tool Registry
# ---------------------------------------------------------------------------


class ToolRegistry:
    """Manages available tools and dispatches executions."""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool, *, replace: bool = False) -> None:
        """Register a tool. Raises ValueError if name is already taken unless *replace* is True."""
        if not replace and tool.name in self._tools:
            msg = f"Tool '{tool.name}' already registered"
            raise ValueError(msg)
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool:
        """Get a tool by name. Raises KeyError if not found."""
        if name not in self._tools:
            msg = f"Unknown tool: '{name}'"
            raise KeyError(msg)
        return self._tools[name]

    def unregister(self, name: str) -> None:
        """Remove the tool named *name*, if registered."""
        self._tools.pop(name, None)

    def has(self, name: str) -> bool:
        """Return ``True`` if a tool named *name* is registered."""
        return name in self._tools

    def list_definitions(self) -> list[ToolDefinition]:
        """Return LLM-facing definitions for all registered tools."""
        return [t.to_definition() for t in self._tools.values()]

    def __len__(self) -> int:
        return len(self._tools)
