"""Change policy as code: protected paths and the change budget (#853)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from agent_forge.agent.contracts import ContractContext, coding_fix_contract
from agent_forge.agent.models import AgentConfig, AgentRun
from agent_forge.agent.verification import VerificationResult
from agent_forge.policy import (
    PROJECT_POLICY_PATH,
    ChangeBudget,
    ChangeBudgetClause,
    ChangePolicy,
    DiffStats,
    PolicyError,
    apply_change_policy,
    check_budget,
    describe_change_budget,
    diff_stats,
    load_change_policy,
)

if TYPE_CHECKING:
    from pathlib import Path

PATCH = """diff --git a/app.py b/app.py
index 1111111..2222222 100644
--- a/app.py
+++ b/app.py
@@ -1,3 +1,4 @@
 import os
-def health(): return 500
+def health():
+    return 200
 x = 1
diff --git a/README.md b/README.md
--- a/README.md
+++ b/README.md
@@ -1 +1 @@
-old --- line
+new +++ line
diff --git a/logo.png b/logo.png
Binary files a/logo.png and b/logo.png differ
"""


def test_diff_stats_counts_files_and_lines() -> None:
    assert diff_stats(PATCH) == DiffStats(files=3, added=3, deleted=2)
    assert diff_stats("") == DiffStats()


def test_check_budget_names_each_broken_rule() -> None:
    budget = ChangeBudget(max_files=2, max_added_lines=10, max_changed_lines=4)
    violations = check_budget(DiffStats(files=3, added=3, deleted=2), budget)
    assert [str(v) for v in violations] == [
        "budget.max_files: 3, limit 2",
        "budget.max_changed_lines: 5, limit 4",
    ]
    assert check_budget(DiffStats(files=1, added=1), budget) == []


def test_stricter_budget_wins_and_paths_add_up() -> None:
    user = ChangePolicy(protected_paths=["tests"], budget=ChangeBudget(max_files=10))
    project = ChangePolicy(
        protected_paths=["ci/check.sh", "tests"],
        budget=ChangeBudget(max_files=20, max_changed_lines=300),
    )
    merged = user.merge(project)
    assert merged.protected_paths == ["tests", "ci/check.sh"]
    assert merged.budget == ChangeBudget(max_files=10, max_changed_lines=300)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_load_reads_user_and_project_files(tmp_path: Path) -> None:
    user_dir, repo = tmp_path / "home", tmp_path / "repo"
    _write(user_dir / "policy.toml", 'protected_paths = ["tests"]\n[budget]\nmax_files = 5\n')
    _write(repo / PROJECT_POLICY_PATH, "[budget]\nmax_files = 50\nmax_added_lines = 200\n")
    policy = load_change_policy(repo, user_dir)
    assert policy.protected_paths == ["tests"]
    assert policy.budget.max_files == 5
    assert policy.budget.max_added_lines == 200
    assert len(policy.sources) == 2


def test_no_policy_files_means_no_rules(tmp_path: Path) -> None:
    policy = load_change_policy(tmp_path / "repo", tmp_path / "home")
    assert policy.budget.empty
    assert policy.protected_paths == []


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[budget]\nmax_file = 3\n", "budget.max_file"),
        ("[budget]\nmax_files = 0\n", "budget.max_files"),
        ('protected_paths = ["/etc/passwd"]\n', "inside the repository"),
        ("version = 2\n", "Unknown policy version"),
        ('[lanes.docs]\nadmission = "sometimes"\n', "admission must be auto, guarded or strict"),
        ('[[lanes.rules]]\nlane = "nowhere"\npaths = ["a/**"]\n', "not defined"),
        ("not toml [", "Cannot read the policy"),
    ],
)
def test_invalid_policy_is_refused(tmp_path: Path, text: str, message: str) -> None:
    _write(tmp_path / "repo" / PROJECT_POLICY_PATH, text)
    with pytest.raises(PolicyError, match=message):
        load_change_policy(tmp_path / "repo", tmp_path / "home")


def _context(patch: str) -> ContractContext:
    run = AgentRun(task="t", repo_path="/tmp/x", config=AgentConfig())
    verification = VerificationResult(
        base_revision="a" * 40, patch=patch, reason="verified", command="check"
    )
    return ContractContext(run=run, verification=verification)


async def test_clause_passes_within_budget() -> None:
    result = await ChangeBudgetClause(ChangeBudget(max_files=3)).evaluate(_context(PATCH))
    assert result.passed
    assert result.detail == "3 files, +3 -2 lines."


async def test_clause_fails_with_the_rule() -> None:
    result = await ChangeBudgetClause(ChangeBudget(max_files=2)).evaluate(_context(PATCH))
    assert not result.passed
    assert result.error_code == "budget.max_files"
    assert "budget.max_files: 3, limit 2" in result.detail


async def test_contract_with_budget_blocks_completion() -> None:
    policy = ChangePolicy(budget=ChangeBudget(max_changed_lines=4))
    contract = apply_change_policy(policy, coding_fix_contract(has_verifier=True))
    assert contract is not None
    assert contract.clauses[-1].clause_id == "change_budget"
    clause = contract.clauses[-1]
    result = await clause.evaluate(_context(PATCH))
    assert not result.passed
    assert "max_changed_lines: 5, limit 4" in result.detail


def test_no_budget_leaves_contract_unchanged() -> None:
    contract = coding_fix_contract(has_verifier=True)
    assert apply_change_policy(ChangePolicy(), contract) is contract
    assert apply_change_policy(ChangePolicy(budget=ChangeBudget(max_files=1)), None) is None


def test_describe_change_budget() -> None:
    assert describe_change_budget(ChangePolicy()) == ""
    text = describe_change_budget(
        ChangePolicy(budget=ChangeBudget(max_files=4, max_changed_lines=100))
    )
    assert "at most 4 files" in text
    assert "at most 100 added and deleted lines in all" in text


def test_cli_applies_policy_to_a_verified_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_forge.cli import run_support

    monkeypatch.setattr(run_support, "USER_CONFIG_DIR", tmp_path / "home")
    repo = tmp_path / "repo"
    _write(
        repo / PROJECT_POLICY_PATH,
        'protected_paths = ["tests"]\n[budget]\nmax_files = 2\n',
    )
    agent_config = SimpleNamespace(protected_paths=["ci"], allow_check_changes=False)
    task, contract = run_support._apply_check_rules(
        str(repo), "Fix it", agent_config, coding_fix_contract(has_verifier=True)
    )
    assert agent_config.protected_paths == ["ci", "tests"]
    assert "- tests" in task
    assert "at most 2 files" in task
    assert contract.clauses[-1].clause_id == "change_budget"


def test_cli_exits_on_an_invalid_policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_forge.cli import run_support

    monkeypatch.setattr(run_support, "USER_CONFIG_DIR", tmp_path / "home")
    _write(tmp_path / "repo" / PROJECT_POLICY_PATH, "[budget]\nmax_files = -1\n")
    with pytest.raises(SystemExit) as exc:
        run_support._load_policy_or_exit(str(tmp_path / "repo"))
    assert exc.value.code == 1


LANES = """
protected_paths = ["tests"]

