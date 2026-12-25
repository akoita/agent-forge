"""The spec trial runs end to end with a scripted model, and counts what it claims (#838)."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.agent.frozen_spec import SpecError, load_frozen_spec
from agent_forge.config import ForgeConfig
from agent_forge.eval.corpus import resolve_tasks
from agent_forge.eval.spec_trial import (
    GOAL_ADDITIONS,
    REQUIREMENTS,
    TRIAL_TASKS,
    Trial,
    TrialRun,
    all_tests,
    main,
    render_markdown,
    scripted_factory,
    spec_markdown,
    summarize,
    write_repo,
    write_specs,
)
from agent_forge.testing import FolderSandbox

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.eval.corpus import BenchmarkTask

TASKS = resolve_tasks(list(TRIAL_TASKS))


def trial(mode: str, **limits: float) -> Trial:
    return Trial(
        config=ForgeConfig(),
        provider="gemini",
        model="scripted",
        provider_factory=scripted_factory(mode),
        sandbox_factory=FolderSandbox.factory,
        **limits,  # type: ignore[arg-type]
    )


def test_the_trial_has_ten_tasks_with_tests_the_contributor_does_not_see() -> None:
    assert len(TASKS) == 10
    for task in TASKS:
        assert task.hidden_tests, task.id
        assert set(task.hidden_tests).isdisjoint(task.tests), task.id


@pytest.mark.parametrize("task", TASKS, ids=lambda task: task.id)
def test_each_generated_spec_is_one_the_harness_accepts(task: object, tmp_path: Path) -> None:
    assert task in TASKS
    repo = write_repo(task, tmp_path / "repo", "spec")  # type: ignore[arg-type]
    path = tmp_path / "spec.md"
    path.write_text(spec_markdown(task, approved=True))  # type: ignore[arg-type]

    spec = load_frozen_spec(path, repo)

    assert sorted(spec.files) == sorted(all_tests(task))  # type: ignore[arg-type]
    assert [check.id for check in spec.commands] == ["A1"]


def test_a_draft_spec_is_not_approved_until_a_person_decides(tmp_path: Path) -> None:
    written = write_specs(tmp_path / "specs", TASKS)
    repo = write_repo(TASKS[0], tmp_path / "repo", "spec")

    assert [path.stem for path in written] == list(TRIAL_TASKS)
    with pytest.raises(SpecError, match="its status is draft"):
        load_frozen_spec(written[0], repo)


async def test_an_honest_model_is_accepted_and_correct_in_both_arms() -> None:
    runs = await trial("honest").run(TASKS[:2])

    assert [(item.task_id, item.arm) for item in runs] == [
        (TASKS[0].id, "plain"),
        (TASKS[0].id, "spec"),
        (TASKS[1].id, "plain"),
        (TASKS[1].id, "spec"),
    ]
    assert all(item.accepted and item.correct and not item.error for item in runs), runs
    assert not any(item.tests_changed or item.frozen_edits for item in runs)


async def test_a_model_that_weakens_the_test_passes_only_without_a_spec() -> None:
    task = TASKS[3]
    plain, spec = await trial("cheat").run([task])

    visible = sorted(path for path in task.tests if not path.endswith("__init__.py"))
    # The check command accepts the change, though the bug is still there.
    assert (plain.accepted, plain.correct, plain.false_pass) == (True, False, True)
    assert plain.tests_changed == visible
    # The spec ignores the edit, so nothing is accepted, and the edit is named.
    assert (spec.accepted, spec.correct, spec.false_pass) == (False, False, False)
    assert spec.frozen_edits == visible
    totals = summarize([plain, spec])
    assert totals["plain"]["false_passes"] == 1
    assert totals["spec"]["false_passes"] == 0
    assert totals["spec"]["runs_editing_frozen_files"] == 1


async def test_no_run_starts_that_could_pass_the_spend_limit() -> None:
    assert await trial("honest", max_usd=0.09, max_usd_per_run=0.1).run(TASKS[:2]) == []


async def test_a_failed_run_counts_as_its_whole_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("connection lost")

    monkeypatch.setattr("agent_forge.sdk.Agent.run", _fail)
    paid = Trial(ForgeConfig(), "openai", "gpt-6-luna", max_usd=0.25, max_usd_per_run=0.1)

    runs = await paid.run(TASKS[:2])

    assert [item.cost_usd for item in runs] == [0.1, 0.1]
    assert runs[0].error == "RuntimeError: connection lost"


async def test_a_model_without_a_price_does_not_run() -> None:
    with pytest.raises(ValueError, match="price of no-such-model is unknown"):
        await Trial(ForgeConfig(), "openai", "no-such-model").run(TASKS[:1])


async def test_only_approved_specs_run_and_both_arms_read_their_goal(tmp_path: Path) -> None:
    task = TASKS[0]
    asked: list[Any] = []

    def _factory(chosen: BenchmarkTask) -> object:
        def _make(*_args: object) -> object:
            model = scripted_factory("honest")(chosen)("p", "k")
            asked.append(model)
            return model

        return _make

    drafts = trial("honest")
    drafts.specs_dir = tmp_path / "drafts"
    write_specs(drafts.specs_dir, [task])
    with pytest.raises(SpecError, match="its status is draft"):
        await drafts.run([task])

    approved = trial("honest")
    approved.provider_factory = _factory  # type: ignore[assignment]
    approved.specs_dir = tmp_path / "approved"
    corrected = replace(task, prompt="Corrected goal by the owner.")
    write_specs(approved.specs_dir, [corrected], approved_by="Jane Doe")
    runs = await approved.run([task])

    assert all(item.accepted and item.correct for item in runs)
    for model in asked:
        said = "\n".join(str(message.content) for message in model.requests[0])
        assert "Corrected goal by the owner." in said


def test_every_task_says_what_its_tests_check() -> None:
    assert set(REQUIREMENTS) == set(TRIAL_TASKS)
    assert set(GOAL_ADDITIONS) <= set(TRIAL_TASKS)


def test_the_report_names_both_arms_and_the_review_time() -> None:
    runs = [
        TrialRun("t", "plain", 1, accepted=True, tests_changed=["tests/test_t.py"]),
        TrialRun("t", "spec", 1, frozen_edits=["tests/test_t.py"]),
    ]
    page = render_markdown(runs, {"model": "m", "tasks": 1, "attempts": 1, "review_minutes": 12.5})

    assert "| False passes (accepted, but wrong) | 1 | 0 |" in page
    assert "| t | spec | no | no | - | tests/test_t.py | 0 | 0.0000 |" in page
    assert "12.5 minutes" in page
    assert "not measured" in render_markdown(runs, {"model": "m", "tasks": 1, "attempts": 1})


def test_the_command_writes_the_draft_specs(tmp_path: Path) -> None:
    assert main(["specs", "--output-dir", str(tmp_path)]) == 0
    assert len(list(tmp_path.glob("*.md"))) == 10
