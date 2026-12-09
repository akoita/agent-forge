"""The system prompt states where edits land and what the user can reach."""

from __future__ import annotations

from agent_forge.agent.prompts import (
    _format_workspace_facts,
    build_hosted_system_prompt,
    build_system_prompt,
)


def _prompt(**kwargs: object) -> str:
    return build_system_prompt("Fix the bug", [], **kwargs)  # type: ignore[arg-type]


def test_prompt_says_edits_land_in_the_users_folder() -> None:
    prompt = _prompt()
    assert "## Where Your Work Lands" in prompt
    assert "live mount of the task's folder on the host, not a copy" in prompt
    assert "Do not invent facts about the environment." in prompt


def test_prompt_says_servers_are_unreachable_without_ports() -> None:
    prompt = _prompt(sandbox_backend="docker", network_enabled=False)
    assert "No sandbox port is reachable from the user's machine." in prompt
    assert "http://localhost" not in prompt


def test_prompt_lists_published_ports_as_user_urls() -> None:
    prompt = _prompt(sandbox_backend="docker", network_enabled=True, published_ports=["8080:8000"])
    assert "container port 8000 -> http://localhost:8080" in prompt
    assert "No sandbox port is reachable" not in prompt


def test_prompt_never_says_bwrap_shares_the_host_network() -> None:
    prompt = _prompt(sandbox_backend="bwrap", network_enabled=True, sandbox_preview=True)
    assert "shares the host network" not in prompt
    assert "opens in a preview pane beside the code" in prompt


def test_prompt_points_to_the_studio_preview_when_the_sandbox_is_previewable() -> None:
    prompt = _prompt(sandbox_backend="docker", network_enabled=False, sandbox_preview=True)
    assert "opens in a preview pane beside the code" in prompt
    assert "No sandbox port is reachable" not in prompt
    # bwrap relays ports through its own namespace, so the preview applies there too.
    bwrap = _prompt(sandbox_backend="bwrap", network_enabled=False, sandbox_preview=True)
    assert "opens in a preview pane beside the code" in bwrap


def test_bridge_pool_marks_its_sandboxes_previewable() -> None:
    from agent_forge.sandbox.warm import WarmSandboxPool

    assert WarmSandboxPool(idle_timeout_seconds=None, previewable=True).lease("s").previewable
    assert not WarmSandboxPool(idle_timeout_seconds=None).lease("s").previewable


def test_hosted_prompt_does_not_claim_a_user_folder() -> None:
    prompt = build_hosted_system_prompt("Fix the bug", [])
    assert "Where Your Work Lands" not in prompt


def test_prompts_use_plain_wording_not_emphasis_words() -> None:
    """All-caps emphasis is an uncalibrated effort signal; prompts state facts once (#505)."""
    import re

    hosted = build_hosted_system_prompt("Fix the bug", [], report_schema="generic-report-v1")
    local = _prompt()
    for prompt in (hosted, local):
        assert not re.search(r"\b(MUST|CRITICAL|IMPORTANT|NEVER|ALWAYS|FAIL|FINAL|NOT)\b", prompt)
    assert hosted.count(".agent-forge/report.json") == 1
    assert '"schema_version": exactly "generic-report-v1"' in hosted


def test_macos_preview_asks_before_servers_listen() -> None:
    """#500: the macOS sandbox blocks listening until the user agrees."""
    mac = _format_workspace_facts(
        "seatbelt", False, None, sandbox_preview=True, workspace_dir="/Users/a/proj"
    )
    assert "mode 'local_servers'" in mac
    assert "Bind to 127.0.0.1 inside" in mac
    linux = _format_workspace_facts("bwrap", False, None, sandbox_preview=True)
    assert "local_servers" not in linux
    published = _format_workspace_facts(
        "seatbelt", True, ["8080:3000"], workspace_dir="/Users/a/proj"
    )
    assert "must listen on 127.0.0.1" in published
