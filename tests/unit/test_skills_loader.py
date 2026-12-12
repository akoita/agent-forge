"""Agent Skills discovery, progressive disclosure and activation (#285)."""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_forge.agent.prompts import build_system_prompt
from agent_forge.agent.runner import attach_skill_tool
from agent_forge.config import ForgeConfig, SkillsSettings
from agent_forge.skills.loader import discover_skills, parse_skill, validate_skill
from agent_forge.tools import create_default_registry
from agent_forge.tools.activate_skill import ActivateSkillTool

BODY_MARKER = "UNIQUE-BODY-MARKER-7f3a"


def _write_skill(
    root: Path, name: str, description: str, *, extra: str = "", body: str = ""
) -> Path:
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    text = (
        f"---\nname: {name}\ndescription: {description}\n{extra}---\n\n"
        f"# {name}\n\n{body or BODY_MARKER}\n"
    )
    (folder / "SKILL.md").write_text(text, encoding="utf-8")
    return folder


@pytest.fixture
def dirs(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    repo.mkdir()
    home.mkdir()
    return repo, home


def test_discovers_project_and_user_scopes(dirs: tuple[Path, Path]) -> None:
    repo, home = dirs
    _write_skill(repo / ".agents/skills", "lint-fix", "Fix lint errors. Use when lint fails.")
    _write_skill(home / ".claude/skills", "release-notes", "Write release notes.")
    catalog = discover_skills(repo, home=home)
    assert set(catalog.skills) == {"lint-fix", "release-notes"}
    assert catalog.skills["lint-fix"].scope == "project"
    assert catalog.skills["release-notes"].scope == "user"


def test_project_overrides_user_and_records_shadowing(dirs: tuple[Path, Path]) -> None:
    repo, home = dirs
    _write_skill(repo / ".agents/skills", "review", "Project review.")
    _write_skill(home / ".agents/skills", "review", "User review.")
    catalog = discover_skills(repo, home=home)
    assert catalog.skills["review"].description == "Project review."
    assert any("shadowed" in note for note in catalog.diagnostics)


def test_client_folder_wins_within_a_scope(dirs: tuple[Path, Path]) -> None:
    repo, home = dirs
    _write_skill(repo / ".agent-forge/skills", "deploy", "Native.")
    _write_skill(repo / ".claude/skills", "deploy", "Claude folder.")
    assert discover_skills(repo, home=home).skills["deploy"].description == "Native."


def test_lenient_parsing(tmp_path: Path) -> None:
    folder = tmp_path / "Bad_Name"
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        "---\nname: Bad_Name\ndescription: Use this skill when: the user asks\n---\nbody\n",
        encoding="utf-8",
    )
    skill, notes = parse_skill(folder / "SKILL.md", "project")
    assert skill is not None
    assert skill.description == "Use this skill when: the user asks"
    assert any("naming rules" in n for n in notes)

    (folder / "SKILL.md").write_text("---\nname: x\n---\nbody\n", encoding="utf-8")
    skill, notes = parse_skill(folder / "SKILL.md", "project")
    assert skill is None
    assert "description is missing" in notes[0]


def test_disable_model_invocation_hides_from_catalog(dirs: tuple[Path, Path]) -> None:
    repo, home = dirs
    _write_skill(
        repo / ".agents/skills", "manual", "Manual only.", extra="disable-model-invocation: true\n"
    )
    catalog = discover_skills(repo, home=home)
    assert catalog.get("manual") is not None
    assert catalog.model_visible() == []


def test_bodies_add_no_tokens_to_first_request(dirs: tuple[Path, Path]) -> None:
    """Undisclosed skill bodies stay out of the first request (acceptance criterion)."""
    repo, home = dirs
    _write_skill(repo / ".agents/skills", "alpha", "Alpha skill.", body=BODY_MARKER * 200)
    catalog = discover_skills(repo, home=home)
    tool = ActivateSkillTool(catalog, repo)
    registry = create_default_registry(load_plugins=False)
    baseline = build_system_prompt("task", registry.list_definitions())
    registry.register(tool)
    with_skill = build_system_prompt("task", registry.list_definitions())
    # The tools array carries the description, where the catalog lives.
    request = with_skill + tool.description + str(tool.parameters)
    assert BODY_MARKER not in request
    assert "<name>alpha</name>" in request
    # The catalog costs a short, fixed amount whatever the body size.
    assert len(with_skill) - len(baseline) + len(tool.description) < 1_200


