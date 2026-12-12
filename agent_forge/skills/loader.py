"""Discover and parse Agent Skills (``SKILL.md`` folders) for a run (#285).

Follows the Agent Skills specification (https://agentskills.io/specification)
and its client guide (https://agentskills.io/client-implementation/adding-skills-support):

- **Discovery** scans project and user scopes, each in ``.agent-forge/skills``,
  ``.agents/skills`` and ``.claude/skills``, plus configured extra folders.
- **Precedence** is deterministic: project beats user beats extra folders beats
  plugins, and within one scope the first folder in that order wins. Shadowed skills are
  recorded as diagnostics.
- **Parsing is lenient**: a name that breaks the spec's naming rules loads with
  a warning; a missing description or unreadable YAML skips the skill.
- **Progressive disclosure**: discovery keeps only name, description and
  location. The body is read when the model or the user activates the skill.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import yaml

from agent_forge.skills import split_front_matter

if TYPE_CHECKING:
    from collections.abc import Sequence

SkillScope = Literal["project", "user", "plugin", "extra"]

#: Folder names scanned inside each scope root, in precedence order.
SKILL_DIR_NAMES: tuple[str, ...] = (".agent-forge/skills", ".agents/skills", ".claude/skills")

_NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_MAX_NAME = 64
_MAX_DESCRIPTION = 1024
_MAX_COMPATIBILITY = 500
_MAX_SKILLS_PER_ROOT = 200
_MAX_RESOURCES_LISTED = 50
#: Front matter fields the spec defines, plus the one client extension we read.
_KNOWN_FIELDS = frozenset(
    {
        "name",
        "description",
        "license",
        "compatibility",
        "metadata",
        "allowed-tools",
        "disable-model-invocation",
    }
)
_SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv"})


@dataclass(frozen=True)
class Skill:
    """One discovered skill: the catalog entry plus where to load the rest.

    Attributes:
        name: The ``name`` from front matter (falls back to the folder name).
        description: The ``description`` from front matter.
        location: Absolute host path of the ``SKILL.md`` file.
        scope: ``project``, ``user``, ``plugin`` or ``extra``.
        model_invocable: ``False`` when the skill sets ``disable-model-invocation``;
            such skills stay out of the model's catalog and load only on request.
        compatibility: Optional environment requirements from front matter.
        allowed_tools: Optional ``allowed-tools`` value (informational only).
        license: Optional ``license`` value from front matter.
        metadata: Optional ``metadata`` mapping, keys and values as strings.
        plugin: Name of the plugin that ships the skill, when ``scope`` is ``plugin``.
    """

    name: str
    description: str
    location: Path
    scope: SkillScope
    model_invocable: bool = True
    compatibility: str = ""
    allowed_tools: str = ""
    license: str = ""
    metadata: tuple[tuple[str, str], ...] = ()
    plugin: str = ""

    @property
    def directory(self) -> Path:
        """The skill's base folder, which relative paths in its body resolve against."""
        return self.location.parent

    def read_body(self) -> str:
        """Read the instructions after the front matter (tier 2 of disclosure)."""
        text = self.location.read_text(encoding="utf-8")
        return split_front_matter(_normalize_newlines(text))[1]

    def list_resources(self, limit: int = _MAX_RESOURCES_LISTED) -> tuple[list[str], bool]:
        """List bundled files relative to the skill folder, without reading them.

        Returns:
            Up to *limit* sorted relative paths, and whether the list was cut.
        """
        found: list[str] = []
        for path in sorted(self.directory.rglob("*")):
            rel = path.relative_to(self.directory)
            if any(part in _SKIP_DIRS for part in rel.parts) or not path.is_file():
                continue
            if rel.as_posix() == "SKILL.md":
                continue
            found.append(rel.as_posix())
            if len(found) > limit:
                return found[:limit], True
        return found, False


@dataclass
class SkillCatalog:
    """Skills available to one run, keyed by name, plus discovery diagnostics."""

    skills: dict[str, Skill] = field(default_factory=dict)
    diagnostics: list[str] = field(default_factory=list)

    def model_visible(self) -> list[Skill]:
        """Skills the model may activate on its own, sorted by name."""
        return sorted((s for s in self.skills.values() if s.model_invocable), key=lambda s: s.name)

    def get(self, name: str) -> Skill | None:
        """Return the skill called *name*, if discovered."""
        return self.skills.get(name)

    def __len__(self) -> int:
        return len(self.skills)


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _load_front_matter(raw: str) -> dict[str, object]:
    """Parse YAML front matter, retrying with quoted values as the client guide suggests."""
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError:
        data = yaml.safe_load(_quote_plain_values(raw))
    if not isinstance(data, dict):
        msg = "front matter is not a mapping"
        raise ValueError(msg)
    return data


