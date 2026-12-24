"""Tool system — base classes and built-in tools."""

from collections.abc import Callable, Iterable
from importlib.metadata import EntryPoint

from agent_forge.tools.apply_patch import ApplyPatchTool
from agent_forge.tools.base import Tool, ToolRegistry, ToolResult, validate_path
from agent_forge.tools.code_mode import ExecuteCodeTool, SearchToolsTool
from agent_forge.tools.create_pr import CreatePRTool
from agent_forge.tools.edit_file import EditFileTool
from agent_forge.tools.git_commit import GitCommitTool
from agent_forge.tools.git_create_branch import GitCreateBranchTool
from agent_forge.tools.git_diff import GitDiffTool
from agent_forge.tools.git_push import GitPushTool
from agent_forge.tools.list_directory import ListDirectoryTool
from agent_forge.tools.mcp import (
    HttpMCPTransport,
    MCPCircuitBreaker,
    MCPCircuitOpenError,
    MCPClientManager,
    MCPError,
    MCPServerClient,
    MCPServerStatus,
    MCPTimeoutError,
    MCPTool,
    MCPToolAnnotations,
    MCPToolDescriptor,
    MCPTransport,
    MCPTransportError,
    StdioMCPTransport,
    normalize_mcp_tool_name,
)
from agent_forge.tools.plugins import (
    TOOL_PLUGIN_GROUP,
    ToolPluginError,
    discover_tool_plugins,
    load_plugin_tools,
    register_plugin_tools,
)
from agent_forge.tools.read_file import ReadFileTool
from agent_forge.tools.report_problem import ReportProblemTool
from agent_forge.tools.run_shell import RunShellTool
from agent_forge.tools.search_codebase import SearchCodebaseTool
from agent_forge.tools.subagent import SpawnSubagentTool
from agent_forge.tools.terminal import (
    ShellCancelTool,
    ShellPollTool,
    ShellStartTool,
    ShellWriteTool,
)
from agent_forge.tools.write_file import WriteFileTool

__all__ = [
    "TOOL_PLUGIN_GROUP",
    "ApplyPatchTool",
    "CreatePRTool",
    "EditFileTool",
    "ExecuteCodeTool",
    "GitCommitTool",
    "GitCreateBranchTool",
    "GitDiffTool",
    "GitPushTool",
    "HttpMCPTransport",
    "ListDirectoryTool",
    "MCPCircuitBreaker",
    "MCPCircuitOpenError",
    "MCPClientManager",
    "MCPError",
    "MCPServerClient",
    "MCPServerStatus",
    "MCPTimeoutError",
    "MCPTool",
    "MCPToolAnnotations",
    "MCPToolDescriptor",
    "MCPTransport",
    "MCPTransportError",
    "ReadFileTool",
    "ReportProblemTool",
    "RunShellTool",
    "SearchCodebaseTool",
    "SearchToolsTool",
    "ShellCancelTool",
    "ShellPollTool",
    "ShellStartTool",
    "ShellWriteTool",
    "SpawnSubagentTool",
    "StdioMCPTransport",
    "Tool",
    "ToolPluginError",
    "ToolRegistry",
    "ToolResult",
    "WriteFileTool",
    "create_default_registry",
    "discover_tool_plugins",
    "load_plugin_tools",
    "normalize_mcp_tool_name",
    "register_plugin_tools",
    "validate_path",
]


def create_default_registry(
    *,
    load_plugins: bool = True,
    entry_points_factory: Callable[[], Iterable[EntryPoint]] | None = None,
    overlapping_tools: bool = False,
    commit_as_host_user: bool = False,
) -> ToolRegistry:
    """Create a ToolRegistry with built-ins and optional external plugins.

    The default set leaves out ``apply_patch``, ``list_directory`` and
    ``search_codebase``: the shell and the file tools cover them, and the
    #507 eval found no loss without them and about a fifth fewer tokens
    (``docs/eval/harness-ablation-2026-12.md``). Roles without a shell, such
    as read-only subagents, still get ``list_directory`` and
    ``search_codebase``. Pass ``overlapping_tools=True`` to add all three.

    ``commit_as_host_user=True`` gives ``git_commit`` the Git name and email of
    this computer's user. Pass it only where that user is the one at work, never
    in a service that acts for others.
    """
    registry = ToolRegistry()
    registry.register(ReadFileTool())
    registry.register(WriteFileTool())
    registry.register(EditFileTool())
    if overlapping_tools:
        registry.register(ApplyPatchTool())
        registry.register(ListDirectoryTool())
        registry.register(SearchCodebaseTool())
    registry.register(RunShellTool())
    registry.register(ShellStartTool())
    registry.register(ShellPollTool())
    registry.register(ShellWriteTool())
    registry.register(ShellCancelTool())
    registry.register(GitDiffTool())
    registry.register(GitCommitTool(as_host_user=commit_as_host_user))
    registry.register(GitCreateBranchTool())
    registry.register(GitPushTool())
    registry.register(CreatePRTool())
    registry.register(ReportProblemTool())
    if load_plugins:
        register_plugin_tools(registry, entry_points_factory=entry_points_factory)
    return registry
