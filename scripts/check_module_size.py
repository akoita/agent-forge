#!/usr/bin/env python3
"""Module-size ratchet for ``agent_forge/`` (#292).

No Python module under ``agent_forge/`` may exceed ``LIMIT`` lines. Modules
that were already larger are listed in ``scripts/module_size_baseline.txt``
with their line count, and may only shrink:

* A module over the limit that is not in the baseline fails the run.
* A baseline module that grew past its recorded count fails the run.
* A baseline entry for a module now under the limit, or gone, is stale and
  fails the run, so the baseline only ever shrinks. Lower a recorded count
  when you shrink a module.

Usage::

    python scripts/check_module_size.py

Exit code ``0`` means every module is within its limit.
"""

from __future__ import annotations

import sys
from pathlib import Path

LIMIT = 1500
ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "scripts" / "module_size_baseline.txt"


def _line_count(path: Path) -> int:
    with path.open("rb") as handle:
        return sum(1 for _ in handle)


def _load_baseline() -> dict[str, int]:
    entries: dict[str, int] = {}
    for raw in BASELINE.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            path, count = line.rsplit(maxsplit=1)
            entries[path] = int(count)
    return entries


def main() -> int:
    baseline = _load_baseline()
    sizes = {
        str(path.relative_to(ROOT)): _line_count(path)
        for path in sorted((ROOT / "agent_forge").rglob("*.py"))
    }
    errors: list[str] = []
    for path, lines in sizes.items():
        allowed = baseline.get(path, LIMIT)
        if lines > allowed:
            where = "its baseline" if path in baseline else "the limit"
            errors.append(f"{path}: {lines} lines, over {where} of {allowed}. Split the module.")
    for path, recorded in baseline.items():
        lines = sizes.get(path)
        if lines is None or lines <= LIMIT:
            errors.append(f"{path}: stale baseline entry (now within {LIMIT} lines); remove it.")
        elif lines < recorded:
            errors.append(f"{path}: shrank to {lines} lines; lower its baseline from {recorded}.")
    for error in errors:
        print(error, file=sys.stderr)
    if errors:
        return 1
    print(f"module size OK: {len(sizes)} modules, limit {LIMIT}, {len(baseline)} in baseline")
    return 0


if __name__ == "__main__":
    sys.exit(main())
