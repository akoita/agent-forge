"""`agent-forge held`, the question in the terminal, and Studio's keep and remove buttons."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner

from agent_forge import held_files
from agent_forge.agent.approvals import KEEP_NEW_FILES, PROTECTED_WRITE_CATEGORY, ApprovalRequest
from agent_forge.cli import main
from agent_forge.cli.access_prompt import ask_in_terminal
from agent_forge.config import ForgeConfig, load_config

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def held(tmp_path: Path) -> held_files.HeldFiles:
    root = tmp_path / "project"
    (root / ".vscode").mkdir(parents=True)
    (root / ".vscode/tasks.json").write_text('{"tasks": []}\n')
    found, _ = held_files.hold(root, [".vscode"], origin="make editor")
    assert found is not None
    return found


def _run(*args: str, answer: str = "") -> Any:
    return CliRunner().invoke(main, ["held", *args], input=answer)


def test_list_show_and_keep(held: held_files.HeldFiles, tmp_path: Path) -> None:
    listed = _run()
    assert held.id in listed.output
    assert ".vscode/tasks.json" in listed.output
    shown = _run("show", held.id)
    assert '  | {"tasks": []}' in shown.output
    assert "  | make editor" in shown.output
    assert _run("keep", held.id).output == "Put back 1 file.\n"
    assert (tmp_path / "project/.vscode/tasks.json").read_text() == '{"tasks": []}\n'
    assert _run().output == "Nothing is held.\n"
    assert _run("keep", held.id).exit_code == 1


def test_remove_asks_first(held: held_files.HeldFiles) -> None:
    assert _run("remove", held.id, answer="n\n").exit_code == 1
    assert held_files.list_held() == [held]
    assert _run("remove", held.id, answer="y\n").exit_code == 0
    assert held_files.list_held() == []


def test_keep_into_another_folder(held: held_files.HeldFiles, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    (tmp_path / "project").rmdir()
    assert "is gone" in _run("keep", held.id).output
    assert _run("keep", held.id, "--into", str(other)).exit_code == 0
    assert (other / ".vscode/tasks.json").exists()
    assert held_files.list_held() == []


@pytest.mark.asyncio
async def test_the_terminal_shows_the_files(
    held: held_files.HeldFiles, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("click.prompt", lambda text, **_: print(text) or "y")
    arguments = held_files.describe(held)
    request = ApprovalRequest(KEEP_NEW_FILES, arguments, PROTECTED_WRITE_CATEGORY, "why")
    answer = await ask_in_terminal(request)
    assert answer.approved
    out = capsys.readouterr()
    assert '.vscode/tasks.json\n  | {"tasks": []}' in out.err
    assert "always" not in out.out


def test_the_users_own_paths_come_from_the_user_only(tmp_path: Path) -> None:
    user, project = tmp_path / "user.toml", tmp_path / "agent-forge.toml"
    user.write_text('[security]\nprotected_paths = ["./.envrc", ".husky/"]\n')
    project.write_text("[security]\nprotected_paths = []\n")
    config = load_config(user_path=user, project_path=project)
    assert config.security.protected_paths == [".envrc", ".husky"]


@pytest.mark.parametrize("path", ["/etc", "~/x", "../x", "a/../../b", "*.sh", " "])
def test_a_path_outside_the_project_is_refused(path: str) -> None:
    with pytest.raises(ValueError, match="must be a path inside a project"):
        ForgeConfig(**json.loads(json.dumps({"security": {"protected_paths": [path]}})))