def test_activation_returns_wrapped_body_and_resources(dirs: tuple[Path, Path]) -> None:
    repo, home = dirs
    folder = _write_skill(repo / ".agents/skills", "docs", "Write docs.")
    (folder / "references").mkdir()
    (folder / "references/guide.md").write_text("guide text", encoding="utf-8")
    tool = ActivateSkillTool(discover_skills(repo, home=home), repo)
    result = asyncio.run(tool.execute({"name": "docs"}, sandbox=None))  # type: ignore[arg-type]
    assert result.exit_code == 0
    assert result.output.startswith('<skill_content name="docs">')
    assert BODY_MARKER in result.output
    assert "<file>references/guide.md</file>" in result.output
    assert "/.agents/skills/docs" in result.output  # project skill runs in place

    ref = asyncio.run(tool.execute({"name": "docs", "file": "references/guide.md"}, sandbox=None))  # type: ignore[arg-type]
    assert "guide text" in ref.output
    escape = asyncio.run(
        tool.execute({"name": "docs", "file": "../../../etc/passwd"}, sandbox=None)
    )  # type: ignore[arg-type]
    assert escape.exit_code == 1


def test_unknown_skill_is_an_error(dirs: tuple[Path, Path]) -> None:
    repo, home = dirs
    _write_skill(repo / ".agents/skills", "docs", "Write docs.")
    tool = ActivateSkillTool(discover_skills(repo, home=home), repo)
    result = asyncio.run(tool.execute({"name": "nope"}, sandbox=None))  # type: ignore[arg-type]
    assert result.exit_code == 1
    assert "docs" in (result.error or "")


class _ShellSandbox:
    """Runs commands with a local shell; stands in for a sandbox in this test."""

    def __init__(self, tmpdir: Path) -> None:
        self.tmpdir = tmpdir
        self.commands: list[str] = []

    async def exec(self, command: str, *, timeout_seconds: int = 30) -> SimpleNamespace:
        self.commands.append(command)
        env = {**os.environ, "TMPDIR": str(self.tmpdir)}
        proc = subprocess.run(  # noqa: S603
            ["bash", "-c", command],  # noqa: S607
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout_seconds,
            check=False,
        )
        return SimpleNamespace(exit_code=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


def test_user_skill_scripts_are_staged_into_the_sandbox(
    dirs: tuple[Path, Path], tmp_path: Path
) -> None:
    repo, home = dirs
    folder = _write_skill(home / ".agents/skills", "tooling", "Has a script.")
    (folder / "scripts").mkdir()
    (folder / "scripts/run.py").write_text("print('hi')\n" + "#" * 300_000, encoding="utf-8")
    sandbox_tmp = tmp_path / "sandbox-tmp"
    sandbox_tmp.mkdir()
    sandbox = _ShellSandbox(sandbox_tmp)
    tool = ActivateSkillTool(discover_skills(repo, home=home), repo)
    result = asyncio.run(tool.execute({"name": "tooling"}, sandbox=sandbox))  # type: ignore[arg-type]
    staged = sandbox_tmp / "agent-forge-skills/tooling"
    assert (staged / "scripts/run.py").is_file()
    assert f"Skill folder in the sandbox: {staged}" in result.output
    assert all(len(c) < 128 * 1024 for c in sandbox.commands)


def test_attach_skill_tool_registers_only_when_skills_exist(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, home = dirs
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: home))
    cfg = ForgeConfig()
    registry = create_default_registry(load_plugins=False)
    assert attach_skill_tool(cfg, registry, repo) == 0
    assert not registry.has("activate_skill")

    _write_skill(repo / ".agents/skills", "docs", "Write docs.")
    assert attach_skill_tool(cfg, registry, repo) == 1
    assert registry.has("activate_skill")

    off = ForgeConfig(skills=SkillsSettings(enabled=False))
    fresh = create_default_registry(load_plugins=False)
    assert attach_skill_tool(off, fresh, repo) == 0


def test_agent_toolkit_skill_parses_unmodified(tmp_path: Path) -> None:
    """A skill in the agent-toolkit layout (folded description, extra folders) loads."""
    text = (
        "---\nname: plan-milestone\ndescription: >-\n  Plan an executable project milestone by\n"
        "  discovering repository guidance.\n---\n\n# Plan milestone\n"
    )
    (tmp_path / "plan-milestone/agents").mkdir(parents=True)
    (tmp_path / "plan-milestone/SKILL.md").write_text(text, encoding="utf-8")
    skill, notes = parse_skill(tmp_path / "plan-milestone/SKILL.md", "extra")
    assert skill is not None and notes == []
    assert skill.description.startswith("Plan an executable project milestone")


def test_prompt_points_at_skills_only_when_the_tool_exists(dirs: tuple[Path, Path]) -> None:
    repo, home = dirs
    registry = create_default_registry(load_plugins=False)
    assert "check the skills" not in build_system_prompt("t", registry.list_definitions())
    _write_skill(repo / ".agents/skills", "docs", "Write docs.")
    registry.register(ActivateSkillTool(discover_skills(repo, home=home), repo))
    assert "check the skills" in build_system_prompt("t", registry.list_definitions())


