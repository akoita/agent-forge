"""Read policy files and apply them to a run."""

from __future__ import annotations

import dataclasses
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import ValidationError

from agent_forge.policy.budget import ChangeBudgetClause
from agent_forge.policy.model import ChangePolicy, PolicyError

if TYPE_CHECKING:
    from agent_forge.agent.contracts import CompletionContract

PROJECT_POLICY_PATH = Path(".agent-forge") / "policy.toml"
USER_POLICY_NAME = "policy.toml"


def _read(path: Path) -> ChangePolicy | None:
    if not path.is_file():
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        msg = f"Cannot read the policy {path}: {exc}"
        raise PolicyError(msg) from exc
    try:
        policy = ChangePolicy.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or 'file'}: {err['msg']}"
            for err in exc.errors()
        )
        msg = f"The policy {path} is not valid: {problems}"
        raise PolicyError(msg) from exc
    return policy.model_copy(update={"sources": [str(path)]})


def load_change_policy(repo_path: Path | str | None, user_dir: Path) -> ChangePolicy:
    """Return the user's and the repository's policies combined.

    Protected paths from both apply; for each budget rule the stricter limit
    applies, so a repository cannot loosen the user's budget.

    Raises:
        PolicyError: A policy file exists but cannot be read or is not valid.
    """
    policy = ChangePolicy()
    candidates = [user_dir / USER_POLICY_NAME]
    if repo_path is not None:
        candidates.append(Path(repo_path) / PROJECT_POLICY_PATH)
    for path in candidates:
        found = _read(path)
        if found is not None:
            policy = policy.merge(found)
    return policy


def apply_change_policy(
    policy: ChangePolicy, contract: CompletionContract | None
) -> CompletionContract | None:
    """Return *contract* with the change-budget clause added when the policy sets a budget.

    A run without a contract has no completion gate to add the clause to, so
    it is returned unchanged.
    """
    if contract is None or policy.budget.empty:
        return contract
    return dataclasses.replace(
        contract, clauses=(*contract.clauses, ChangeBudgetClause(policy.budget))
    )


def describe_change_budget(policy: ChangePolicy) -> str:
    """Task text telling the model the change budget; empty when there is none."""
    budget = policy.budget
    if budget.empty:
        return ""
    parts = []
    if budget.max_files is not None:
        parts.append(f"at most {budget.max_files} files")
    if budget.max_added_lines is not None:
        parts.append(f"at most {budget.max_added_lines} added lines")
    if budget.max_deleted_lines is not None:
        parts.append(f"at most {budget.max_deleted_lines} deleted lines")
    if budget.max_changed_lines is not None:
        parts.append(f"at most {budget.max_changed_lines} added and deleted lines in all")
    return (
        "\n\nThis project's policy limits the size of your change: "
        + ", ".join(parts)
        + ". A larger change fails the run."
    )
