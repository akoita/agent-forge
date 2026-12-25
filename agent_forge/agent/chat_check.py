"""The terminal chat's ``/check``: hold the work so far against an approved spec."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from agent_forge.agent.frozen_spec import SpecError, describe_outcome, load_frozen_spec

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_forge.agent.chat import SlashCommandResult
    from agent_forge.agent.session import DevSession
    from agent_forge.config import ForgeConfig
    from agent_forge.sandbox.base import Sandbox, SandboxConfig

_USAGE = "Usage: /check <spec file> [<approved digest>]"


async def check_command(
    session: DevSession,
    cfg: ForgeConfig,
    args: list[str],
    sandbox_factory: Callable[[SandboxConfig], Sandbox] | None = None,
) -> SlashCommandResult:
    """Run the spec's checks on a clean copy of the session's folder, as it is now."""
    from agent_forge.agent.chat import SlashCommandResult
    from agent_forge.agent.runner import build_sandbox_config
    from agent_forge.agent.verification import check_folder, describe_failure

    if len(args) not in (1, 2):
        return SlashCommandResult(handled=True, output=_USAGE)
    folder = session.repo_path
    path = Path(folder) / Path(args[0]).expanduser()
    try:
        spec = load_frozen_spec(path, folder, expected_digest=args[1] if len(args) > 1 else None)
        result = await check_folder(
            folder,
            spec,
            build_sandbox_config(cfg, repo_path=folder),
            sandbox_factory=sandbox_factory,
        )
    except (SpecError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
        return SlashCommandResult(handled=True, output=f"Not checked. {describe_failure(exc)}")
    not_checked = result.reason == "verification_error"
    return SlashCommandResult(
        handled=True,
        output=f"Not checked. {result.stderr}" if not_checked else describe_outcome(result),
        payload={"reason": result.reason, "passed": result.passed},
    )
