"""Message for a command whose optional dependencies are not installed."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from rich.markup import escape

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _inactive_environments() -> list[Path]:
    """Virtual environments in this folder or the checkout that are not in use."""
    found: list[Path] = []
    for root in (Path.cwd(), _REPO_ROOT):
        env = root / ".venv"
        if (env / "bin" / "activate").is_file() and env.resolve() != Path(sys.prefix).resolve():
            found.append(env)
    return found


def missing_extra_message(what: str, extra: str, error: ImportError) -> str:
    """Rich markup that says how to get *extra*, for a command that needs *what*.

    The usual cause is a new terminal without the virtual environment, so an
    inactive one is named first. The extra is escaped: Rich reads ``[service]``
    as a style tag and would drop it.
    """
    lines = [f"[red]{escape(what)} needs optional packages ({escape(str(error))}).[/red]"]
    environments = _inactive_environments()
    if environments:
        activate = escape(os.path.relpath(environments[0] / "bin" / "activate"))
        lines.append(
            "Your virtual environment is not active in this terminal. Activate it, then try "
            f"again:\n  source {activate}"
        )
        lines.append("If it is active and this still fails, install the packages in it:")
    else:
        lines.append("If you use a virtual environment, activate it first. Otherwise run:")
    lines.append("  " + escape(f"pip install 'agent-forge[{extra}]'"))
    return "\n".join(lines)
