"""Tests for the swarm playbook skill and saved swarm plans (#399)."""

from __future__ import annotations

import asyncio
import re
from importlib import resources
from typing import TYPE_CHECKING

import pytest
import yaml

from agent_forge.skills import bundled_skill_body, split_front_matter
from agent_forge.super_agent.supervisor import (
    NullSandbox,
    build_supervisor_prompt,
    create_supervisor_registry,
)
from agent_forge.super_agent.swarm_plans import SwarmPlanError, list_plans, load_plan, merge_plan
from tests.unit.test_swarm_review import _Readers, _services
from tests.unit.test_swarm_review import repo as repo

if TYPE_CHECKING:
    from pathlib import Path

# Agent Skills format (agentskills.io specification): allowed front matter fields and limits.
_ALLOWED_FIELDS = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def test_swarm_skill_follows_the_agent_skills_format() -> None:
    folder = resources.files("agent_forge.skills") / "swarm"
    meta_text, body = split_front_matter((folder / "SKILL.md").read_text(encoding="utf-8"))
    meta = yaml.safe_load(meta_text)
    assert set(meta) <= _ALLOWED_FIELDS
    assert meta["name"] == "swarm" == folder.name
    assert _NAME.match(meta["name"]) and len(meta["name"]) <= 64
    assert 0 < len(meta["description"]) <= 1024
    assert isinstance(meta.get("metadata", {}), dict)
    assert all(isinstance(v, str) for v in meta.get("metadata", {}).values())
    assert body.startswith("## Swarms")
    assert len(body.splitlines()) < 500


def test_supervisor_prompt_uses_the_skill_text() -> None:
    body = bundled_skill_body("swarm")
    prompt = build_supervisor_prompt(".", swarms=True)
    assert body in prompt
    for pattern in ("best_of_n", "split", "review", "hypothesis"):
        assert f"**{pattern}:**" in body
    assert "list_swarm_plans" in body


def test_front_matter_must_open_and_close() -> None:
    with pytest.raises(ValueError, match="must start"):
        split_front_matter("# no front matter")
    with pytest.raises(ValueError, match="not closed"):
        split_front_matter("---\nname: x\n")


# -- saved plans ---------------------------------------------------------------

_PLAN = """\
title: Debug a failing test
description: One investigator per likely cause.
pattern: hypothesis
goal: tests/test_app.py fails
hypotheses:
  - The cache is stale
  - b can be zero
caps:
  max_cost_usd: 0.2
"""


def _save(root: Path, name: str, text: str) -> Path:
    folder = root / ".agent-forge" / "swarms"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(text, encoding="utf-8")
    return path


def test_load_and_list_plans(tmp_path: Path) -> None:
    assert list_plans(tmp_path) == []
    _save(tmp_path, "debug.yaml", _PLAN)
    _save(tmp_path, "broken.yml", "pattern: review\nwho: me\n")
    _save(tmp_path, "notes.txt", "ignored")
    plan = load_plan(tmp_path, "debug")
    assert plan["pattern"] == "hypothesis"
    assert plan["hypotheses"] == ["The cache is stale", "b can be zero"]
    assert list_plans(tmp_path) == [
        {"name": "broken", "error": "Plan 'broken' has unknown fields: who."},
        {
            "name": "debug",
            "title": "Debug a failing test",
            "pattern": "hypothesis",
            "description": "One investigator per likely cause.",
        },
    ]


@pytest.mark.parametrize(
    ("name", "text", "message"),
    [
        ("../secrets", None, "not a plan name"),
        ("Debug", None, "not a plan name"),
        ("missing", None, "No saved plan"),
        ("list", "- a\n- b\n", "must be a mapping"),
        ("bad", "pattern: [unclosed\n", "not readable YAML"),
        ("nopattern", "title: x\n", "needs a pattern"),
    ],
)
def test_bad_plans_are_refused(tmp_path: Path, name: str, text: str | None, message: str) -> None:
    if text is not None:
        _save(tmp_path, f"{name}.yaml", text)
    with pytest.raises(SwarmPlanError, match=message):
        load_plan(tmp_path, name)


def test_a_plan_linking_outside_the_folder_is_refused(tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere.yaml"
    outside.write_text(_PLAN, encoding="utf-8")
    link = tmp_path / "repo" / ".agent-forge" / "swarms" / "sneaky.yaml"
    link.parent.mkdir(parents=True)
    link.symlink_to(outside)
    with pytest.raises(SwarmPlanError, match="outside"):
        load_plan(tmp_path / "repo", "sneaky")


def test_arguments_replace_plan_fields() -> None:
    merged = merge_plan(
        {"title": "T", "goal": "G", "pattern": "review", "description": "d"},
        {"plan": "x", "goal": "New goal", "title": "", "lenses": []},
    )
    assert merged == {"title": "T", "goal": "New goal", "pattern": "review"}


def test_supervisor_lists_and_starts_a_saved_plan(repo: Path) -> None:
    async def scenario() -> None:
        _save(repo, "debug.yaml", _PLAN)
        texts = {"Hypothesis": '{"verdict": "rejected", "evidence": "no"}'}
        threads, swarms = _services(_Readers(), texts)
        tools = create_supervisor_registry(threads, repo, swarms=swarms)
        box = NullSandbox()
        listed = await tools.get("list_swarm_plans").execute({}, box)
        assert "- debug: Debug a failing test (hypothesis). One investigator" in listed.output
        card = tools.get("start_swarm").approval_summary({"plan": "debug"})
        assert "Start a hypothesis swarm: Debug a failing test (saved plan debug)" in card
        assert "Hard cap $0.20" in card
        assert "cannot start" in tools.get("start_swarm").approval_summary({"plan": "nope"})
        started = await tools.get("start_swarm").execute(
            {"plan": "debug", "goal": "test_ratio fails on CI"}, box
        )
        assert started.error is None, started.error
        item = swarms.list_swarms(repo)[0]
        assert item["pattern"] == "hypothesis"
        assert item["goal"] == "test_ratio fails on CI"
        assert item["caps"]["max_cost_usd"] == 0.2
        assert [m["hypothesis"] for m in item["members"]] == ["The cache is stale", "b can be zero"]
        missing = await tools.get("start_swarm").execute({"plan": "nope"}, box)
        assert missing.error is not None
        assert "No saved plan 'nope'" in missing.error
        await swarms.wait(repo, item["id"], timeout_seconds=10)

    asyncio.run(scenario())