def _quote_plain_values(raw: str) -> str:
    """Quote ``key: value`` lines whose value holds a colon (common invalid YAML)."""
    lines = []
    for line in raw.split("\n"):
        match = re.match(r"^([A-Za-z0-9_-]+):\s+(.+)$", line)
        if match and ":" in match.group(2) and not match.group(2).startswith(("'", '"', "|", ">")):
            value = match.group(2).replace("'", "''")
            line = f"{match.group(1)}: '{value}'"
        lines.append(line)
    return "\n".join(lines)


def parse_skill(skill_md: Path, scope: SkillScope) -> tuple[Skill | None, list[str]]:
    """Parse one ``SKILL.md`` leniently.

    Args:
        skill_md: Path of the ``SKILL.md`` file.
        scope: Scope the folder was found in.

    Returns:
        The skill, or ``None`` when it cannot be used, and diagnostics to show.
    """
    notes: list[str] = []
    try:
        text = _normalize_newlines(skill_md.read_text(encoding="utf-8"))
        front, _body = split_front_matter(text)
        data = _load_front_matter(front)
    except (OSError, UnicodeDecodeError, ValueError, yaml.YAMLError) as exc:
        return None, [f"{skill_md}: skipped, cannot parse front matter ({exc})"]

    description = str(data.get("description") or "").strip()
    if not description:
        return None, [f"{skill_md}: skipped, description is missing"]
    folder = skill_md.parent.name
    name = str(data.get("name") or "").strip() or folder
    if name != folder:
        notes.append(f"{skill_md}: name '{name}' does not match folder '{folder}'")
    if len(name) > _MAX_NAME or not _NAME_RE.match(name):
        notes.append(f"{skill_md}: name '{name}' breaks the spec's naming rules")
    if len(description) > _MAX_DESCRIPTION:
        notes.append(f"{skill_md}: description is over {_MAX_DESCRIPTION} characters")
    compatibility = str(data.get("compatibility") or "").strip()
    if len(compatibility) > _MAX_COMPATIBILITY:
        notes.append(f"{skill_md}: compatibility is over {_MAX_COMPATIBILITY} characters")
    raw_meta = data.get("metadata")
    if raw_meta is not None and not isinstance(raw_meta, dict):
        notes.append(f"{skill_md}: metadata is not a mapping, ignored")
        raw_meta = None
    if raw_meta and any(not isinstance(v, str) for v in raw_meta.values()):
        notes.append(f"{skill_md}: metadata values should be strings")
    skill = Skill(
        name=name,
        description=description,
        location=skill_md.resolve(),
        scope=scope,
        model_invocable=not bool(data.get("disable-model-invocation", False)),
        compatibility=compatibility,
        allowed_tools=str(data.get("allowed-tools") or "").strip(),
        license=str(data.get("license") or "").strip(),
        metadata=tuple((str(k), str(v)) for k, v in (raw_meta or {}).items()),
    )
    return skill, notes


def validate_skill(folder: Path | str) -> list[str]:
    """Check one skill folder against the Agent Skills specification, strictly.

    Discovery stays lenient so a slightly wrong skill still loads. This is the
    author's check, like ``skills-ref validate``: every rule the spec states.

    Args:
        folder: The skill folder, or its ``SKILL.md``.

    Returns:
        The problems found. Empty when the skill conforms.
    """
    path = Path(folder)
    skill_md = path if path.name == "SKILL.md" else path / "SKILL.md"
    if not skill_md.is_file():
        return [f"{skill_md}: file is missing"]
    try:
        text = _normalize_newlines(skill_md.read_text(encoding="utf-8"))
        data = _strict_front_matter(split_front_matter(text)[0])
    except (OSError, UnicodeDecodeError, ValueError, yaml.YAMLError) as exc:
        return [f"{skill_md}: cannot parse front matter ({exc})"]
    problems: list[str] = []
    for key in ("name", "description"):
        value = data.get(key)
        if not isinstance(value, str) or not value.strip():
            problems.append(f"{skill_md}: required field '{key}' is missing or not text")
    _skill, notes = parse_skill(skill_md, "extra")
    problems.extend(n for n in notes if "skipped" not in n)
    for key in sorted(set(map(str, data)) - _KNOWN_FIELDS):
        problems.append(f"{skill_md}: unknown front matter field '{key}'")
    for key in ("license", "compatibility", "allowed-tools"):
        if key in data and not isinstance(data[key], str):
            problems.append(f"{skill_md}: '{key}' must be text")
    return list(dict.fromkeys(problems))


