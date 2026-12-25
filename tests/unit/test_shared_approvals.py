"""Who may answer a shared session's request, and when it is settled (#875)."""

from __future__ import annotations

import pytest

from agent_forge.agent.approvals import ApprovalRequest
from agent_forge.shared_approvals import (
    OWNER_ID,
    Answerer,
    ApprovalRound,
    action_digest,
    covers,
    lowest_level,
)

_OWNER = Answerer(OWNER_ID, "Ana", "owner")
_BEN = Answerer("ben", "Ben", "collaborator", "boundary")
_CY = Answerer("cy", "Cy", "collaborator", "review")
_DEE = Answerer("dee", "Dee", "collaborator", "full")


def test_the_lowest_level_wins_and_none_puts_no_limit() -> None:
    assert lowest_level("full", "boundary") == "boundary"
    assert lowest_level("review", None, "full") == "review"
    assert lowest_level("auto", None) == "auto"
    assert lowest_level(None, "nonsense") == "review"


@pytest.mark.parametrize(
    ("ceiling", "category", "expected"),
    [
        (None, "git_push", True),
        ("review", "review_step", True),
        ("review", "file_deletion", True),
        ("review", "sandbox_network_open", False),
        ("review", "git_push", False),
        ("review", "a_category_added_later", False),
        ("boundary", "sandbox_network_open", True),
        ("full", "git_force_push", True),
        ("nonsense", "review_step", False),
        (None, "protected_path_write", True),
        ("full", "protected_path_write", False),
    ],
)
def test_a_ceiling_covers_what_its_level_reaches(
    ceiling: str | None, category: str, expected: bool
) -> None:
    assert covers(ceiling, category) is expected


def test_the_digest_names_exactly_one_action() -> None:
    one = ApprovalRequest("run_shell", {"command": "rm a", "cwd": "."}, "file_deletion", "r")
    same = ApprovalRequest("run_shell", {"cwd": ".", "command": "rm a"}, "file_deletion", "other")
    other = ApprovalRequest("run_shell", {"command": "rm b", "cwd": "."}, "file_deletion", "r")
    assert action_digest(one) == action_digest(same)
    assert action_digest(one) != action_digest(other)
    assert len(action_digest(one)) == 64


def test_a_request_goes_only_to_people_whose_ceiling_covers_it() -> None:
    push = ApprovalRound("d", "git_push", [_OWNER, _BEN, _CY])
    assert [p.id for p in push.asked] == [OWNER_ID, "ben"]
    # Cy was not asked, so Cy's answer changes nothing.
    assert push.answer("cy", approved=True).ignored == "not_asked"
    assert push.outcome == "pending"
    assert push.answer("ben", approved=True).outcome == "approved"


def test_the_first_valid_answer_wins_and_later_ones_change_nothing() -> None:
    round_ = ApprovalRound("d", "file_deletion", [_OWNER, _BEN, _CY])
    assert round_.answer("cy", approved=False).outcome == "rejected"
    late = round_.answer(OWNER_ID, approved=True)
    assert (late.outcome, late.ignored) == ("rejected", "settled")


def test_a_wrong_digest_changes_nothing_and_the_right_one_counts() -> None:
    round_ = ApprovalRound("right", "file_deletion", [_OWNER, _BEN])
    wrong = round_.answer("ben", approved=True, digest="wrong")
    assert (wrong.outcome, wrong.ignored) == ("pending", "wrong_digest")
    assert round_.answer("ben", approved=True, digest="right").outcome == "approved"


def test_a_two_person_category_needs_two_others_than_the_one_who_asked() -> None:
    round_ = ApprovalRound("d", "git_push", [_OWNER, _BEN, _DEE], needs_two=True, asked_by="ben")
    assert [p.id for p in round_.asked] == [OWNER_ID, "dee"]
    assert round_.answer("ben", approved=True).ignored == "not_asked"
    assert round_.answer("dee", approved=True).outcome == "pending"
    # The same person twice is one approval.
    assert round_.answer("dee", approved=True).ignored == "already_answered"
    assert round_.answer(OWNER_ID, approved=True).outcome == "approved"


def test_one_refusal_settles_a_two_person_request() -> None:
    round_ = ApprovalRound("d", "git_push", [_OWNER, _BEN, _DEE], needs_two=True)
    round_.answer("ben", approved=True)
    assert round_.answer("dee", approved=False).outcome == "rejected"


def test_too_few_people_cannot_settle_a_two_person_request() -> None:
    alone = ApprovalRound("d", "git_push", [_OWNER, _BEN], needs_two=True, asked_by=OWNER_ID)
    assert alone.can_settle is False
    assert ApprovalRound("d", "git_push", [_OWNER, _BEN], needs_two=True).can_settle is True
    assert ApprovalRound("d", "git_push", [_CY]).can_settle is False


def test_every_answer_is_recorded_with_who_gave_it() -> None:
    round_ = ApprovalRound("d", "file_deletion", [_OWNER, _BEN])
    round_.answer("mallory", approved=True)
    round_.answer("ben", approved=True)
    kept = [(r["person"], r["role"], r["decision"], r["ignored"]) for r in round_.records]
    assert kept == [
        ("mallory", "", "approved", "not_asked"),
        ("ben", "collaborator", "approved", ""),
    ]
    assert all(r["digest"] == "d" and r["at"] > 0 for r in round_.records)
