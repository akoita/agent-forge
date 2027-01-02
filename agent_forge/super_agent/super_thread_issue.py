"""Offer each issue's result for a person to post back on the issue (#843).

The comment itself is made in :mod:`agent_forge.super_agent.issue_report`. This
module lists the ones that wait, and posts one only for the exact text a person
approved. No agent tool calls it.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from agent_forge.orchestration.team_queue import asking
from agent_forge.super_agent.issue_report import draft_reports, post_report, skip_report
from agent_forge.super_agent.ownership import acts_on_threads
from agent_forge.super_agent.result_facts import review_policy
from agent_forge.super_agent.shadow_repo import user_folder
from agent_forge.super_agent.super_thread_state import ThreadError, _ThreadServiceState
from agent_forge.super_agent.thread_pr import IssueComments, PullRequestError

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.orchestration.super_agent import TicketLedger
    from agent_forge.super_agent.issue_report import CommentStore, ReportDraft


class ThreadIssueMixin(_ThreadServiceState):
    """List and post the results of work that came from issues."""

    def _issue_comments(self, repo: str) -> CommentStore:
        cfg = self._config()
        if cfg is None:
            raise ThreadError("The configuration cannot be read, so nothing was posted.")
        return IssueComments(repo, api_url=cfg.super_agent.github_api_url)

    def issue_reports(self, root: Path, ledger: TicketLedger) -> list[dict[str, Any]]:
        """The results a person can post on their issues now, oldest first."""
        can_post = asking.get() is None  # it is posted from the owner's GitHub account
        drafts, _unchanged = draft_reports(
            ledger, project_folder=user_folder(root), policy=review_policy(user_folder(root))
        )
        return [
            {
                "input_id": draft.input_id,
                "repo": draft.repo,
                "number": draft.number,
                "url": draft.url,
                "title": draft.title,
                "status": draft.status,
                "body": draft.body,
                "digest": draft.digest,
                "updates": draft.comment_id is not None,
                "can_post": can_post,
            }
            for draft in drafts
            if draft.settled and not draft.skipped
        ]

    @acts_on_threads
    async def answer_issue_report(
        self, root: Path, input_id: str, *, digest: str, post: bool
    ) -> None:
        """Post the comment a person read, or note that they do not want it.

        Args:
            root: The folder's thread root.
            input_id: The work that came from the issue.
            digest: Identifies the text the person read.
            post: True to post it on the issue.

        Raises:
            ThreadError: The result changed since the person read it, they may not
                post, or GitHub refused the comment.
        """
        if asking.get() is not None:
            raise ThreadError("Only the owner of this Studio can post here.", status_code=403)
        async with self._lock:
            ledger = await asyncio.to_thread(self._load, root)
            draft = await asyncio.to_thread(self._draft, root, ledger, input_id)
            if draft is None or draft.digest != digest:
                raise ThreadError("The result changed since you read it. Read it again.")
            if not post:
                skip_report(ledger, draft)
            else:
                try:
                    await post_report(ledger, self._issue_comments(draft.repo), draft)
                except PullRequestError as exc:
                    raise ThreadError(str(exc)) from exc
        self._changed.set()

    def _draft(self, root: Path, ledger: TicketLedger, input_id: str) -> ReportDraft | None:
        folder = user_folder(root)
        drafts, _unchanged = draft_reports(
            ledger, project_folder=folder, policy=review_policy(folder)
        )
        return next((draft for draft in drafts if draft.input_id == input_id), None)


__all__ = ["ThreadIssueMixin"]
