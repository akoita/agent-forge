"""edit_file tool — targeted text replacement in sandbox files."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from agent_forge.tools.base import Tool, ToolResult, validate_path
from agent_forge.workspace_root import sandbox_root

if TYPE_CHECKING:
    from agent_forge.sandbox.base import Sandbox


class EditFileTool(Tool):
    """Apply a targeted edit to a file by replacing a specific text block."""

    @property
    def name(self) -> str:
        return "edit_file"

    @property
    def description(self) -> str:
        return (
            "Replace one block of text in an existing file. old_text must match the file "
            "exactly, whitespace included, and only its first occurrence is replaced, so "
            "include enough surrounding lines to make it unique. If old_text is not found "
            "the call fails and shows the start of the file. To create a file or replace "
            "all of it, use write_file."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Relative path within the workspace",
                },
                "old_text": {
                    "type": "string",
                    "description": "Exact text to find and replace",
                },
                "new_text": {
                    "type": "string",
                    "description": "Replacement text",
                },
            },
            "required": ["path", "old_text", "new_text"],
        }

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
        """Read file, replace first occurrence of old_text with new_text, write back."""
        path = arguments.get("path", "")
        old_text = arguments.get("old_text", "")
        new_text = arguments.get("new_text", "")

        if not path:
            return ToolResult(output="", error="Missing required argument: path", exit_code=1)
        if not old_text:
            return ToolResult(output="", error="Missing required argument: old_text", exit_code=1)

        try:
            resolved = validate_path(path, sandbox_root(sandbox))
        except ValueError as exc:
            return ToolResult(output="", error=str(exc), exit_code=1)

        start = time.monotonic()

        # Read the file
        try:
            content = await sandbox.read_file(resolved)
        except FileNotFoundError:
            elapsed_ms = int((time.monotonic() - start) * 1000)
            return ToolResult(
                output="",
                error=f"File not found: {resolved}",
                exit_code=1,
                execution_time_ms=elapsed_ms,
            )

        # Check if old_text exists
        if old_text not in content:
            elapsed_ms = int((time.monotonic() - start) * 1000)
            # Provide preview of file content for debugging
            preview = content[:500]
            return ToolResult(
                output="",
                error=(f"Text not found in {resolved}.\n\nFile preview:\n{preview}"),
                exit_code=1,
                execution_time_ms=elapsed_ms,
            )

        # Replace first occurrence
        start_line = content[: content.index(old_text)].count("\n") + 1
        new_content = content.replace(old_text, new_text, 1)
        try:
            await sandbox.write_file(resolved, new_content)
        except OSError as exc:
            return ToolResult(
                output="",
                error=str(exc),
                exit_code=1,
                execution_time_ms=int((time.monotonic() - start) * 1000),
            )

        elapsed_ms = int((time.monotonic() - start) * 1000)
        return ToolResult(
            output=f"Successfully edited {resolved}",
            exit_code=0,
            execution_time_ms=elapsed_ms,
            metadata={
                "diff": {
                    "path": resolved,
                    "old_text": old_text,
                    "new_text": new_text,
                },
                "locations": [{"path": resolved, "line": start_line}],
            },
        )