[lanes]
default_lane = "unattended"

[lanes.long]
max_iterations = 60

[[lanes.rules]]
lane = "always-human"
paths = ["infra/**"]
reason = "infrastructure"
owners = ["dana"]
"""


def test_project_policy_sets_lanes(tmp_path: Path) -> None:
    from agent_forge.orchestration.lanes import LanePolicy

    _write(tmp_path / PROJECT_POLICY_PATH, LANES)
    lanes = LanePolicy.load(tmp_path)
    assert lanes is not None
    assert lanes.default_lane == "unattended"
    assert lanes.lanes["long"].max_iterations == 60
    choice = lanes.choose(["infra/main.tf"])
    assert choice.lane.name == "always-human"
    assert choice.reasons == ("infrastructure: infra/main.tf",)
    assert choice.owners == ("dana",)
    # Built-in rules still apply, and an unmatched path takes the default lane.
    assert lanes.choose(["db/migrations/0001.sql"]).lane.name == "always-human"
    assert lanes.choose(["README.md"]).lane.name == "unattended"


def test_policy_lanes_turn_lanes_on_and_a_run_still_reads_the_file(tmp_path: Path) -> None:
    from agent_forge.orchestration.lanes import lane_policy_for

    assert lane_policy_for(tmp_path, enabled=False) is None
    _write(tmp_path / PROJECT_POLICY_PATH, LANES)
    assert lane_policy_for(tmp_path, enabled=False) is not None
    policy = load_change_policy(tmp_path, tmp_path / "home")
    assert policy.protected_paths == ["tests"]


def test_policy_without_lanes_leaves_lanes_off(tmp_path: Path) -> None:
    from agent_forge.orchestration.lanes import LanePolicy

    _write(tmp_path / PROJECT_POLICY_PATH, "[budget]\nmax_files = 3\n")
    assert LanePolicy.load(tmp_path) is None


def test_lanes_in_both_files_is_refused(tmp_path: Path) -> None:
    from agent_forge.orchestration.lanes import LANES_FILE, LanePolicy, LanePolicyError

    _write(tmp_path / PROJECT_POLICY_PATH, LANES)
    _write(tmp_path / LANES_FILE, 'default_lane = "fast"\n')
    with pytest.raises(LanePolicyError, match="Keep one of them"):
        LanePolicy.load(tmp_path)


def test_invalid_policy_file_stops_lane_loading(tmp_path: Path) -> None:
    from agent_forge.orchestration.lanes import LanePolicy, LanePolicyError

    _write(tmp_path / PROJECT_POLICY_PATH, "[budget]\nmax_file = 3\n")
    with pytest.raises(LanePolicyError, match=r"budget\.max_file"):
        LanePolicy.load(tmp_path)


def test_user_policy_may_not_set_lanes(tmp_path: Path) -> None:
    _write(tmp_path / "home" / "policy.toml", LANES)
    with pytest.raises(PolicyError, match="Lanes belong to a project"):
        load_change_policy(tmp_path / "repo", tmp_path / "home")
