"""Runs without a repository, app instructions and profiles (#572)."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_forge import Agent
from agent_forge.testing import FolderSandbox, ScriptedModel, call, init_repo, reply


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_FORGE_SKILLS_ENABLED", "false")


def _agent(model: ScriptedModel, **kwargs: object) -> Agent:
    return Agent(
        provider="anthropic",
        model="claude-haiku-5-5",
        api_key="unused",
        provider_factory=model.factory,
        sandbox_factory=FolderSandbox.factory,
        max_iterations=6,
        **kwargs,  # type: ignore[arg-type]
    )


def _system_prompt(model: ScriptedModel) -> str:
    return model.requests[0][0].content or ""


def test_scratch_run_is_seeded_and_removed() -> None:
    model = ScriptedModel(
        [
            call("read_file", path="data.csv"),
            call("write_file", path="out.txt", content="2"),
            reply("2 rows"),
        ]
    )
    result = _agent(model).run_sync(
        "Count rows", files={"data.csv": "a\nb\n", "raw/x.bin": b"\x00"}
    )

    assert result.state == "completed", result.error
    assert result.message == "2 rows"
    assert "a\nb" in (model.requests[1][-1].content or "")
    assert result.workspace
    assert not Path(result.workspace).exists()
    assert "autonomous agent" in _system_prompt(model)  # the general guidance


def test_keep_workspace_returns_the_folder(tmp_path: Path) -> None:
    model = ScriptedModel([call("write_file", path="report.md", content="# Hi"), reply("done")])
    result = _agent(model).run_sync("Write a report", keep_workspace=True)
    try:
        assert (Path(result.workspace) / "report.md").read_text(encoding="utf-8") == "# Hi"
    finally:
        import shutil

        shutil.rmtree(result.workspace, ignore_errors=True)


def test_scratch_run_with_outputs_and_check() -> None:
    model = ScriptedModel([call("write_file", path="out/sum.txt", content="5\n"), reply("ok")])
    result = _agent(model).run_sync(
        "Add 2 and 3 into out/sum.txt",
        files={"numbers.txt": "2 3\n"},
        outputs=["out/sum.txt"],
        verify_command='test "$(cat out/sum.txt)" = 5',
    )
    assert result.state == "completed", result.error
    assert result.artifacts == {"out/sum.txt": b"5\n"}


def test_files_need_a_scratch_run(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", {"a": "b"})
    with pytest.raises(ValueError, match="without repo"):
        _agent(ScriptedModel([])).run_sync("x", repo=repo, files={"a": "c"})
    with pytest.raises(ValueError, match="inside the workspace"):
        _agent(ScriptedModel([])).run_sync("x", files={"../evil": "c"})


def test_instructions_are_added_after_the_rules(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", {"a.txt": "A"})
    model = ScriptedModel([reply("Bonjour.")])
    _agent(model, instructions="Answer in French.").run_sync("Greet", repo=repo)
    prompt = _system_prompt(model)
    assert "## Instructions from the app\nAnswer in French." in prompt
    assert prompt.index("You are Agent Forge.") < prompt.index("Instructions from the app")


def test_repo_runs_keep_the_coding_guidance(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", {"a.txt": "A"})
    model = ScriptedModel([reply("ok")])
    _agent(model).run_sync("Look", repo=repo)
    assert "autonomous agent. You are given a task and a workspace" not in _system_prompt(model)


def test_profile_sets_guidance_and_defaults(tmp_path: Path) -> None:
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    (profiles / "writer.yaml").write_text(
        "id: writer\nname: Writer\ntask_guidance: You write short essays.\n"
        "prompt_scope: Never use bullet points.\nmax_iterations: 3\nreasoning_effort: low\n",
        encoding="utf-8",
    )
    model = ScriptedModel([reply("An essay.")])
    agent = _agent(model, profile="writer", profiles_dir=profiles)
    assert agent.config.agent.reasoning_effort == "low"
    result = agent.run_sync("Write about rain")
    prompt = _system_prompt(model)
    assert "You write short essays." in prompt
    assert "Never use bullet points." in prompt
    assert result.run.config.profile_id == "writer"


def test_profile_max_iterations_default(tmp_path: Path) -> None:
    profiles = tmp_path / "p"
    profiles.mkdir()
    (profiles / "brief.yaml").write_text(
        "id: brief\nname: Brief\nmax_iterations: 3\n", encoding="utf-8"
    )
    agent = Agent(api_key="unused", profile="brief", profiles_dir=profiles)
    assert agent.config.agent.max_iterations == 3
    with pytest.raises(KeyError):
        Agent(api_key="unused", profile="missing-profile")
