"""Threads may delete files in their own worktree without asking (#754)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.agent.approvals import ApprovalGate, classify_destructive_tool_call
from agent_forge.agent.permission_levels import WORKSPACE_REVERSIBLE_CATEGORIES

if TYPE_CHECKING:
    from pathlib import Path


def _decide(gate: ApprovalGate, command: str) -> tuple[str, bool, str]:
    request, decision = asyncio.run(gate.evaluate("run_shell", {"command": command}))
    assert request is not None and decision is not None
    return request.category, decision.approved, decision.decided_by


def _thread_gate(mode: str = "prompt") -> ApprovalGate:
    return ApprovalGate(mode=mode, allowed_categories=WORKSPACE_REVERSIBLE_CATEGORIES)


@pytest.mark.parametrize("command", ["rm -rf target", "git clean -fd", "git restore src/App.java"])
def test_thread_gate_allows_reversible_worktree_changes(command: str) -> None:
    category, approved, decided_by = _decide(_thread_gate(), command)
    assert category in WORKSPACE_REVERSIBLE_CATEGORIES
    assert approved and decided_by == "policy:allowed_category"


@pytest.mark.parametrize(
    ("command", "category"),
    [
        ("git push --force origin main", "git_force_push"),
        ("git reset --hard HEAD~3", "git_reset_hard"),
        ("git branch -D main", "git_branch_delete"),
        # A chained command classifies as its irreversible part, not as the rm.
        ("rm -f a.txt && git push --force", "git_force_push"),
        ("git clean -fd; git branch -D old", "git_branch_delete"),
    ],
)
def test_thread_gate_still_refuses_irreversible_commands(command: str, category: str) -> None:
    got, approved, decided_by = _decide(_thread_gate(), command)
    assert got == category
    assert not approved and decided_by == "policy:no_approver"


def test_deny_mode_refuses_even_allowed_categories() -> None:
    _category, approved, decided_by = _decide(_thread_gate("deny"), "rm -rf target")
    assert not approved and decided_by == "policy:deny"


def test_default_gate_still_refuses_deletion_without_an_approver() -> None:
    _category, approved, _by = _decide(ApprovalGate(mode="prompt"), "rm -rf target")
    assert not approved


def test_chained_rm_with_force_push_is_classified_as_the_push() -> None:
    request = classify_destructive_tool_call("run_shell", {"command": "rm x; git push -f"})
    assert request is not None and request.category == "git_force_push"


def test_studio_thread_gate_allows_worktree_deletions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_forge.orchestration import super_agent_runtime
    from agent_forge.super_agent import super_dispatch

    gates: list[ApprovalGate | None] = []

    class _Dispatcher:
        async def run_until_idle(self, **_kwargs: Any) -> Any:
            return SimpleNamespace(
                ready_for_review_ids=(), integrated_ids=(), blocked_ids=(), failed_ids=()
            )

    def _build(*_args: Any, approval_gate: ApprovalGate | None = None, **_kw: Any) -> Any:
        gates.append(approval_gate)
        return _Dispatcher(), None

    async def _ask(_request: Any) -> bool:
        return False

    monkeypatch.setattr(super_dispatch, "load_super_ledger", lambda *_a, **_k: (None, None))
    monkeypatch.setattr(super_agent_runtime, "build_super_dispatcher", _build)
    request = super_dispatch.DispatchRequest(root=tmp_path, host_approver=_ask)
    asyncio.run(super_dispatch.run_admitted_tickets(request))

    (gate,) = gates
    assert gate is not None
    _category, approved, _by = _decide(gate, "rm -rf target")
    assert approved
    _category, approved, _by = _decide(gate, "git reset --hard")
    assert not approved
