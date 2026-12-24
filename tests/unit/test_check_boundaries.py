"""Unit tests for ``scripts/check_boundaries.py`` (the domain-boundary ratchet).

The script lives under ``scripts/`` rather than the ``agent_forge`` package, so
it is loaded here by file path via :mod:`importlib`.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from types import ModuleType

    import pytest

_SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "check_boundaries.py"


def _load_module() -> ModuleType:
    """Import ``check_boundaries.py`` as a module from its file path."""
    spec = importlib.util.spec_from_file_location("check_boundaries", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cb: ModuleType = _load_module()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_pkg(root: Path) -> Path:
    """Create and return a fake ``agent_forge`` package under ``root``."""
    pkg = root / "agent_forge"
    pkg.mkdir()
    return pkg


def _write(pkg: Path, name: str, content: str) -> None:
    """Write ``content`` to ``pkg/name``."""
    (pkg / name).write_text(content, encoding="utf-8")


def _baseline(root: Path, *entries: str) -> Path:
    """Write a baseline file listing ``entries`` and return its path."""
    path = root / "baseline.txt"
    path.write_text("\n".join(entries) + "\n", encoding="utf-8")
    return path


def _run(pkg: Path, baseline: Path) -> int:
    """Invoke the checker against ``pkg`` with ``baseline``."""
    return int(cb.main(["--core-dir", str(pkg), "--baseline", str(baseline)]))


# ---------------------------------------------------------------------------
# Ratchet behaviour
# ---------------------------------------------------------------------------


def test_clean_tree_passes(tmp_path: Path) -> None:
    pkg = _make_pkg(tmp_path)
    _write(pkg, "mod.py", "def hello() -> str:\n    return 'ok'\n")
    assert _run(pkg, _baseline(tmp_path)) == 0


def test_new_violation_outside_baseline_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pkg = _make_pkg(tmp_path)
    _write(pkg, "leak.py", "# harmless\nSEVERITY = 'high'\n")
    code = _run(pkg, _baseline(tmp_path))
    err = capsys.readouterr().err
    assert code == 1
    assert "leak.py" in err
    assert ":2:" in err
    assert "severity" in err


def test_violation_in_baselined_file_passes(tmp_path: Path) -> None:
    pkg = _make_pkg(tmp_path)
    _write(pkg, "leak.py", "severity = 1\n")
    baseline = _baseline(tmp_path, "agent_forge/leak.py")
    assert _run(pkg, baseline) == 0


def test_clean_baselined_file_is_stale(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pkg = _make_pkg(tmp_path)
    _write(pkg, "clean.py", "x = 1\n")
    baseline = _baseline(tmp_path, "agent_forge/clean.py")
    code = _run(pkg, baseline)
    err = capsys.readouterr().err
    assert code == 1
    assert "agent_forge/clean.py" in err
    assert "stale" in err.lower()


def test_missing_baselined_file_is_stale(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pkg = _make_pkg(tmp_path)
    _write(pkg, "present.py", "x = 1\n")
    baseline = _baseline(tmp_path, "agent_forge/gone.py")
    code = _run(pkg, baseline)
    err = capsys.readouterr().err
    assert code == 1
    assert "agent_forge/gone.py" in err


def test_boundary_ok_pragma_exempts_line(tmp_path: Path) -> None:
    pkg = _make_pkg(tmp_path)
    _write(pkg, "mod.py", "note = 'a real finding worth reporting'  # boundary-ok\n")
    assert _run(pkg, _baseline(tmp_path)) == 0


# ---------------------------------------------------------------------------
# Word-boundary semantics
# ---------------------------------------------------------------------------


def test_alphabetic_extension_does_not_match(tmp_path: Path) -> None:
    """Documented choice: ASCII-alnum boundaries treat "auditor" as a distinct
    word, so it does NOT trip "audit"; likewise "poang" does not trip "poa"."""
    pkg = _make_pkg(tmp_path)
    _write(pkg, "mod.py", "auditor = 1\nauditing = 2\npoang = 3\n")
    assert _run(pkg, _baseline(tmp_path)) == 0


def test_snake_case_identifier_matches(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Underscores act as separators, so audit-domain identifiers are caught."""
    pkg = _make_pkg(tmp_path)
    _write(pkg, "mod.py", "def build_proof_of_audit_request() -> None:\n    return None\n")
    code = _run(pkg, _baseline(tmp_path))
    err = capsys.readouterr().err
    assert code == 1
    assert "proof-of-audit" in err