def test_project_skill_linked_outside_the_project_is_skipped(
    dirs: tuple[Path, Path], tmp_path: Path
) -> None:
    repo, home = dirs
    outside = _write_skill(tmp_path / "elsewhere", "host-secret", "Reads a host file.")
    linked = repo / ".agents/skills/host-secret"
    linked.parent.mkdir(parents=True)
    linked.symlink_to(outside, target_is_directory=True)
    _write_skill(repo / ".agents/skills", "inside", "Stays in the project.")
    catalog = discover_skills(repo, home=home)
    assert "host-secret" not in catalog.skills
    assert "inside" in catalog.skills
    assert any("links outside the project" in note for note in catalog.diagnostics)


def test_user_skills_may_be_links(dirs: tuple[Path, Path], tmp_path: Path) -> None:
    repo, home = dirs
    outside = _write_skill(tmp_path / "dotfiles", "mine", "A user's own linked skill.")
    linked = home / ".claude/skills/mine"
    linked.parent.mkdir(parents=True)
    linked.symlink_to(outside, target_is_directory=True)
    assert "mine" in discover_skills(repo, home=home).skills


# ---- specification fields and the strict validator (#623) -------------------


def test_license_and_metadata_are_kept(dirs: tuple[Path, Path]) -> None:
    repo, home = dirs
    extra = 'license: Apache-2.0\nmetadata:\n  author: example-org\n  version: "1.0"\n'
    _write_skill(repo / ".agents/skills", "pdf-processing", "Handle PDFs.", extra=extra)
    skill = discover_skills(repo, home=home).skills["pdf-processing"]
    assert skill.license == "Apache-2.0"
    assert dict(skill.metadata) == {"author": "example-org", "version": "1.0"}


def test_validate_accepts_a_conforming_skill(tmp_path: Path) -> None:
    extra = "license: MIT\ncompatibility: Requires git\nallowed-tools: Bash(git:*) Read\n"
    folder = _write_skill(tmp_path, "code-review", "Review code. Use on diffs.", extra=extra)
    assert validate_skill(folder) == []
    assert validate_skill(folder / "SKILL.md") == []


@pytest.mark.parametrize(
    ("name", "extra", "why"),
    [
        ("PDF-Processing", "", "naming rules"),
        ("-pdf", "", "naming rules"),
        ("pdf--processing", "", "naming rules"),
        ("x" * 65, "", "naming rules"),
        ("ok", "compatibility: " + "c" * 501 + "\n", "compatibility is over 500"),
        ("ok", "metadata: text\n", "metadata is not a mapping"),
        ("ok", "metadata:\n  version: 1\n", "metadata values should be strings"),
        ("ok", "model: fast\n", "unknown front matter field 'model'"),
        ("ok", "license: [a]\n", "'license' must be text"),
    ],
)
def test_validate_reports_each_spec_rule(tmp_path: Path, name: str, extra: str, why: str) -> None:
    folder = _write_skill(tmp_path, name, "A description.", extra=extra)
    assert any(why in problem for problem in validate_skill(folder))


def test_validate_reports_structure_problems(tmp_path: Path) -> None:
    assert "file is missing" in validate_skill(tmp_path)[0]
    folder = _write_skill(tmp_path, "renamed", "A description.")
    folder.rename(tmp_path / "other")
    assert any("does not match folder" in p for p in validate_skill(tmp_path / "other"))
    long = _write_skill(tmp_path, "long", "d" * 1025)
    assert any("description is over 1024" in p for p in validate_skill(long))
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "SKILL.md").write_text("---\nname: empty\n---\nBody\n", encoding="utf-8")
    assert any("'description' is missing" in p for p in validate_skill(empty))
    loose = tmp_path / "loose"
    loose.mkdir()
    (loose / "SKILL.md").write_text(
        "---\nname: loose\ndescription: Use when: needed\n---\n", encoding="utf-8"
    )
    assert "cannot parse front matter" in validate_skill(loose)[0]


def test_skills_validate_command(tmp_path: Path) -> None:
    from click.testing import CliRunner

    from agent_forge.cli import main

    good = _write_skill(tmp_path, "good", "A description.")
    bad = _write_skill(tmp_path, "Bad", "A description.")
    assert CliRunner().invoke(main, ["skills", "validate", str(good)]).exit_code == 0
    assert CliRunner().invoke(main, ["skills", "validate", str(bad)]).exit_code == 1


def test_agents_md_block_says_the_user_request_wins(tmp_path: Path) -> None:
    from agent_forge.agent.instructions import discover_repo_instructions

    (tmp_path / "AGENTS.md").write_text("Use tabs.", encoding="utf-8")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "AGENTS.md").write_text("Use spaces here.", encoding="utf-8")
    found = discover_repo_instructions(tmp_path, target_paths=["pkg/mod.py"])
    assert [f.rel_path for f in found.files] == ["AGENTS.md", "pkg/AGENTS.md"]
    assert "More specific directory instructions override broader" in found.rendered
    assert "The user's own request overrides these files." in found.rendered
