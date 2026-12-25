"""Change policy as code (#853): one file for protected paths, the change budget and lanes.

A policy file is TOML, read from ``~/.agent-forge/policy.toml`` and from
``.agent-forge/policy.toml`` in the repository. Where both set a limit, the
stricter one applies; protected paths from both are added together. A run that
breaks a budget rule fails its completion contract with that rule's name.
"""

from agent_forge.policy.budget import (
    BudgetViolation,
    ChangeBudgetClause,
    DiffStats,
    check_budget,
    diff_stats,
)
from agent_forge.policy.load import (
    PROJECT_POLICY_PATH,
    USER_POLICY_NAME,
    apply_change_policy,
    describe_change_budget,
    load_change_policy,
    read_policy_file,
)
from agent_forge.policy.model import ChangeBudget, ChangePolicy, PolicyError

__all__ = [
    "PROJECT_POLICY_PATH",
    "USER_POLICY_NAME",
    "BudgetViolation",
    "ChangeBudget",
    "ChangeBudgetClause",
    "ChangePolicy",
    "DiffStats",
    "PolicyError",
    "apply_change_policy",
    "check_budget",
    "describe_change_budget",
    "diff_stats",
    "load_change_policy",
    "read_policy_file",
]