def _strict_front_matter(raw: str) -> dict[str, object]:
    data = yaml.safe_load(raw)
    if not isinstance(data, dict):
        msg = "front matter is not a mapping"
        raise ValueError(msg)
    return data


def _scan_root(root: Path) -> list[Path]:
    """Return ``SKILL.md`` files in the immediate subfolders of *root*."""
    if not root.is_dir():
        return []
    found: list[Path] = []
    for child in sorted(root.iterdir()):
        if child.name in _SKIP_DIRS or not child.is_dir():
            continue
        candidate = child / "SKILL.md"
        if candidate.is_file():
            found.append(candidate)
        if len(found) >= _MAX_SKILLS_PER_ROOT:
            break
    return found


def _inside(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root)
    except OSError:
        return False


def skill_roots(
    repo_path: Path | None,
    *,
    home: Path | None = None,
    include_project: bool = True,
    include_user: bool = True,
    extra_dirs: list[str] | tuple[str, ...] = (),
) -> list[tuple[Path, SkillScope]]:
    """Return the folders to scan, highest precedence first.

    Args:
        repo_path: Project folder, or ``None`` to skip the project scope.
        home: User home folder (defaults to :meth:`Path.home`).
        include_project: Scan the project scope.
        include_user: Scan the user scope.
        extra_dirs: Further folders that hold skill subfolders, lowest precedence.
    """
    roots: list[tuple[Path, SkillScope]] = []
    if include_project and repo_path is not None:
        roots.extend((Path(repo_path) / d, "project") for d in SKILL_DIR_NAMES)
    if include_user:
        base = home or Path.home()
        roots.extend((base / d, "user") for d in SKILL_DIR_NAMES)
    roots.extend((Path(d).expanduser(), "extra") for d in extra_dirs if str(d).strip())
    return roots


def _add_plugin_skills(catalog: SkillCatalog, plugin_skills: Sequence[Skill]) -> None:
    """Add plugin skills last; a taken name stays reachable as ``<plugin>:<name>``."""
    for skill in plugin_skills:
        if skill.name in catalog.skills:
            qualified = f"{skill.plugin}:{skill.name}"
            taken = catalog.skills[skill.name]
            catalog.diagnostics.append(
                f"{skill.location}: name taken by {taken.location}, loaded as '{qualified}'"
            )
            skill = replace(skill, name=qualified)
            if skill.name in catalog.skills:
                continue
        catalog.skills[skill.name] = skill


def discover_skills(
    repo_path: Path | str | None,
    *,
    home: Path | None = None,
    include_project: bool = True,
    include_user: bool = True,
    extra_dirs: list[str] | tuple[str, ...] = (),
    plugin_skills: Sequence[Skill] = (),
) -> SkillCatalog:
    """Discover skills for a run, applying the precedence rules above.

    Args:
        repo_path: Project folder, or ``None``.
        home: User home folder (defaults to :meth:`Path.home`).
        include_project: Scan the project scope.
        include_user: Scan the user scope.
        extra_dirs: Extra skill folders, below project and user.
        plugin_skills: Skills shipped by enabled plugins, lowest precedence. One
            whose name is taken stays reachable as ``<plugin>:<name>``.

    Returns:
        The catalog. It is empty when nothing is found.
    """
    catalog = SkillCatalog()
    seen_roots: set[Path] = set()
    roots = skill_roots(
        Path(repo_path) if repo_path is not None else None,
        home=home,
        include_project=include_project,
        include_user=include_user,
        extra_dirs=extra_dirs,
    )
    for root, scope in roots:
        try:
            resolved_root = root.resolve()
        except OSError:
            continue
        if resolved_root in seen_roots:
            continue
        seen_roots.add(resolved_root)
        project_root = Path(repo_path).resolve() if scope == "project" and repo_path else None
        for skill_md in _scan_root(root):
            if project_root is not None and not _inside(skill_md, project_root):
                # A project, or an agent that wrote to it, could link a skill to
                # a host file outside it; its text would reach the model.
                catalog.diagnostics.append(f"{skill_md}: skipped, it links outside the project")
                continue
            skill, notes = parse_skill(skill_md, scope)
            catalog.diagnostics.extend(notes)
            if skill is None:
                continue
            existing = catalog.skills.get(skill.name)
            if existing is not None:
                if existing.location != skill.location:
                    catalog.diagnostics.append(
                        f"{skill.location}: shadowed by {existing.location} ({existing.scope})"
                    )
                continue
            catalog.skills[skill.name] = skill
    _add_plugin_skills(catalog, plugin_skills)
    return catalog


__all__ = [
    "SKILL_DIR_NAMES",
    "Skill",
    "SkillCatalog",
    "SkillScope",
    "discover_skills",
    "parse_skill",
    "skill_roots",
    "validate_skill",
]
