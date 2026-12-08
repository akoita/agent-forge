"""Per-sandbox workspace root (#480): /workspace by default, a real path on macOS."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agent_forge.sandbox.base import SandboxConfig
from agent_forge.tools.base import validate_path
from agent_forge.workspace_root import (
    DEFAULT_WORKSPACE_ROOT,
    is_under,
    relative_to_root,
    sandbox_root,
    under_root,
    use_workspace_root,
    with_sandbox_workspace_root,
    workspace_root,
)

MAC_ROOT = "/Users/dev/proj"


def test_default_root_is_workspace() -> None:
    assert workspace_root() == DEFAULT_WORKSPACE_ROOT
    assert validate_path("src/a.py") == "/workspace/src/a.py"


def test_validate_path_rejects_sibling_prefixes() -> None:
    with pytest.raises(ValueError, match="within"):
        validate_path("/workspacefoo/a.py")
    assert not is_under("/Users/dev/proj2/x", MAC_ROOT)


def test_validate_path_on_a_real_root() -> None:
    assert validate_path("src/a.py", MAC_ROOT) == f"{MAC_ROOT}/src/a.py"
    assert validate_path(f"{MAC_ROOT}/b.py", MAC_ROOT) == f"{MAC_ROOT}/b.py"
    # A /workspace path from the prompt or an older transcript maps onto the root.
    assert validate_path("/workspace/c.py", MAC_ROOT) == f"{MAC_ROOT}/c.py"
    with pytest.raises(ValueError, match="within"):
        validate_path("/Users/dev/other/secret", MAC_ROOT)
    with pytest.raises(ValueError, match="traversal"):
        validate_path(f"{MAC_ROOT}/../other", MAC_ROOT)


def test_context_root_drives_relative_paths() -> None:
    with use_workspace_root(MAC_ROOT):
        assert workspace_root() == MAC_ROOT
        assert relative_to_root(f"{MAC_ROOT}/src/a.py") == "src/a.py"
        assert relative_to_root(MAC_ROOT) == "."
        assert relative_to_root("/workspace/legacy.py") == "legacy.py"
        assert relative_to_root("/etc/passwd") is None
        assert under_root("src/a.py") == f"{MAC_ROOT}/src/a.py"
    assert workspace_root() == DEFAULT_WORKSPACE_ROOT


def test_sandbox_root_reads_the_config_and_ignores_test_doubles() -> None:
    from agent_forge.sandbox.bwrap import BwrapSandbox

    sandbox = BwrapSandbox()
    assert sandbox.workspace_root == DEFAULT_WORKSPACE_ROOT
    sandbox._config = SandboxConfig(backend="bwrap", workspace_path=MAC_ROOT)
    assert sandbox_root(sandbox) == MAC_ROOT
    assert sandbox_root(SimpleNamespace(workspace_root=object())) == DEFAULT_WORKSPACE_ROOT
    assert sandbox_root(None) == DEFAULT_WORKSPACE_ROOT


def test_decorator_sets_the_root_from_the_sandbox_argument() -> None:
    seen: list[str] = []

    @with_sandbox_workspace_root
    async def run(task: str, sandbox: object) -> str:
        seen.append(workspace_root())
        return task

    assert asyncio.run(run("t", SimpleNamespace(workspace_root=MAC_ROOT))) == "t"
    assert asyncio.run(run("t", sandbox=SimpleNamespace(workspace_root="/workspace"))) == "t"
    assert seen == [MAC_ROOT, DEFAULT_WORKSPACE_ROOT]
    assert workspace_root() == DEFAULT_WORKSPACE_ROOT


def test_protected_dir_and_context_tracking_follow_the_root() -> None:
    from agent_forge.agent.approvals import protected_workspace_dir
    from agent_forge.agent.context import normalize_workspace_path

    with use_workspace_root(MAC_ROOT):
        assert protected_workspace_dir(f"{MAC_ROOT}/.vscode/settings.json") == ".vscode"
        assert protected_workspace_dir("/workspace/.idea/x") == ".idea"
        assert normalize_workspace_path(f"{MAC_ROOT}/src/a.py") == "src/a.py"


def test_prompt_names_the_root() -> None:
    from agent_forge.agent.prompts import build_system_prompt

    default = build_system_prompt("t", [])
    assert "Stay within the /workspace directory." in default
    mac = build_system_prompt("t", [], workspace_dir=MAC_ROOT)
    assert f"Stay within the {MAC_ROOT} directory." in mac