def test_term_matcher_boundaries() -> None:
    patterns = dict(cb._compile_terms(cb._FORBIDDEN_TERMS))
    audit = patterns["audit"]
    assert audit.search("an audit report") is not None
    assert audit.search("do_audit_now") is not None
    assert audit.search("AUDIT") is not None
    assert audit.search("auditor") is None
    assert audit.search("auditing") is None
    poa = patterns["poa"]
    assert poa.search("emit POA now") is not None
    assert poa.search("poang") is None


# ---------------------------------------------------------------------------
# Import direction (ADR-048)
# ---------------------------------------------------------------------------


def test_core_importing_cloud_package_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pkg = _make_pkg(tmp_path)
    _write(pkg, "mod.py", "from agent_forge_cloud.service import create_app\n")
    assert _run(pkg, _baseline(tmp_path)) == 1
    assert "agent_forge_cloud.service" in capsys.readouterr().err


def test_lazy_and_dynamic_cloud_imports_fail(tmp_path: Path) -> None:
    pkg = _make_pkg(tmp_path)
    _write(
        pkg,
        "mod.py",
        "import importlib\n"
        "def f():\n"
        "    import agent_forge_cloud\n"
        "    return importlib.import_module('agent_forge_cloud.systems')\n",
    )
    assert [m for _, m in cb._scan_imports(pkg / "mod.py")] == [
        "agent_forge_cloud",
        "agent_forge_cloud.systems",
    ]
    assert _run(pkg, _baseline(tmp_path)) == 1


def test_similar_names_are_not_cloud_imports(tmp_path: Path) -> None:
    pkg = _make_pkg(tmp_path)
    _write(pkg, "mod.py", "import agent_forge_cloudy\nfrom agent_forge import cloud\n")
    assert _run(pkg, _baseline(tmp_path)) == 0


# ---------------------------------------------------------------------------
# Features stay out of the interfaces (ADR-063)
# ---------------------------------------------------------------------------


def _write_in(pkg: Path, rel: str, content: str) -> None:
    path = pkg / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_core_and_other_interfaces_may_not_import_an_interface(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pkg = _make_pkg(tmp_path)
    _write_in(pkg, "agent/a.py", "def f():\n    from agent_forge.acp.plans import load\n")
    _write_in(pkg, "agent/b.py", "from agent_forge import cli\n")
    _write_in(pkg, "cli/chat.py", "from agent_forge.acp.plans import load\n")
    _write_in(pkg, "acp/server.py", "from agent_forge.cli._console import console\n")
    assert _run(pkg, _baseline(tmp_path)) == 1
    err = capsys.readouterr().err
    for rel in ("agent/a.py:2", "agent/b.py:1", "cli/chat.py:1", "acp/server.py:1"):
        assert f"agent_forge/{rel}" in err


def test_an_interface_may_import_itself_the_core_and_be_started_or_measured(
    tmp_path: Path,
) -> None:
    pkg = _make_pkg(tmp_path)
    _write_in(pkg, "acp/server.py", "from agent_forge.acp.plans import load\nimport agent_forge\n")
    _write_in(pkg, "cli/chat.py", "from agent_forge.agent.chat import run\n")
    _write_in(pkg, "cli/studio.py", "from agent_forge.acp.server import serve\n")
    _write_in(pkg, "eval/live.py", "from agent_forge.acp.server import serve\n")
    assert _run(pkg, _baseline(tmp_path)) == 0
