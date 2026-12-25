"""``activate_skill``: load an Agent Skill's instructions on demand (#285).

The tool's description carries the skill catalog (name and description only),
so the first request costs about one line per skill. Calling the tool returns
the skill body wrapped in ``<skill_content>`` with a list of bundled files.
With ``file`` set, it returns one bundled file instead (tier 3).

Skill files are read on the host, confined to the skill's folder. Nothing in a
skill runs on the host: when a skill outside the workspace bundles scripts, the
tool copies the folder into the sandbox's temporary directory, and the model
runs them with the shell tool, which goes through the usual ``ApprovalGate``.
"""

from __future__ import annotations

import base64
import io
import shlex
import tarfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.contained_files import read_file
from agent_forge.tools.base import Tool, ToolResult
from agent_forge.workspace_root import under_root, workspace_root

if TYPE_CHECKING:
    from agent_forge.sandbox.base import Sandbox
    from agent_forge.skills.loader import Skill, SkillCatalog

ACTIVATE_SKILL_TOOL_NAME = "activate_skill"

_MAX_FILE_CHARS = 60_000
_MAX_STAGE_BYTES = 2 * 1024 * 1024
_CHUNK_CHARS = 96_000
_STAGE_DIR = "agent-forge-skills"


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


class ActivateSkillTool(Tool):
    """Return a skill's instructions, or one of its bundled files."""

    def __init__(self, catalog: SkillCatalog, repo_path: Path | str | None = None) -> None:
        """Bind the tool to the skills discovered for this run.

        Args:
            catalog: Discovered skills. Only model-invocable ones are listed.
            repo_path: Host path of the workspace, used to map project skills
                onto their path inside the sandbox.
        """
        self._catalog = catalog
        self._repo_path = Path(repo_path).resolve() if repo_path else None
        self._staged: dict[str, str] = {}

    @property
    def catalog(self) -> SkillCatalog:
        """The skills this tool can load."""
        return self._catalog

    @property
    def name(self) -> str:
        return ACTIVATE_SKILL_TOOL_NAME

    @property
    def side_effecting(self) -> bool:
        return False

    @property
    def description(self) -> str:
        lines = [
            "Load a skill: task-specific instructions written as Agent Skills. "
            "When the task matches a skill's description, call this tool with its name "
            "before you start, then follow the instructions it returns. "
            "Pass `file` to read a file the skill bundles (for example references/guide.md). "
            "Run bundled scripts with the shell tool at the path the skill reports. "
            "If its instructions were summarized away, load it again.",
            "",
            "<available_skills>",
        ]
        for skill in self._catalog.model_visible():
            lines.append(f"<skill><name>{skill.name}</name>")
            lines.append(f"<description>{skill.description}</description></skill>")
        lines.append("</available_skills>")
        return "\n".join(lines)

    @property
    def parameters(self) -> dict[str, Any]:
        names = [s.name for s in self._catalog.model_visible()]
        return {
            "type": "object",
            "properties": {
                "name": {"type": "string", "enum": names, "description": "Skill name."},
                "file": {
                    "type": "string",
                    "description": "Optional path of a bundled file, relative to the skill folder.",
                },
            },
            "required": ["name"],
        }

    def approval_summary(self, arguments: dict[str, Any]) -> str:
        return f"Load skill '{arguments.get('name', '')}'."

    def _sandbox_dir(self, skill: Skill) -> str | None:
        """Path of the skill folder inside the sandbox when it lives in the workspace."""
        if self._repo_path is None or not _is_within(skill.directory, self._repo_path):
            return None
        rel = skill.directory.relative_to(self._repo_path).as_posix()
        return under_root(rel, workspace_root())

    async def _stage(self, skill: Skill, sandbox: Sandbox) -> str | None:
        """Copy a skill folder that holds scripts into the sandbox's temp folder."""
        if skill.name in self._staged:
            return self._staged[skill.name]
        if not (skill.directory / "scripts").is_dir():
            return None
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            for path in sorted(skill.directory.rglob("*")):
                if path.is_symlink() or not path.is_file():
                    continue
                archive.add(path, arcname=path.relative_to(skill.directory).as_posix())
        payload = buffer.getvalue()
        if len(payload) > _MAX_STAGE_BYTES:
            return None
        encoded = base64.b64encode(payload).decode("ascii")
        root = f'"${{TMPDIR:-/tmp}}/{_STAGE_DIR}"'
        archive_path = f'"$r/{skill.name}.tgz.b64"'
        prepare = f'r={root}; mkdir -p "$r" && : > {archive_path}'
        if (await sandbox.exec(prepare, timeout_seconds=30)).exit_code != 0:
            return None
        # One shell argument holds at most 128 KiB on Linux, so append in chunks.
        for start in range(0, len(encoded), _CHUNK_CHARS):
            chunk = shlex.quote(encoded[start : start + _CHUNK_CHARS])
            append = f"r={root}; printf %s {chunk} >> {archive_path}"
            if (await sandbox.exec(append, timeout_seconds=30)).exit_code != 0:
                return None
        unpack = (
            f'r={root}; d="$r/{skill.name}"; rm -rf "$d" && mkdir -p "$d" && '
            f'base64 -d < {archive_path} | tar -xzf - -C "$d" && rm -f {archive_path} && '
            'printf %s "$d"'
        )
        result = await sandbox.exec(unpack, timeout_seconds=60)
        if result.exit_code != 0 or not result.stdout.strip():
            return None
        staged = result.stdout.strip().splitlines()[-1]
        self._staged[skill.name] = staged
        return staged

    def _read_file(self, skill: Skill, rel: str) -> ToolResult:
        target = (skill.directory / rel).resolve()
        if not _is_within(target, skill.directory.resolve()) or not target.is_file():
            return ToolResult(
                output="", error=f"No file '{rel}' in skill '{skill.name}'.", exit_code=1
            )
        try:
            root = skill.directory.resolve()
            text = read_file(root, target.relative_to(root).as_posix()).decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return ToolResult(output="", error=f"Cannot read '{rel}': {exc}", exit_code=1)
        if len(text) > _MAX_FILE_CHARS:
            text = text[:_MAX_FILE_CHARS] + "\n[... truncated ...]"
        return ToolResult(
            output=f'<skill_file skill="{skill.name}" path="{rel}">\n{text}\n</skill_file>',
            metadata={"skill": skill.name, "file": rel},
        )

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
        name = str(arguments.get("name", "")).strip()
        skill = self._catalog.get(name)
        if skill is None:
            known = ", ".join(s.name for s in self._catalog.model_visible()) or "none"
            return ToolResult(
                output="", error=f"Unknown skill '{name}'. Known: {known}.", exit_code=1
            )
        rel = str(arguments.get("file") or "").strip()
        if rel:
            return self._read_file(skill, rel)
        return await self.render_activation(skill, sandbox)

    async def render_activation(self, skill: Skill, sandbox: Sandbox | None) -> ToolResult:
        """Build the ``<skill_content>`` block for *skill* (also used for ``/skill`` in chat)."""
        try:
            body = skill.read_body()
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            return ToolResult(
                output="", error=f"Cannot load skill '{skill.name}': {exc}", exit_code=1
            )
        resources, cut = skill.list_resources()
        run_dir = self._sandbox_dir(skill)
        if run_dir is None and sandbox is not None:
            run_dir = await self._stage(skill, sandbox)
        parts = [f'<skill_content name="{skill.name}">', body, ""]
        if skill.compatibility:
            parts.append(f"Compatibility: {skill.compatibility}")
        if run_dir:
            parts.append(f"Skill folder in the sandbox: {run_dir}")
            parts.append(
                "Relative paths in this skill resolve against that folder. "
                "Run scripts through their interpreter, "
                "for example `python3 <folder>/scripts/x.py`."
            )
        else:
            parts.append(
                f"Read bundled files with {ACTIVATE_SKILL_TOOL_NAME}(name, file=<relative path>)."
            )
        if resources:
            parts.append("<skill_resources>")
            parts.extend(f"  <file>{r}</file>" for r in resources)
            if cut:
                parts.append("  <!-- list truncated -->")
            parts.append("</skill_resources>")
        parts.append("</skill_content>")
        return ToolResult(
            output="\n".join(parts),
            metadata={"skill": skill.name, "scope": skill.scope, "sandbox_dir": run_dir or ""},
        )


__all__ = ["ACTIVATE_SKILL_TOOL_NAME", "ActivateSkillTool"]
