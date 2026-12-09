#!/usr/bin/env python3
"""Module-size cap for ``agent_forge/`` and the packages under ``packages/`` (#292, #529).

No Python module under ``agent_forge/`` may exceed ``LIMIT`` lines. Split a
module that grows past it by concern (helpers, routes, or handler mixins over a
typed state base) instead of raising the limit.

Usage::

    python scripts/check_module_size.py

Exit code ``0`` means every module is within the limit.
"""

from __future__ import annotations

import sys
from pathlib import Path

LIMIT = 1500
ROOT = Path(__file__).resolve().parent.parent


def _line_count(path: Path) -> int:
    with path.open("rb") as handle:
        return sum(1 for _ in handle)


def main() -> int:
    sizes = {
        str(path.relative_to(ROOT)): _line_count(path)
        for root in (ROOT / "agent_forge", *sorted((ROOT / "packages").glob("*/agent_forge_*")))
        for path in sorted(root.rglob("*.py"))
    }
    errors = [
        f"{path}: {lines} lines, over the limit of {LIMIT}. Split the module."
        for path, lines in sizes.items()
        if lines > LIMIT
    ]
    for error in errors:
        print(error, file=sys.stderr)
    if errors:
        return 1
    print(f"module size OK: {len(sizes)} modules, limit {LIMIT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
